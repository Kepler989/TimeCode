import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_WHITESPACE_RE = re.compile(r"\s+")
_ALNUM_RE = re.compile(r"[A-Za-z0-9]")


@dataclass(frozen=True)
class OCRBlock:
    text: str
    confidence: float


@dataclass(frozen=True)
class OCRResult:
    text: str
    confidence: float


def load_ocr_engine() -> Any | None:
    """Instantiate PaddleOCR once per worker process; return None to fall back to Tesseract."""
    try:
        from paddleocr import PaddleOCR

        logger.info("Loading PaddleOCR engine into worker process")
        try:
            # PaddleOCR 3.x API (disable heavy doc-unwarping/orientation sub-models for slides)
            return PaddleOCR(
                lang="en",
                use_doc_orientation_classify=False,
                use_doc_unwarping=False,
                use_textline_orientation=False,
            )
        except (TypeError, ValueError):
            # PaddleOCR 2.x fallback
            return PaddleOCR(use_angle_cls=True, lang="en")
    except Exception:
        logger.warning(
            "PaddleOCR unavailable; falling back to Tesseract (pytesseract)",
            exc_info=True,
        )
        return None


def _normalize_confidence(raw: float) -> float:
    if raw < 0:
        return 0.0
    if raw > 1.0:
        return min(1.0, raw / 100.0)
    return raw


def filter_and_clean_ocr_blocks(
    blocks: list[OCRBlock],
    *,
    min_confidence: float = 0.65,
) -> OCRResult:
    """Filter low-confidence OCR noise (< min_confidence) and join clean lines."""
    kept_lines: list[str] = []
    kept_confs: list[float] = []

    for block in blocks:
        conf = _normalize_confidence(float(block.confidence))
        if conf < min_confidence:
            continue
        cleaned = _WHITESPACE_RE.sub(" ", block.text).strip()
        # Drop empty strings and single-symbol noise
        if not cleaned or (len(cleaned) <= 1 and not _ALNUM_RE.search(cleaned)):
            continue
        kept_lines.append(cleaned)
        kept_confs.append(conf)

    if not kept_lines:
        return OCRResult(text="", confidence=0.0)

    mean_conf = round(sum(kept_confs) / len(kept_confs), 4)
    return OCRResult(text="\n".join(kept_lines), confidence=mean_conf)


def _parse_paddle_output(raw: Any) -> list[OCRBlock]:
    blocks: list[OCRBlock] = []
    if not raw:
        return blocks

    for page in raw:
        if page is None:
            continue
        # PaddleOCR 3.x yields OCRResult objects (mapping-like) or dicts with rec_texts/rec_scores
        rec_texts = page.get("rec_texts") if hasattr(page, "get") else None
        rec_scores = page.get("rec_scores") if hasattr(page, "get") else None
        if rec_texts is not None and rec_scores is not None:
            for text, score in zip(rec_texts, rec_scores, strict=False):
                blocks.append(OCRBlock(text=str(text), confidence=float(score)))
            continue
        if isinstance(page, list):
            for entry in page:
                if not isinstance(entry, (list, tuple)) or len(entry) < 2:
                    continue
                rec = entry[1]
                if isinstance(rec, (list, tuple)) and len(rec) >= 2:
                    blocks.append(OCRBlock(text=str(rec[0]), confidence=float(rec[1])))
    return blocks


def _run_tesseract(image_path: Path) -> list[OCRBlock]:
    import pytesseract
    from PIL import Image
    from pytesseract import Output

    with Image.open(image_path) as img:
        data = pytesseract.image_to_data(img.convert("RGB"), output_type=Output.DICT)

    lines: dict[tuple[int, int, int], list[tuple[str, float]]] = defaultdict(list)
    count = len(data.get("text", []))
    for i in range(count):
        word = (data["text"][i] or "").strip()
        if not word:
            continue
        try:
            raw_conf = float(data["conf"][i])
        except (TypeError, ValueError):
            continue
        if raw_conf < 0:
            continue
        key = (
            int(data["block_num"][i]),
            int(data["par_num"][i]),
            int(data["line_num"][i]),
        )
        lines[key].append((word, _normalize_confidence(raw_conf)))

    blocks: list[OCRBlock] = []
    for key in sorted(lines.keys()):
        items = lines[key]
        text = " ".join(w for w, _ in items)
        avg_conf = sum(c for _, c in items) / len(items)
        blocks.append(OCRBlock(text=text, confidence=avg_conf))
    return blocks


def extract_text_from_slide(
    image_path: Path,
    *,
    engine: Any | None = None,
    min_confidence: float = 0.65,
) -> OCRResult:
    """Run PaddleOCR with automatic Tesseract fallback and confidence filtering."""
    blocks: list[OCRBlock] | None = None
    if engine is not None:
        try:
            if hasattr(engine, "predict"):
                raw = list(engine.predict(str(image_path)))
            else:
                raw = engine.ocr(str(image_path), cls=True)
            blocks = _parse_paddle_output(raw)
        except Exception:
            logger.warning(
                "PaddleOCR failed on %s; retrying with Tesseract",
                image_path.name,
                exc_info=True,
            )

    if blocks is None:
        blocks = _run_tesseract(image_path)

    return filter_and_clean_ocr_blocks(blocks, min_confidence=min_confidence)
