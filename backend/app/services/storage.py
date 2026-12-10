import mimetypes
import os
import shutil
import tempfile
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any, Protocol

from fastapi import UploadFile

from app.core.config import get_settings

CHUNK_SIZE = 1024 * 1024  # 1 MiB streaming buffer

ALLOWED_EXTENSIONS: dict[str, tuple[str, str]] = {
    ".mp4": ("video/mp4", "video"),
    ".mkv": ("video/x-matroska", "video"),
    ".mp3": ("audio/mpeg", "audio"),
    ".wav": ("audio/wav", "audio"),
}


class StorageError(Exception):
    """Base storage failure."""


class FileTooLargeError(StorageError):
    """Raised when an upload exceeds MAX_UPLOAD_MB."""


class EmptyFileError(StorageError):
    """Raised when an upload contains zero bytes."""


def sanitize_key(key: str) -> str:
    """Validate a relative POSIX storage key against traversal and unsafe characters."""
    if not key or "\x00" in key or "\\" in key or key.startswith("/"):
        raise ValueError(f"Invalid storage key: {key!r}")
    posix = PurePosixPath(key)
    if any(part in ("", ".", "..") for part in posix.parts):
        raise ValueError(f"Unsafe storage key: {key!r}")
    return posix.as_posix()


def detect_media_info(filename_or_key: str) -> tuple[str, str, str]:
    """Return (extension, mime_type, media_type) or raise ValueError if unsupported."""
    ext = Path(filename_or_key).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_EXTENSIONS))
        raise ValueError(f"Unsupported file format {ext or '(none)'!r}. Allowed: {allowed}")
    mime_type, media_type = ALLOWED_EXTENSIONS[ext]
    return ext, mime_type, media_type


def guess_mime_type(key: str) -> str:
    ext = Path(key).suffix.lower()
    if ext in ALLOWED_EXTENSIONS:
        return ALLOWED_EXTENSIONS[ext][0]
    guessed, _ = mimetypes.guess_type(key)
    return guessed or "application/octet-stream"


def job_source_key(job_id: str, ext: str) -> str:
    return sanitize_key(f"jobs/{job_id}/source{ext.lower()}")


def job_audio_key(job_id: str) -> str:
    return sanitize_key(f"jobs/{job_id}/audio.wav")


def job_slide_key(job_id: str, frame_index: int) -> str:
    return sanitize_key(f"jobs/{job_id}/slides/frame_{frame_index:04d}.jpg")


def job_prefix(job_id: str) -> str:
    return sanitize_key(f"jobs/{job_id}")


class StorageBackend(Protocol):
    async def save_upload_file(self, key: str, upload: UploadFile, max_bytes: int) -> int: ...

    def put_file(self, key: str, local_path: Path) -> None: ...

    def materialize_to_path(self, key: str, dest_path: Path) -> Path: ...

    def resolve_local_path(self, key: str) -> Path | None: ...

    def presigned_get_url(self, key: str, expires_seconds: int = 3600) -> str | None: ...

    def delete_prefix(self, prefix: str) -> None: ...


