from __future__ import annotations

import hashlib
import io
import os
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from threading import Lock
from typing import Any, Callable, Dict, Literal, Optional, Protocol, Tuple
from urllib.parse import quote, urlencode

import jwt
from fastapi import status
from minio import Minio
from minio.error import S3Error

from app.core.config import Settings, get_settings
from app.core.errors import AppError, ErrorCode

StorageCategory = Literal["uploads", "exports"]
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+")
_OWNER_KEY_RE = re.compile(
    r"^users/(?P<owner_id>[0-9a-fA-F-]{36})/(?P<category>uploads|exports)/"
    r"(?P<object_id>[0-9a-fA-F-]{36})/(?P<filename>[^/\\]+)$"
)


class StorageError(Exception):
    """Base error raised by private object storage operations."""


class StorageObjectNotFoundError(StorageError):
    """Raised when the requested object does not exist in storage."""


@dataclass(frozen=True)
class ObjectMetadata:
    """Metadata describing a stored object in private storage."""

    object_key: str
    owner_id: Optional[uuid.UUID]
    bucket: str
    size_bytes: int
    content_type: str
    etag: str
    original_filename: str


class ObjectStorage(Protocol):
    """Abstraction over private MinIO object storage (D-12 / P1-06)."""

    def ensure_private_bucket(self) -> None: ...

    def put_object(
        self,
        object_key: str,
        data: bytes,
        content_type: str,
        metadata: Optional[Dict[str, str]] = None,
    ) -> ObjectMetadata: ...

    def get_object(self, object_key: str) -> Tuple[bytes, str]: ...

    def stat_object(self, object_key: str) -> ObjectMetadata: ...

    def delete_object(self, object_key: str) -> None: ...

    def object_exists(self, object_key: str) -> bool: ...

    def generate_presigned_download_url(
        self,
        object_key: str,
        expires_seconds: Optional[int] = None,
    ) -> str: ...


def sanitize_filename(filename: Optional[str]) -> str:
    """Normalize an untrusted filename into a safe single-segment basename."""
    if not filename:
        return "file.bin"
    # Normalize both Windows and POSIX separators before taking basename
    normalized = filename.replace("\\", "/").split("/")[-1].strip()
    normalized = normalized.replace("\x00", "")
    # Strip leading dots and collapse traversal segments
    normalized = normalized.lstrip(".")
    cleaned = _SAFE_FILENAME_RE.sub("_", normalized).strip("._")
    if not cleaned or cleaned in {".", ".."}:
        return "file.bin"
    if len(cleaned) > 120:
        stem, ext = os.path.splitext(cleaned)
        ext = ext[:20]
        cleaned = f"{stem[: 120 - len(ext)]}{ext}"
    return cleaned


def build_owner_object_key(
    owner_id: uuid.UUID,
    category: StorageCategory,
    object_id: uuid.UUID,
    filename: Optional[str],
) -> str:
    """Build a strict owner-namespaced object key for private bucket isolation."""
    safe_name = sanitize_filename(filename)
    return f"users/{owner_id}/{category}/{object_id}/{safe_name}"


def parse_owner_id_from_key(object_key: str) -> Optional[uuid.UUID]:
    match = _OWNER_KEY_RE.match(object_key)
    if match is None:
        return None
    try:
        return uuid.UUID(match.group("owner_id"))
    except ValueError:
        return None


def assert_object_key_owned_by(object_key: str, owner_id: uuid.UUID) -> None:
    """Verify object_key is path-safe and strictly scoped to owner_id; raise 404 otherwise."""
    if (
        not object_key
        or "\x00" in object_key
        or "\\" in object_key
        or object_key.startswith("/")
        or ".." in object_key.split("/")
    ):
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="文件对象不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    expected_prefix = f"users/{owner_id}/"
    match = _OWNER_KEY_RE.match(object_key)
    if match is None or not object_key.startswith(expected_prefix):
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="文件对象不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        )


def clamp_download_ttl(expires_seconds: Optional[int], settings: Optional[Settings] = None) -> int:
    """Clamp signed download TTL into [1, settings.export_url_ttl_seconds]."""
    cfg = settings or get_settings()
    max_ttl = max(1, int(cfg.export_url_ttl_seconds))
    if expires_seconds is None:
        return max_ttl
    if expires_seconds < 1 or expires_seconds > max_ttl:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message=f"签名有效期必须在 1 到 {max_ttl} 秒之间。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    return int(expires_seconds)


