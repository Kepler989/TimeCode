import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_PTS_TIME_RE = re.compile(r"pts_time:([0-9]+(?:\.[0-9]+)?)")


@dataclass(frozen=True)
class MediaProbeResult:
    duration_seconds: float
    has_video: bool
    has_audio: bool


@dataclass(frozen=True)
class ExtractedSlide:
    frame_index: int
    timestamp: float
    image_path: Path
    phash: str


def _format_ffmpeg_error(action: str, exc: Any) -> RuntimeError:
    stderr = (getattr(exc, "stderr", None) or b"").decode("utf-8", errors="replace").strip()
    tail = "\n".join(stderr.splitlines()[-12:]) if stderr else str(exc)
    return RuntimeError(f"FFmpeg {action} failed:\n{tail}")


def probe_media(input_path: Path) -> MediaProbeResult:
    """Inspect duration and audio/video stream presence via ffprobe."""
    import ffmpeg

    try:
        info = ffmpeg.probe(str(input_path))
    except ffmpeg.Error as exc:
        raise _format_ffmpeg_error("probe", exc) from exc

    streams = info.get("streams", [])
    has_video = any(s.get("codec_type") == "video" for s in streams)
    has_audio = any(s.get("codec_type") == "audio" for s in streams)

    raw_duration = info.get("format", {}).get("duration")
    if raw_duration is None:
        for stream in streams:
            if stream.get("duration") is not None:
                raw_duration = stream["duration"]
                break
    duration_seconds = float(raw_duration) if raw_duration is not None else 0.0
    return MediaProbeResult(
        duration_seconds=max(0.0, duration_seconds),
        has_video=has_video,
        has_audio=has_audio,
    )


def extract_audio_wav(input_path: Path, output_wav: Path) -> Path:
    """Extract normalized 16kHz mono 16-bit PCM WAV for faster-whisper and pyannote."""
    import ffmpeg

    output_wav.parent.mkdir(parents=True, exist_ok=True)
    try:
        (
            ffmpeg.input(str(input_path))
            .output(
                str(output_wav),
                vn=None,
                ac=1,
                ar=16000,
                acodec="pcm_s16le",
            )
            .overwrite_output()
            .run(capture_stdout=True, capture_stderr=True)
        )
    except ffmpeg.Error as exc:
        raise _format_ffmpeg_error("audio extraction", exc) from exc

    if not output_wav.is_file() or output_wav.stat().st_size == 0:
        raise RuntimeError(f"FFmpeg produced empty audio output: {output_wav}")
    return output_wav


def parse_showinfo_timestamps(stderr_text: str) -> list[float]:
    """Parse exact frame timestamps (seconds) emitted by FFmpeg's showinfo filter."""
    return [float(match.group(1)) for match in _PTS_TIME_RE.finditer(stderr_text)]


def deduplicate_keyframes(
    candidates: list[tuple[float, Path]],
    *,
    phash_threshold: int = 6,
) -> list[ExtractedSlide]:
    """Drop visually identical keyframes using 64-bit perceptual hashing (Hamming distance)."""
    import imagehash
    from PIL import Image

    kept_hashes: list[Any] = []
    slides: list[ExtractedSlide] = []

    for timestamp, frame_path in candidates:
        with Image.open(frame_path) as img:
            frame_hash = imagehash.phash(img.convert("RGB"))

        if any((frame_hash - prev) <= phash_threshold for prev in kept_hashes):
            frame_path.unlink(missing_ok=True)
            continue

        kept_hashes.append(frame_hash)
        slides.append(
            ExtractedSlide(
                frame_index=len(slides),
                timestamp=round(max(0.0, timestamp), 3),
                image_path=frame_path,
                phash=str(frame_hash),
            )
        )

    return slides


def extract_deduped_keyframes(
    input_path: Path,
    out_dir: Path,
    *,
    scene_threshold: float = 0.3,
    phash_threshold: int = 6,
) -> list[ExtractedSlide]:
    """Extract opening + scene-change keyframes via FFmpeg and deduplicate with pHash."""
    import ffmpeg

    out_dir.mkdir(parents=True, exist_ok=True)
    frame_pattern = out_dir / "raw_%06d.jpg"
    vf_expr = f"select='eq(n,0)+gt(scene,{scene_threshold})',showinfo"

    try:
        _, stderr_bytes = (
            ffmpeg.input(str(input_path))
            .output(
                str(frame_pattern),
                vf=vf_expr,
                vsync="vfr",
                **{"q:v": 3},
            )
            .overwrite_output()
            .run(capture_stdout=True, capture_stderr=True)
        )
    except ffmpeg.Error as exc:
        raise _format_ffmpeg_error("keyframe extraction", exc) from exc

    stderr_text = (stderr_bytes or b"").decode("utf-8", errors="replace")
    timestamps = parse_showinfo_timestamps(stderr_text)
    raw_frames = sorted(out_dir.glob("raw_*.jpg"))
    if not raw_frames:
        return []

    candidates: list[tuple[float, Path]] = []
    for idx, frame_path in enumerate(raw_frames):
        ts = timestamps[idx] if idx < len(timestamps) else float(idx)
        candidates.append((ts, frame_path))

    slides = deduplicate_keyframes(candidates, phash_threshold=phash_threshold)
    logger.info(
        "Extracted %d raw keyframes -> %d unique slides (scene>%s, phash<=%d)",
        len(raw_frames),
        len(slides),
        scene_threshold,
        phash_threshold,
    )
    return slides