class LocalStorageBackend:
    """Zero-cost local volume storage backend (default)."""

    def __init__(self, root_dir: str | Path) -> None:
        self.root = Path(root_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _safe_path(self, key: str) -> Path:
        clean = sanitize_key(key)
        target = (self.root / clean).resolve()
        if not target.is_relative_to(self.root):
            raise ValueError(f"Path escapes storage root: {key!r}")
        return target

    async def save_upload_file(self, key: str, upload: UploadFile, max_bytes: int) -> int:
        target = self._safe_path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_suffix(target.suffix + ".part")
        total = 0
        try:
            with tmp_path.open("wb") as out:
                while chunk := await upload.read(CHUNK_SIZE):
                    total += len(chunk)
                    if total > max_bytes:
                        raise FileTooLargeError(
                            f"Upload exceeds limit of {max_bytes // (1024 * 1024)} MB"
                        )
                    out.write(chunk)
            if total == 0:
                raise EmptyFileError("Uploaded file is empty")
            os.replace(tmp_path, target)
            return total
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    def put_file(self, key: str, local_path: Path) -> None:
        target = self._safe_path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        if local_path.resolve() == target:
            return
        tmp_path = target.with_suffix(target.suffix + ".part")
        try:
            shutil.copyfile(local_path, tmp_path)
            os.replace(tmp_path, target)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    def materialize_to_path(self, key: str, dest_path: Path) -> Path:
        path = self._safe_path(key)
        if not path.is_file():
            raise FileNotFoundError(f"Stored object not found: {key}")
        return path

    def resolve_local_path(self, key: str) -> Path | None:
        path = self._safe_path(key)
        return path if path.is_file() else None

    def presigned_get_url(self, key: str, expires_seconds: int = 3600) -> str | None:
        return None

    def delete_prefix(self, prefix: str) -> None:
        target = self._safe_path(prefix)
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
        elif target.is_file():
            target.unlink(missing_ok=True)


class S3StorageBackend:
    """S3-compatible storage backend (works with Cloudflare R2 free tier, MinIO, AWS S3)."""

    def __init__(
        self,
        *,
        bucket: str,
        region: str,
        endpoint_url: str = "",
        access_key_id: str = "",
        secret_access_key: str = "",
    ) -> None:
        if not bucket:
            raise ValueError("S3_BUCKET must be set when STORAGE_BACKEND=s3")
        import boto3  # Lazy import so local mode pays zero boto3 startup cost

        self.bucket = bucket
        kwargs: dict[str, Any] = {"region_name": region}
        if endpoint_url:
            kwargs["endpoint_url"] = endpoint_url
        if access_key_id and secret_access_key:
            kwargs["aws_access_key_id"] = access_key_id
            kwargs["aws_secret_access_key"] = secret_access_key
        self._client = boto3.client("s3", **kwargs)

    async def save_upload_file(self, key: str, upload: UploadFile, max_bytes: int) -> int:
        clean = sanitize_key(key)
        total = 0
        with tempfile.NamedTemporaryFile(delete=True) as tmp:
            while chunk := await upload.read(CHUNK_SIZE):
                total += len(chunk)
                if total > max_bytes:
                    raise FileTooLargeError(
                        f"Upload exceeds limit of {max_bytes // (1024 * 1024)} MB"
                    )
                tmp.write(chunk)
            if total == 0:
                raise EmptyFileError("Uploaded file is empty")
            tmp.flush()
            tmp.seek(0)
            self._client.upload_fileobj(
                tmp,
                self.bucket,
                clean,
                ExtraArgs={"ContentType": guess_mime_type(clean)},
            )
        return total

    def put_file(self, key: str, local_path: Path) -> None:
        clean = sanitize_key(key)
        self._client.upload_file(
            str(local_path),
            self.bucket,
            clean,
            ExtraArgs={"ContentType": guess_mime_type(clean)},
        )

    def materialize_to_path(self, key: str, dest_path: Path) -> Path:
        clean = sanitize_key(key)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        self._client.download_file(self.bucket, clean, str(dest_path))
        return dest_path

    def resolve_local_path(self, key: str) -> Path | None:
        return None

    def presigned_get_url(self, key: str, expires_seconds: int = 3600) -> str | None:
        clean = sanitize_key(key)
        return str(
            self._client.generate_presigned_url(
                "get_object",
                Params={"Bucket": self.bucket, "Key": clean},
                ExpiresIn=expires_seconds,
            )
        )

    def delete_prefix(self, prefix: str) -> None:
        clean = sanitize_key(prefix).rstrip("/") + "/"
        paginator = self._client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=clean):
            objects = [{"Key": obj["Key"]} for obj in page.get("Contents", [])]
            if objects:
                self._client.delete_objects(Bucket=self.bucket, Delete={"Objects": objects})


@lru_cache(maxsize=1)
def get_storage() -> StorageBackend:
    settings = get_settings()
    if settings.storage_backend == "s3":
        return S3StorageBackend(
            bucket=settings.s3_bucket,
            region=settings.s3_region,
            endpoint_url=settings.s3_endpoint_url,
            access_key_id=settings.aws_access_key_id,
            secret_access_key=settings.aws_secret_access_key,
        )
    return LocalStorageBackend(settings.local_storage_dir)
