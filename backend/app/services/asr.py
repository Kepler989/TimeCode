import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.config import Settings

logger = logging.getLogger(__name__)

_PUNCT_SPACE_RE = re.compile(r"\s+([.,!?;:])")


@dataclass(frozen=True)
class WordToken:
    word: str
    start: float
    end: float
    probability: float = 1.0


@dataclass(frozen=True)
class SpeakerTurn:
    start: float
    end: float
    speaker: str


@dataclass(frozen=True)
class AlignedSegment:
    speaker_label: str
    start_time: float
    end_time: float
    text: str


def load_whisper_model(settings: Settings) -> Any:
    """Instantiate faster-whisper once per Celery worker process."""
    from faster_whisper import WhisperModel

    logger.info(
        "Loading faster-whisper model=%s device=%s compute_type=%s",
        settings.whisper_model,
        settings.whisper_device,
        settings.whisper_compute_type,
    )
    return WhisperModel(
        settings.whisper_model,
        device=settings.whisper_device,
        compute_type=settings.whisper_compute_type,
    )


def load_diarization_pipeline(settings: Settings) -> Any | None:
    """Instantiate pyannote/speaker-diarization-3.1 once per Celery worker process."""
    if not settings.hf_token:
        if settings.allow_no_diarization:
            logger.warning(
                "HF_TOKEN is unset and ALLOW_NO_DIARIZATION=true; falling back to SPEAKER_00"
            )
            return None
        raise RuntimeError(
            "HF_TOKEN is required for pyannote/speaker-diarization-3.1. "
            "Create a free Hugging Face token, accept the model license, and set HF_TOKEN "
            "(or set ALLOW_NO_DIARIZATION=true for single-speaker local testing)."
        )

    from pyannote.audio import Pipeline

    model_id = "pyannote/speaker-diarization-3.1"
    try:
        try:
            pipeline = Pipeline.from_pretrained(model_id, token=settings.hf_token)
        except TypeError:
            pipeline = Pipeline.from_pretrained(model_id, use_auth_token=settings.hf_token)
    except Exception as exc:
        msg = str(exc)
        if "403" in msg or "GatedRepo" in type(exc).__name__ or "restricted" in msg.lower():
            if settings.allow_no_diarization:
                logger.warning(
                    "Pyannote gated repo access denied (%s); falling back to SPEAKER_00",
                    type(exc).__name__,
                )
                return None
            raise RuntimeError(
                "Hugging Face denied access (403) while loading pyannote diarization. "
                "Accept the free gated licenses on ALL 3 repos with your HF_TOKEN account:\n"
                "  1. https://huggingface.co/pyannote/speaker-diarization-3.1\n"
                "  2. https://huggingface.co/pyannote/segmentation-3.0\n"
                "  3. https://huggingface.co/pyannote/speaker-diarization-community-1\n"
                f"Original error: {exc}"
            ) from exc
        raise

    if settings.whisper_device == "cuda":
        import torch

        if torch.cuda.is_available():
            pipeline.to(torch.device("cuda"))
    return pipeline


def transcribe_audio(wav_path: Path, model: Any) -> list[WordToken]:
    """Run faster-whisper with word-level timestamps and VAD filtering."""
    segments, _ = model.transcribe(
        str(wav_path),
        word_timestamps=True,
        vad_filter=True,
    )

    tokens: list[WordToken] = []
    for segment in segments:
        words = getattr(segment, "words", None) or []
        if words:
            for item in words:
                text = (getattr(item, "word", "") or "").strip()
                if not text:
                    continue
                start = max(0.0, float(item.start))
                end = max(start, float(item.end))
                prob = float(getattr(item, "probability", 1.0) or 1.0)
                tokens.append(WordToken(word=text, start=start, end=end, probability=prob))
        else:
            text = (getattr(segment, "text", "") or "").strip()
            if text:
                start = max(0.0, float(segment.start))
                end = max(start, float(segment.end))
                tokens.append(WordToken(word=text, start=start, end=end, probability=1.0))

    tokens.sort(key=lambda w: (w.start, w.end))
    return tokens


