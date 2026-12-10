import json
import logging
import re
import time
from typing import Any

import httpx

from app.core.config import Settings, get_settings
from app.models.schemas import JobSummaryOutput
from app.services.fusion import FusedChunkData, format_timestamp

logger = logging.getLogger(__name__)

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_EMBED_BATCH_SIZE = 32
_SINGLE_PASS_CHAR_BUDGET = 36_000
_MAP_GROUP_CHAR_BUDGET = 12_000

_SUMMARY_SCHEMA_HINT = """{
  "executive_summary": "2-4 sentence executive overview of the recording",
  "chapters": [
    {"title": "Chapter heading", "start_time": 0.0, "end_time": 120.0, "summary": "Key takeaways"}
  ],
  "action_items": [
    {"task": "Concrete action item", "assignee": "SPEAKER_00 or null", "timestamp": 85.0}
  ]
}"""


def _post_with_retry(
    client: httpx.Client,
    url: str,
    *,
    json_body: dict[str, Any],
    headers: dict[str, str] | None = None,
    params: dict[str, str] | None = None,
    max_retries: int = 4,
) -> dict[str, Any]:
    """HTTP POST with exponential backoff & Retry-After handling for free-tier RPM limits."""
    last_exc: Exception | None = None
    for attempt in range(max_retries):
        try:
            resp = client.post(url, json=json_body, headers=headers, params=params)
            if resp.status_code == 429 or resp.status_code >= 500:
                retry_after = resp.headers.get("Retry-After")
                delay = float(retry_after) if retry_after and retry_after.isdigit() else 2**attempt
                if attempt + 1 < max_retries:
                    logger.warning(
                        "LLM API HTTP %d (attempt %d/%d); backing off %.1fs",
                        resp.status_code,
                        attempt + 1,
                        max_retries,
                        delay,
                    )
                    time.sleep(min(delay, 30.0))
                    continue
            resp.raise_for_status()
            return dict(resp.json())
        except (httpx.HTTPError, ValueError) as exc:
            last_exc = exc
            if attempt + 1 < max_retries:
                time.sleep(min(float(2**attempt), 15.0))
                continue
            raise
    raise RuntimeError(f"LLM API request failed after {max_retries} retries: {last_exc}")


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    cleaned = _FENCE_RE.sub("", raw_text.strip()).strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise
        parsed = json.loads(cleaned[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("Expected JSON object from LLM structured synthesis")
    return parsed


def _require_api_key(settings: Settings) -> str:
    if not settings.llm_api_key:
        raise RuntimeError(
            f"LLM_API_KEY is required when LLM_PROVIDER={settings.llm_provider!r}. "
            "Use a free Google AI Studio key for 'gemini' or switch LLM_PROVIDER=ollama "
            "for 100% free local inference."
        )
    return settings.llm_api_key


def _validate_embeddings(vectors: list[list[float]], expected_count: int, dim: int) -> None:
    if len(vectors) != expected_count:
        raise ValueError(f"Expected {expected_count} embeddings, got {len(vectors)}")
    for idx, vec in enumerate(vectors):
        if len(vec) != dim:
            raise ValueError(
                f"Embedding {idx} has dimension {len(vec)}, expected {dim} "
                f"(check EMBEDDING_MODEL / EMBEDDING_DIM)"
            )


def embed_texts(
    texts: list[str],
    *,
    settings: Settings | None = None,
    client: httpx.Client | None = None,
) -> list[list[float]]:
    """Generate batched 768-dim dense embeddings via Gemini Free Tier, local Ollama, or OpenAI."""
    if not texts:
        return []

    cfg = settings or get_settings()
    own_client = client is None
    http = client or httpx.Client(timeout=60.0)
    vectors: list[list[float]] = []

    try:
        for start in range(0, len(texts), _EMBED_BATCH_SIZE):
            batch = texts[start : start + _EMBED_BATCH_SIZE]

            if cfg.llm_provider == "gemini":
                api_key = _require_api_key(cfg)
                model_path = (
                    cfg.embedding_model
                    if cfg.embedding_model.startswith("models/")
                    else f"models/{cfg.embedding_model}"
                )
                url = (
                    f"https://generativelanguage.googleapis.com/v1beta/"
                    f"{model_path}:batchEmbedContents"
                )
                payload = {
                    "requests": [
                        {
                            "model": model_path,
                            "content": {"parts": [{"text": text}]},
                            "outputDimensionality": cfg.embedding_dim,
                        }
                        for text in batch
                    ]
                }
                data = _post_with_retry(http, url, json_body=payload, params={"key": api_key})
                batch_vecs = [item["values"] for item in data.get("embeddings", [])]

            elif cfg.llm_provider == "ollama":
                base = cfg.ollama_base_url.rstrip("/")
                data = _post_with_retry(
                    http,
                    f"{base}/api/embed",
                    json_body={"model": cfg.embedding_model, "input": batch},
                )
                batch_vecs = data.get("embeddings", [])

            elif cfg.llm_provider == "openai":
                api_key = _require_api_key(cfg)
                data = _post_with_retry(
                    http,
                    "https://api.openai.com/v1/embeddings",
                    headers={"Authorization": f"Bearer {api_key}"},
                    json_body={
                        "model": cfg.embedding_model,
                        "input": batch,
                        "dimensions": cfg.embedding_dim,
                    },
                )
                ordered = sorted(data.get("data", []), key=lambda item: item["index"])
                batch_vecs = [item["embedding"] for item in ordered]

            else:
                raise ValueError(f"Unsupported LLM_PROVIDER: {cfg.llm_provider!r}")

            _validate_embeddings(batch_vecs, len(batch), cfg.embedding_dim)
            vectors.extend([[float(x) for x in vec] for vec in batch_vecs])
    finally:
        if own_client:
            http.close()

    return vectors


def _generate_text(
    *,
    system_prompt: str,
    user_prompt: str,
    json_mode: bool,
    settings: Settings,
    client: httpx.Client,
) -> str:
    if settings.llm_provider == "gemini":
        api_key = _require_api_key(settings)
        model_name = settings.llm_model.removeprefix("models/")
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model_name}:generateContent"
        )
        gen_config: dict[str, Any] = {"temperature": 0.2}
        if json_mode:
            gen_config["responseMimeType"] = "application/json"
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": gen_config,
        }
        data = _post_with_retry(client, url, json_body=payload, params={"key": api_key})
        candidates = data.get("candidates") or []
        parts = candidates[0]["content"]["parts"] if candidates else []
        return "".join(str(p.get("text", "")) for p in parts).strip()

    if settings.llm_provider == "ollama":
        base = settings.ollama_base_url.rstrip("/")
        payload = {
            "model": settings.llm_model,
            "stream": False,
            "options": {"temperature": 0.2},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if json_mode:
            payload["format"] = "json"
        data = _post_with_retry(client, f"{base}/api/chat", json_body=payload)
        return str(data.get("message", {}).get("content", "")).strip()

    if settings.llm_provider == "openai":
        api_key = _require_api_key(settings)
        payload = {
            "model": settings.llm_model,
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        data = _post_with_retry(
            client,
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json_body=payload,
        )
        choices = data.get("choices") or []
        return str(choices[0]["message"]["content"]).strip() if choices else ""

    raise ValueError(f"Unsupported LLM_PROVIDER: {settings.llm_provider!r}")


def _condense_long_context(
    chunks: list[FusedChunkData],
    *,
    settings: Settings,
    client: httpx.Client,
) -> str:
    """Map-reduce condensation when a long lecture exceeds single-pass context budget."""
    groups: list[list[FusedChunkData]] = []
    current: list[FusedChunkData] = []
    cur_chars = 0

    for chunk in chunks:
        if current and cur_chars + len(chunk.content) > _MAP_GROUP_CHAR_BUDGET:
            groups.append(current)
            current = []
            cur_chars = 0
        current.append(chunk)
        cur_chars += len(chunk.content)
    if current:
        groups.append(current)

    condensed_parts: list[str] = []
    for group in groups:
        span = (
            f"{format_timestamp(group[0].start_time)} - {format_timestamp(group[-1].end_time)} "
            f"({group[0].start_time:.1f}s - {group[-1].end_time:.1f}s)"
        )
        block_text = "\n\n".join(c.content for c in group)
        note = _generate_text(
            system_prompt=(
                "Condense this meeting/lecture segment into concise bullet points preserving "
                "key topics, slide details, speaker labels, exact timestamps (in seconds), "
                "and any action items with assignees."
            ),
            user_prompt=f"Segment span: {span}\n\n{block_text}",
            json_mode=False,
            settings=settings,
            client=client,
        )
        condensed_parts.append(f"=== {span} ===\n{note}")

    return "\n\n".join(condensed_parts)


def synthesize_summary(
    chunks: list[FusedChunkData],
    *,
    duration_seconds: float | None = None,
    settings: Settings | None = None,
    client: httpx.Client | None = None,
) -> JobSummaryOutput:
    """Generate validated structured summary, timestamped chapters, and action items."""
    if not chunks:
        return JobSummaryOutput(
            executive_summary="No speech or slide content was detected in this recording.",
            chapters=[],
            action_items=[],
        )

    cfg = settings or get_settings()
    own_client = client is None
    http = client or httpx.Client(timeout=90.0)

    try:
        full_text = "\n\n".join(c.content for c in chunks)
        context_text = (
            _condense_long_context(chunks, settings=cfg, client=http)
            if len(full_text) > _SINGLE_PASS_CHAR_BUDGET
            else full_text
        )

        duration_note = (
            f"Total recording duration: {duration_seconds:.1f} seconds."
            if duration_seconds is not None
            else ""
        )
        system_prompt = (
            "You are a technical meeting & lecture intelligence analyst. "
            "Return ONLY valid JSON matching this exact schema (timestamps in numeric seconds):\n"
            f"{_SUMMARY_SCHEMA_HINT}"
        )
        user_prompt = (
            f"{duration_note}\n"
            "Produce:\n"
            "1. executive_summary (concise 2-4 sentences)\n"
            "2. chapters (chronological timestamped topic breakdown)\n"
            "3. action_items (explicit commitments with speaker assignee if detected)\n\n"
            f"MULTIMODAL TRANSCRIPT & SLIDES:\n{context_text}"
        )

        raw = _generate_text(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            json_mode=True,
            settings=cfg,
            client=http,
        )
        return JobSummaryOutput.model_validate(_extract_json_object(raw))
    finally:
        if own_client:
            http.close()


def answer_question(
    query: str,
    context_snippets: list[tuple[float, float, str]],
    *,
    settings: Settings | None = None,
    client: httpx.Client | None = None,
) -> str:
    """Generate a concise RAG answer grounded strictly in retrieved timestamped chunks."""
    if not context_snippets:
        return "No matching moments were found in the indexed recordings."

    cfg = settings or get_settings()
    own_client = client is None
    http = client or httpx.Client(timeout=60.0)

    formatted_ctx = "\n\n".join(
        f"[{format_timestamp(start)} - {format_timestamp(end)}]\n{content}"
        for start, end, content in context_snippets
    )
    try:
        return _generate_text(
            system_prompt=(
                "Answer the user's question using ONLY the provided timestamped transcript and "
                "slide excerpts. Cite exact timestamps inline using [MM:SS] format. "
                "If the excerpts do not contain the answer, say so clearly."
            ),
            user_prompt=f"Question: {query}\n\nExcerpts:\n{formatted_ctx}",
            json_mode=False,
            settings=cfg,
            client=http,
        )
    finally:
        if own_client:
            http.close()