def create_download_token(
    owner_id: uuid.UUID,
    object_key: str,
    filename: str,
    expires_seconds: Optional[int] = None,
    *,
    now: Optional[datetime] = None,
) -> Tuple[str, datetime]:
    """Issue a short-lived server-signed JWT download token bound to owner and object_key."""
    settings = get_settings()
    ttl = clamp_download_ttl(expires_seconds, settings)
    issued_at = now or datetime.now(timezone.utc)
    expires_at = issued_at + timedelta(seconds=ttl)
    payload = {
        "sub": str(owner_id),
        "type": "object_download",
        "object_key": object_key,
        "filename": sanitize_filename(filename),
        "jti": str(uuid.uuid4()),
        "iat": int(issued_at.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)
    return token, expires_at


def decode_download_token(token: str) -> Dict[str, Any]:
    """Decode and validate a signed download token."""
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "type", "object_key", "exp", "iat"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise AppError(
            code=ErrorCode.TOKEN_EXPIRED,
            message="下载链接已过期，请重新生成。",
            status_code=status.HTTP_403_FORBIDDEN,
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise AppError(
            code=ErrorCode.INVALID_TOKEN,
            message="无效的下载链接凭证。",
            status_code=status.HTTP_403_FORBIDDEN,
        ) from exc

    if payload.get("type") != "object_download" or not payload.get("object_key"):
        raise AppError(
            code=ErrorCode.INVALID_TOKEN,
            message="无效的下载链接类型。",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    return payload


class MinioObjectStorage:
    """Private MinIO object storage implementation (D-12)."""

    def __init__(
        self,
        endpoint: str,
        access_key: str,
        secret_key: str,
        bucket: str,
        secure: bool = False,
        max_url_ttl_seconds: int = 900,
    ) -> None:
        self.bucket = bucket
        self.max_url_ttl_seconds = max(1, max_url_ttl_seconds)
        self._client = Minio(
            endpoint=endpoint,
            access_key=access_key,
            secret_key=secret_key,
            secure=secure,
        )

    def ensure_private_bucket(self) -> None:
        try:
            if not self._client.bucket_exists(self.bucket):
                self._client.make_bucket(self.bucket)
            # Explicitly remove any bucket policy so anonymous reads/writes are blocked
            self._client.delete_bucket_policy(self.bucket)
        except S3Error as exc:
            raise StorageError(f"Failed to ensure private bucket: {exc.code}") from exc

    def put_object(
        self,
        object_key: str,
        data: bytes,
        content_type: str,
        metadata: Optional[Dict[str, str]] = None,
    ) -> ObjectMetadata:
        self.ensure_private_bucket()
        safe_meta = {k: str(v) for k, v in (metadata or {}).items()}
        stream = io.BytesIO(data)
        try:
            result = self._client.put_object(
                bucket_name=self.bucket,
                object_name=object_key,
                data=stream,
                length=len(data),
                content_type=content_type or "application/octet-stream",
                metadata=safe_meta,
            )
        except S3Error as exc:
            raise StorageError(f"Failed to put object: {exc.code}") from exc

        filename = safe_meta.get("original_filename") or object_key.rsplit("/", 1)[-1]
        return ObjectMetadata(
            object_key=object_key,
            owner_id=parse_owner_id_from_key(object_key),
            bucket=self.bucket,
            size_bytes=len(data),
            content_type=content_type or "application/octet-stream",
            etag=(result.etag or "").strip('"'),
            original_filename=filename,
        )

    def get_object(self, object_key: str) -> Tuple[bytes, str]:
        response = None
        try:
            response = self._client.get_object(self.bucket, object_key)
            content_type = response.headers.get("Content-Type", "application/octet-stream")
            return response.read(), content_type
        except S3Error as exc:
            if exc.code in {"NoSuchKey", "NoSuchBucket", "ResourceNotFound"}:
                raise StorageObjectNotFoundError(object_key) from exc
            raise StorageError(f"Failed to read object: {exc.code}") from exc
        finally:
            if response is not None:
                response.close()
                response.release_conn()

    def stat_object(self, object_key: str) -> ObjectMetadata:
        try:
            stat = self._client.stat_object(self.bucket, object_key)
        except S3Error as exc:
            if exc.code in {"NoSuchKey", "NoSuchBucket", "ResourceNotFound"}:
                raise StorageObjectNotFoundError(object_key) from exc
            raise StorageError(f"Failed to stat object: {exc.code}") from exc

        meta_dict = stat.metadata or {}
        original_name = (
            meta_dict.get("x-amz-meta-original_filename")
            or meta_dict.get("X-Amz-Meta-Original_filename")
            or object_key.rsplit("/", 1)[-1]
        )
        return ObjectMetadata(
            object_key=object_key,
            owner_id=parse_owner_id_from_key(object_key),
            bucket=self.bucket,
            size_bytes=int(stat.size or 0),
            content_type=stat.content_type or "application/octet-stream",
            etag=(stat.etag or "").strip('"'),
            original_filename=original_name,
        )

    def delete_object(self, object_key: str) -> None:
        if not self.object_exists(object_key):
            raise StorageObjectNotFoundError(object_key)
        try:
            self._client.remove_object(self.bucket, object_key)
        except S3Error as exc:
            raise StorageError(f"Failed to delete object: {exc.code}") from exc

    def object_exists(self, object_key: str) -> bool:
        try:
            self._client.stat_object(self.bucket, object_key)
            return True
        except S3Error as exc:
            if exc.code in {"NoSuchKey", "NoSuchBucket", "ResourceNotFound"}:
                return False
            raise StorageError(f"Failed to check object existence: {exc.code}") from exc

    def generate_presigned_download_url(
        self,
        object_key: str,
        expires_seconds: Optional[int] = None,
    ) -> str:
        if not self.object_exists(object_key):
            raise StorageObjectNotFoundError(object_key)
        ttl = (
            self.max_url_ttl_seconds
            if expires_seconds is None
            else max(1, min(int(expires_seconds), self.max_url_ttl_seconds))
        )
        try:
            return self._client.presigned_get_object(
                bucket_name=self.bucket,
                object_name=object_key,
                expires=timedelta(seconds=ttl),
            )
        except S3Error as exc:
            raise StorageError(f"Failed to sign download URL: {exc.code}") from exc


@dataclass
class _StoredEntry:
    data: bytes
    metadata: ObjectMetadata


class InMemoryObjectStorage:
    """Thread-safe in-memory private storage double for fast unit/integration tests."""

    def __init__(
        self,
        bucket: str = "datapilot-private",
        max_url_ttl_seconds: int = 900,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.bucket = bucket
        self.max_url_ttl_seconds = max(1, max_url_ttl_seconds)
        self._clock = clock
        self._lock = Lock()
        self._objects: Dict[str, _StoredEntry] = {}
        self.bucket_private: bool = True

    def ensure_private_bucket(self) -> None:
        self.bucket_private = True

    def put_object(
        self,
        object_key: str,
        data: bytes,
        content_type: str,
        metadata: Optional[Dict[str, str]] = None,
    ) -> ObjectMetadata:
        etag = hashlib.sha256(data).hexdigest()[:32]
        original_filename = (metadata or {}).get("original_filename") or object_key.rsplit("/", 1)[-1]
        meta = ObjectMetadata(
            object_key=object_key,
            owner_id=parse_owner_id_from_key(object_key),
            bucket=self.bucket,
            size_bytes=len(data),
            content_type=content_type or "application/octet-stream",
            etag=etag,
            original_filename=original_filename,
        )
        with self._lock:
            self._objects[object_key] = _StoredEntry(data=bytes(data), metadata=meta)
        return meta

    def get_object(self, object_key: str) -> Tuple[bytes, str]:
        with self._lock:
            entry = self._objects.get(object_key)
            if entry is None:
                raise StorageObjectNotFoundError(object_key)
            return entry.data, entry.metadata.content_type

    def stat_object(self, object_key: str) -> ObjectMetadata:
        with self._lock:
            entry = self._objects.get(object_key)
            if entry is None:
                raise StorageObjectNotFoundError(object_key)
            return entry.metadata

    def delete_object(self, object_key: str) -> None:
        with self._lock:
            if object_key not in self._objects:
                raise StorageObjectNotFoundError(object_key)
            del self._objects[object_key]

    def object_exists(self, object_key: str) -> bool:
        with self._lock:
            return object_key in self._objects

    def generate_presigned_download_url(
        self,
        object_key: str,
        expires_seconds: Optional[int] = None,
    ) -> str:
        if not self.object_exists(object_key):
            raise StorageObjectNotFoundError(object_key)
        ttl = (
            self.max_url_ttl_seconds
            if expires_seconds is None
            else max(1, min(int(expires_seconds), self.max_url_ttl_seconds))
        )
        exp = int(self._clock()) + ttl
        qs = urlencode({"key": object_key, "exp": exp})
        return f"https://minio.local/{self.bucket}/{quote(object_key)}?{qs}"


def build_object_storage(settings: Settings) -> ObjectStorage:
    return MinioObjectStorage(
        endpoint=settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        bucket=settings.minio_bucket,
        secure=settings.minio_secure,
        max_url_ttl_seconds=settings.export_url_ttl_seconds,
    )


@lru_cache(maxsize=1)
def _default_object_storage() -> ObjectStorage:
    return build_object_storage(get_settings())


def get_object_storage() -> ObjectStorage:
    return _default_object_storage()