def diarize_audio(
    wav_path: Path,
    pipeline: Any | None,
    *,
    allow_no_diarization: bool = False,
) -> list[SpeakerTurn]:
    """Extract sorted speaker intervals from pyannote diarization output."""
    if pipeline is None:
        if allow_no_diarization:
            return []
        raise RuntimeError("Diarization pipeline is not initialized")

    output = pipeline(str(wav_path))
    annotation = getattr(output, "speaker_diarization", output)

    turns: list[SpeakerTurn] = []
    for turn, _, speaker in annotation.itertracks(yield_label=True):
        start = max(0.0, float(turn.start))
        end = max(start, float(turn.end))
        if end > start:
            turns.append(SpeakerTurn(start=start, end=end, speaker=str(speaker)))

    turns.sort(key=lambda t: (t.start, t.end))
    return turns


def _join_tokens(words: list[WordToken]) -> str:
    joined = " ".join(w.word.strip() for w in words if w.word.strip())
    return _PUNCT_SPACE_RE.sub(r"\1", joined).strip()


def align_words_to_speakers(
    words: list[WordToken],
    turns: list[SpeakerTurn],
    *,
    gap_tolerance: float = 0.5,
    max_pause: float = 1.5,
    max_segment_seconds: float = 30.0,
    fallback_speaker: str = "UNKNOWN",
) -> list[AlignedSegment]:
    """Align word timestamps with speaker turns via O(W + T) maximum temporal overlap."""
    if not words:
        return []

    sorted_words = sorted(words, key=lambda w: (w.start, w.end))
    sorted_turns = sorted(turns, key=lambda t: (t.start, t.end))

    assigned: list[tuple[str, WordToken]] = []
    turn_idx = 0
    num_turns = len(sorted_turns)

    for word in sorted_words:
        while turn_idx < num_turns and sorted_turns[turn_idx].end <= word.start:
            turn_idx += 1

        best_speaker: str | None = None
        best_overlap = 0.0

        # Scan all turns overlapping [word.start, word.end]
        scan = turn_idx
        while scan < num_turns and sorted_turns[scan].start < word.end:
            t = sorted_turns[scan]
            overlap = min(word.end, t.end) - max(word.start, t.start)
            if overlap > best_overlap:
                best_overlap = overlap
                best_speaker = t.speaker
            scan += 1

        # Zero-overlap gap fallback: assign nearest turn within gap_tolerance
        if best_speaker is None and num_turns > 0:
            nearest_dist = gap_tolerance + 1.0
            for candidate_idx in (turn_idx - 1, turn_idx):
                if 0 <= candidate_idx < num_turns:
                    t = sorted_turns[candidate_idx]
                    if word.end <= t.start:
                        dist = t.start - word.end
                    elif word.start >= t.end:
                        dist = word.start - t.end
                    else:
                        dist = 0.0
                    if dist <= gap_tolerance and dist < nearest_dist:
                        nearest_dist = dist
                        best_speaker = t.speaker

        assigned.append((best_speaker or fallback_speaker, word))

    segments: list[AlignedSegment] = []
    cur_speaker, first_word = assigned[0]
    cur_words: list[WordToken] = [first_word]

    for speaker, word in assigned[1:]:
        prev_word = cur_words[-1]
        pause = word.start - prev_word.end
        span = word.end - cur_words[0].start

        if speaker != cur_speaker or pause > max_pause or span > max_segment_seconds:
            text = _join_tokens(cur_words)
            if text:
                segments.append(
                    AlignedSegment(
                        speaker_label=cur_speaker,
                        start_time=round(cur_words[0].start, 3),
                        end_time=round(cur_words[-1].end, 3),
                        text=text,
                    )
                )
            cur_speaker = speaker
            cur_words = [word]
        else:
            cur_words.append(word)

    final_text = _join_tokens(cur_words)
    if final_text:
        segments.append(
            AlignedSegment(
                speaker_label=cur_speaker,
                start_time=round(cur_words[0].start, 3),
                end_time=round(cur_words[-1].end, 3),
                text=final_text,
            )
        )

    return segments
