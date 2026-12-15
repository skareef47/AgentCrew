"""File storage abstraction (Phase 6).

Local-disk backend by default (dev/tests), S3-compatible (Cloudflare R2,
Supabase Storage, AWS S3, MinIO) when STORAGE_BACKEND=s3. Keys are opaque
and path-traversal-safe; bytes are never served directly — downloads go
through an authorized API route.
"""
from __future__ import annotations

import uuid
from pathlib import Path

from app.core.config import get_settings
from app.core.errors import bad_request


def _safe_segments(*parts: str) -> list[str]:
    out: list[str] = []
    for part in parts:
        cleaned = str(part).replace("\\", "/").strip("/")
        if any(seg in ("..", "") for seg in cleaned.split("/")):
            raise bad_request("Invalid storage path")
        out.append(cleaned)
    return out


def build_key(workspace_id: uuid.UUID, document_id: uuid.UUID, filename: str) -> str:
    suffix = Path(filename or "file").suffix.lower()[:12]
    return "/".join(_safe_segments(str(workspace_id), f"{document_id}{suffix}"))


class LocalStorage:
    name = "local"

    def __init__(self) -> None:
        self.root = Path(get_settings().storage_local_dir).resolve()

    def _path(self, key: str) -> Path:
        path = (self.root / "/".join(_safe_segments(key))).resolve()
        if not str(path).startswith(str(self.root)):
            raise bad_request("Invalid storage path")
        return path

    def save(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def read(self, key: str) -> bytes:
        path = self._path(key)
        if not path.exists():
            raise FileNotFoundError(key)
        return path.read_bytes()

    def delete(self, key: str) -> None:
        path = self._path(key)
        if path.exists():
            path.unlink()


class S3Storage:
    name = "s3"

    def __init__(self) -> None:
        settings = get_settings()
        if not settings.s3_bucket:
            raise bad_request("S3 storage selected but S3_BUCKET is not configured")
        import boto3

        self.bucket = settings.s3_bucket
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url or None,
            aws_access_key_id=settings.s3_access_key_id or None,
            aws_secret_access_key=settings.s3_secret_access_key or None,
            region_name=settings.s3_region or "auto",
        )

    def save(self, key: str, data: bytes) -> None:
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data)

    def read(self, key: str) -> bytes:
        response = self.client.get_object(Bucket=self.bucket, Key=key)
        return response["Body"].read()

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=key)


_storage = None


def get_storage():
    global _storage
    if _storage is None:
        _storage = S3Storage() if get_settings().storage_backend == "s3" else LocalStorage()
    return _storage
