from dataclasses import dataclass
from typing import Protocol


class TranscriptLike(Protocol):
    speaker_label: str
    start_time: float
    end_time: float
    text: str


class SlideLike(Protocol):
    timestamp: float
    ocr_text: str | None


@dataclass(frozen=True)
class FusedChunkData:
    start_time: float
    end_time: float
    speakers: list[str]
    content: str


def format_timestamp(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _active_slides_for_window(
    slides: list[SlideLike],
    window_start: float,
    window_end: float,
) -> list[SlideLike]:
    """Return slides shown during [window_start, window_end] plus the last slide active prior."""
    text_slides = [s for s in slides if (s.ocr_text or "").strip()]
    if not text_slides:
        return []

    prior_active: SlideLike | None = None
    in_window: list[SlideLike] = []
    for slide in text_slides:
        if slide.timestamp <= window_start:
            prior_active = slide
        elif slide.timestamp <= window_end:
            in_window.append(slide)
        else:
            break

    selected: list[SlideLike] = []
    if prior_active is not None:
        selected.append(prior_active)
    selected.extend(in_window)
    return selected


def _format_chunk_content(
    start_time: float,
    end_time: float,
    slides: list[SlideLike],
    segments: list[TranscriptLike],
) -> str:
    parts: list[str] = [f"[{format_timestamp(start_time)} - {format_timestamp(end_time)}]"]

    seen_slide_texts: set[str] = set()
    for slide in slides:
        cleaned = (slide.ocr_text or "").strip()
        if not cleaned or cleaned in seen_slide_texts:
            continue
        seen_slide_texts.add(cleaned)
        parts.append(f"[SLIDE @ {format_timestamp(slide.timestamp)}]\n{cleaned}")

    for seg in segments:
        text = seg.text.strip()
        if text:
            parts.append(f"{seg.speaker_label}: {text}")

    return "\n".join(parts).strip()


def build_fused_chunks(
    segments: list[TranscriptLike],
    slides: list[SlideLike],
    *,
    window_seconds: float = 75.0,
    overlap_seconds: float = 15.0,
) -> list[FusedChunkData]:
    """Merge diarized transcript segments and OCR slides into overlapping 60-90s semantic chunks."""
    if window_seconds <= 0:
        raise ValueError("window_seconds must be positive")
    step_seconds = max(10.0, window_seconds - max(0.0, overlap_seconds))

    ordered_segments = sorted(segments, key=lambda s: (s.start_time, s.end_time))
    ordered_slides = sorted(slides, key=lambda s: s.timestamp)

    # Slide-only fallback (e.g., silent screencast or lecture without speech)
    if not ordered_segments:
        text_slides = [s for s in ordered_slides if (s.ocr_text or "").strip()]
        chunks: list[FusedChunkData] = []
        for idx, slide in enumerate(text_slides):
            start = slide.timestamp
            end = (
                text_slides[idx + 1].timestamp
                if idx + 1 < len(text_slides)
                else start + window_seconds
            )
            content = _format_chunk_content(start, end, [slide], [])
            chunks.append(
                FusedChunkData(
                    start_time=round(start, 3),
                    end_time=round(max(start, end), 3),
                    speakers=[],
                    content=content,
                )
            )
        return chunks

    max_time = max(
        ordered_segments[-1].end_time,
        ordered_slides[-1].timestamp if ordered_slides else 0.0,
    )

    chunks = []
    cursor = max(0.0, ordered_segments[0].start_time)

    while cursor <= max_time:
        target_end = cursor + window_seconds
        window_segs = [
            seg
            for seg in ordered_segments
            if seg.end_time > cursor and seg.start_time <= target_end
        ]

        if not window_segs:
            next_segs = [seg for seg in ordered_segments if seg.start_time > cursor]
            if not next_segs:
                break
            cursor = next_segs[0].start_time
            continue

        actual_start = window_segs[0].start_time
        actual_end = max(target_end, window_segs[-1].end_time)
        actual_end = min(actual_end, max_time)

        active_slides = _active_slides_for_window(ordered_slides, actual_start, actual_end)
        speakers = list(dict.fromkeys(seg.speaker_label for seg in window_segs))
        content = _format_chunk_content(actual_start, actual_end, active_slides, window_segs)

        # Avoid emitting duplicate tail window if identical span already recorded
        if not chunks or (
            round(actual_start, 3) != chunks[-1].start_time
            or round(actual_end, 3) != chunks[-1].end_time
        ):
            chunks.append(
                FusedChunkData(
                    start_time=round(actual_start, 3),
                    end_time=round(actual_end, 3),
                    speakers=speakers,
                    content=content,
                )
            )

        if actual_end >= max_time or window_segs[-1] is ordered_segments[-1]:
            break
        cursor = max(cursor + step_seconds, actual_start + step_seconds)

    return chunks
