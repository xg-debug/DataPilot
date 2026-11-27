from __future__ import annotations

import uuid
from typing import Annotated, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile, status
from pydantic import BaseModel, Field

from app.core.config import Settings, get_settings
from app.core.errors import AppError, ErrorCode
from app.core.storage import (
    ObjectStorage,
    StorageCategory,
    StorageError,
    StorageObjectNotFoundError,
    assert_object_key_owned_by,
    build_owner_object_key,
    create_download_token,
    decode_download_token,
    get_object_storage,
    sanitize_filename,
)
from app.modules.identity.deps import get_current_active_user
from app.modules.identity.models import AppUser

router = APIRouter(
    prefix="/storage",
    tags=["storage"],
    dependencies=[Depends(get_current_active_user)],
)


class SignDownloadRequest(BaseModel):
    object_key: str = Field(min_length=1, max_length=512)
    expires_seconds: Optional[int] = Field(default=None, ge=1)


@router.post("/objects", status_code=status.HTTP_201_CREATED)
async def upload_object(
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    storage: Annotated[ObjectStorage, Depends(get_object_storage)],
    settings: Annotated[Settings, Depends(get_settings)],
    file: Annotated[UploadFile, File(...)],
    category: Annotated[StorageCategory, Form()] = "uploads",
) -> dict:
    """Upload a user-scoped object into private MinIO storage (D-12 / P1-06)."""
    max_bytes = max(1, settings.upload_max_mb) * 1024 * 1024
    raw_bytes = await file.read(max_bytes + 1)
    if len(raw_bytes) > max_bytes:
        raise AppError(
            code=ErrorCode.RESOURCE_LIMIT_EXCEEDED,
            message=f"上传文件大小超过系统限制（上限 {settings.upload_max_mb} MB）。",
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            details={"upload_max_mb": settings.upload_max_mb},
        )
    if len(raw_bytes) == 0:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="上传文件不能为空。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    safe_name = sanitize_filename(file.filename)
    object_key = build_owner_object_key(
        owner_id=current_user.id,
        category=category,
        object_id=uuid.uuid4(),
        filename=safe_name,
    )
    content_type = file.content_type or "application/octet-stream"
    try:
        meta = storage.put_object(
            object_key=object_key,
            data=raw_bytes,
            content_type=content_type,
            metadata={"owner_id": str(current_user.id), "original_filename": safe_name},
        )
    except StorageError as exc:
        raise AppError(
            code=ErrorCode.TASK_FAILED,
            message="私有对象存储写入失败，请稍后重试。",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        ) from exc

    return {
        "object_key": meta.object_key,
        "bucket": meta.bucket,
        "size_bytes": meta.size_bytes,
        "content_type": meta.content_type,
        "etag": meta.etag,
        "original_filename": meta.original_filename,
    }


@router.post("/objects/sign-download")
async def sign_download_url(
    payload: SignDownloadRequest,
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    storage: Annotated[ObjectStorage, Depends(get_object_storage)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    """Issue a short-lived server-authenticated download link for an owned object (D-12)."""
    assert_object_key_owned_by(payload.object_key, current_user.id)
    try:
        meta = storage.stat_object(payload.object_key)
    except StorageObjectNotFoundError as exc:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="文件对象不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        ) from exc

    token, expires_at = create_download_token(
        owner_id=current_user.id,
        object_key=meta.object_key,
        filename=meta.original_filename,
        expires_seconds=payload.expires_seconds,
    )
    return {
        "object_key": meta.object_key,
        "download_token": token,
        "download_url": f"{settings.api_prefix}/storage/download?token={quote(token, safe='')}",
        "expires_at": expires_at.isoformat(),
    }


@router.get("/download")
async def download_signed_object(
    token: Annotated[str, Query(min_length=1)],
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    storage: Annotated[ObjectStorage, Depends(get_object_storage)],
) -> Response:
    """Stream private object bytes only after verifying signed token and caller ownership (AC-40)."""
    claims = decode_download_token(token)
    token_owner_id = str(claims.get("sub", ""))
    object_key = str(claims.get("object_key", ""))
    if token_owner_id != str(current_user.id) or not object_key.startswith(f"users/{current_user.id}/"):
        raise AppError(
            code=ErrorCode.FORBIDDEN,
            message="无权访问该文件资源。",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    assert_object_key_owned_by(object_key, current_user.id)
    try:
        data, content_type = storage.get_object(object_key)
    except StorageObjectNotFoundError as exc:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="文件对象不存在或已被删除。",
            status_code=status.HTTP_404_NOT_FOUND,
        ) from exc

    filename = sanitize_filename(str(claims.get("filename") or object_key.rsplit("/", 1)[-1]))
    ascii_fallback = filename.encode("ascii", "ignore").decode("ascii") or "download.bin"
    disposition = (
        f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{quote(filename)}"
    )
    return Response(
        content=data,
        media_type=content_type or "application/octet-stream",
        headers={
            "Content-Disposition": disposition,
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete("/objects")
async def delete_object(
    object_key: Annotated[str, Query(min_length=1, max_length=512)],
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
    storage: Annotated[ObjectStorage, Depends(get_object_storage)],
) -> dict:
    """Delete an owned private storage object."""
    assert_object_key_owned_by(object_key, current_user.id)
    try:
        storage.delete_object(object_key)
    except StorageObjectNotFoundError as exc:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            message="文件对象不存在。",
            status_code=status.HTTP_404_NOT_FOUND,
        ) from exc
    return {"deleted": True, "object_key": object_key}
