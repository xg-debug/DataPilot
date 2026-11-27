from __future__ import annotations

import uuid
from typing import Annotated
from urllib.parse import urlparse

from fastapi import Depends, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.errors import AppError, ErrorCode
from app.core.security import decode_access_token
from app.modules.identity.models import AppUser


def _extract_bearer_token(request: Request) -> str:
    auth_header = request.headers.get("Authorization")
    if not auth_header:
        raise AppError(
            code=ErrorCode.AUTHENTICATION_REQUIRED,
            message="请先登录。",
            status_code=status.HTTP_401_UNAUTHORIZED,
            headers={"WWW-Authenticate": "Bearer"},
        )
    parts = auth_header.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise AppError(
            code=ErrorCode.INVALID_TOKEN,
            message="无效的认证请求头格式。",
            status_code=status.HTTP_401_UNAUTHORIZED,
            headers={"WWW-Authenticate": "Bearer"},
        )
    return parts[1].strip()


def get_current_active_user(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> AppUser:
    """Authenticate Bearer JWT and require an ACTIVE verified account."""
    token = _extract_bearer_token(request)
    payload = decode_access_token(token)
    try:
        user_uuid = uuid.UUID(str(payload["sub"]))
    except ValueError as exc:
        raise AppError(
            code=ErrorCode.INVALID_TOKEN,
            message="无效的用户令牌标识。",
            status_code=status.HTTP_401_UNAUTHORIZED,
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    user = db.scalar(select(AppUser).where(AppUser.id == user_uuid))
    if user is None:
        raise AppError(
            code=ErrorCode.INVALID_TOKEN,
            message="账号不存在或令牌已失效。",
            status_code=status.HTTP_401_UNAUTHORIZED,
            headers={"WWW-Authenticate": "Bearer"},
        )
    if user.status == "PENDING_EMAIL" or user.email_verified_at is None:
        raise AppError(
            code=ErrorCode.ACCOUNT_EMAIL_UNVERIFIED,
            message="账号尚未完成邮箱验证，禁止访问业务资源。",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    if user.status != "ACTIVE":
        raise AppError(
            code=ErrorCode.ACCOUNT_DISABLED,
            message="账号已被禁用，请联系管理员。",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    return user


def verify_cookie_csrf_origin(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    """Validate Origin header on cookie-authenticated endpoints when present."""
    origin = request.headers.get("Origin")
    if not origin:
        return
    parsed_origin = urlparse(origin)
    origin_base = f"{parsed_origin.scheme}://{parsed_origin.netloc}".lower()
    allowed = {
        f"{urlparse(item).scheme}://{urlparse(item).netloc}".lower()
        for item in settings.cors_origins
    }
    if origin_base not in allowed:
        raise AppError(
            code=ErrorCode.CSRF_ORIGIN_MISMATCH,
            message="非法请求来源，已拒绝执行Cookie认证操作。",
            status_code=status.HTTP_403_FORBIDDEN,
        )
