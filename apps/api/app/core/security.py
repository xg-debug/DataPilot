from __future__ import annotations

import hashlib
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import jwt
from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import status

from app.core.config import get_settings
from app.core.errors import AppError, ErrorCode

_ph = PasswordHasher(type=Type.ID)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def ensure_utc(dt: datetime) -> datetime:
    """Normalize naive/offset datetimes (e.g. SQLite readbacks) to UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def normalize_email(raw_email: str) -> str:
    """Strip, lowercase, and validate email address format."""
    normalized = raw_email.strip().lower()
    if not normalized or len(normalized) > 255 or not _EMAIL_RE.match(normalized):
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="邮箱格式不正确。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    return normalized


def validate_password_strength(password: str) -> None:
    """Enforce baseline password length and character diversity (8..128, letter + digit)."""
    if len(password) < 8 or len(password) > 128:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="密码长度须为 8 到 128 个字符。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    has_letter = any(ch.isalpha() for ch in password)
    has_digit = any(ch.isdigit() for ch in password)
    if not (has_letter and has_digit):
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="密码须同时包含字母和数字。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _ph.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def hash_token(raw_token: str) -> str:
    """Hash one-time email/reset or refresh tokens before database storage (SDD §11.1)."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_opaque_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def create_access_token(user_id: str, extra_claims: Optional[Dict[str, Any]] = None) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    payload: Dict[str, Any] = {
        "sub": user_id,
        "type": "access",
        "jti": str(uuid.uuid4()),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=settings.access_token_expire_minutes)).timestamp()),
    }
    if extra_claims:
        payload.update(extra_claims)
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> Dict[str, Any]:
    """Decode and verify JWT access token signature, expiry, and token type."""
    settings = get_settings()
    auth_headers = {"WWW-Authenticate": "Bearer"}
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "exp", "iat", "type"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise AppError(
            code=ErrorCode.TOKEN_EXPIRED,
            message="访问令牌已过期，请刷新会话。",
            status_code=status.HTTP_401_UNAUTHORIZED,
            headers=auth_headers,
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise AppError(
            code=ErrorCode.INVALID_TOKEN,
            message="无效的访问令牌。",
            status_code=status.HTTP_401_UNAUTHORIZED,
            headers=auth_headers,
        ) from exc

    if payload.get("type") != "access" or not payload.get("sub"):
        raise AppError(
            code=ErrorCode.INVALID_TOKEN,
            message="无效的访问令牌类型。",
            status_code=status.HTTP_401_UNAUTHORIZED,
            headers=auth_headers,
        )
    return payload
