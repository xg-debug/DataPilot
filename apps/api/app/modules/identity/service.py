from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

from fastapi import status
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.core.security import (
    create_access_token,
    ensure_utc,
    generate_opaque_token,
    hash_password,
    hash_token,
    normalize_email,
    validate_password_strength,
    verify_password,
)
from app.modules.identity.mailer import (
    MailDeliveryError,
    MailSender,
    build_password_reset_email,
    build_verification_email,
)
from app.modules.identity.models import AppUser, AuthEmailToken, AuthRefreshSession
from app.modules.identity.schemas import UserPublic, UserStatus

PURPOSE_VERIFY_EMAIL = "VERIFY_EMAIL"
PURPOSE_RESET_PASSWORD = "RESET_PASSWORD"


def to_user_public(user: AppUser) -> UserPublic:
    return UserPublic(
        id=str(user.id),
        email=user.email,
        status=UserStatus(user.status),
        email_verified_at=ensure_utc(user.email_verified_at) if user.email_verified_at else None,
        created_at=ensure_utc(user.created_at),
    )


def _generate_verification_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def _hash_email_code(purpose: str, user_id: uuid.UUID, code: str) -> str:
    return hash_token(f"{purpose}:{user_id}:{code.strip()}")


def _issue_email_token(
    db: Session,
    user_id: uuid.UUID,
    purpose: str,
    expire_minutes: int,
    now: datetime,
) -> str:
    code = _generate_verification_code()
    db.execute(
        update(AuthEmailToken)
        .where(
            AuthEmailToken.user_id == user_id,
            AuthEmailToken.purpose == purpose,
            AuthEmailToken.consumed_at.is_(None),
        )
        .values(consumed_at=now)
    )
    record = AuthEmailToken(
        user_id=user_id,
        token_hash=_hash_email_code(purpose, user_id, code),
        purpose=purpose,
        expires_at=now + timedelta(minutes=expire_minutes),
    )
    db.add(record)
    return code


def register_user(
    db: Session,
    mail_sender: MailSender,
    settings: Settings,
    email: str,
    password: str,
) -> AppUser:
    """Register a PENDING_EMAIL user, store hashed verification code, and dispatch verification mail."""
    normalized_email = normalize_email(email)
    validate_password_strength(password)

    existing = db.scalar(select(AppUser).where(AppUser.email == normalized_email))
    if existing is not None:
        raise AppError(
            code=ErrorCode.EMAIL_ALREADY_EXISTS,
            message="该邮箱已注册，请直接登录或重新发送验证码。",
            status_code=status.HTTP_409_CONFLICT,
        )

    now = datetime.now(timezone.utc)
    user = AppUser(
        email=normalized_email,
        password_hash=hash_password(password),
        status=UserStatus.PENDING_EMAIL.value,
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            code=ErrorCode.EMAIL_ALREADY_EXISTS,
            message="该邮箱已注册，请直接登录或重新发送验证码。",
            status_code=status.HTTP_409_CONFLICT,
        ) from exc

    code = _issue_email_token(
        db=db,
        user_id=user.id,
        purpose=PURPOSE_VERIFY_EMAIL,
        expire_minutes=settings.email_verify_token_expire_minutes,
        now=now,
    )
    db.commit()
    db.refresh(user)

    message = build_verification_email(
        to_email=user.email,
        code=code,
        expire_minutes=settings.email_verify_token_expire_minutes,
    )
    try:
        mail_sender.send(message)
    except MailDeliveryError as exc:
        # Never activate account when mail delivery fails (SDD §11.1)
        raise AppError(
            code=ErrorCode.EMAIL_DELIVERY_FAILED,
            message="账号已创建但验证码发送失败，请稍后使用“重新发送验证码”。",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            details={"retryable": True, "user_status": user.status},
        ) from exc

    return user


def verify_email_code(db: Session, email: str, code: str) -> AppUser:
    """Verify one-time 6-digit email code and transition PENDING_EMAIL -> ACTIVE (AC-42)."""
    normalized_email = normalize_email(email)
    user = db.scalar(select(AppUser).where(AppUser.email == normalized_email))
    now = datetime.now(timezone.utc)

    token_row = None
    if user is not None:
        code_hash = _hash_email_code(PURPOSE_VERIFY_EMAIL, user.id, code)
        token_row = db.scalar(
            select(AuthEmailToken).where(
                AuthEmailToken.user_id == user.id,
                AuthEmailToken.token_hash == code_hash,
            )
        )

    if (
        user is None
        or token_row is None
        or token_row.purpose != PURPOSE_VERIFY_EMAIL
        or token_row.consumed_at is not None
        or ensure_utc(token_row.expires_at) <= now
    ):
        raise AppError(
            code=ErrorCode.INVALID_VERIFICATION_TOKEN,
            message="邮箱验证码无效、已使用或已过期，请重新发送验证码。",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    if user.status == UserStatus.DISABLED.value:
        raise AppError(
            code=ErrorCode.ACCOUNT_DISABLED,
            message="账号已被禁用，无法激活。",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    consume_result = db.execute(
        update(AuthEmailToken)
        .where(
            AuthEmailToken.id == token_row.id,
            AuthEmailToken.consumed_at.is_(None),
        )
        .values(consumed_at=now)
    )
    if consume_result.rowcount != 1:
        db.rollback()
        raise AppError(
            code=ErrorCode.INVALID_VERIFICATION_TOKEN,
            message="邮箱验证码已被使用，请勿重复提交。",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    if user.status == UserStatus.PENDING_EMAIL.value:
        user.status = UserStatus.ACTIVE.value
        user.email_verified_at = now
    db.execute(
        update(AuthEmailToken)
        .where(
            AuthEmailToken.user_id == user.id,
            AuthEmailToken.purpose == PURPOSE_VERIFY_EMAIL,
            AuthEmailToken.consumed_at.is_(None),
        )
        .values(consumed_at=now)
    )
    db.commit()
    db.refresh(user)
    return user


def resend_verification_email(
    db: Session,
    mail_sender: MailSender,
    settings: Settings,
    email: str,
) -> None:
    """Re-issue verification email for PENDING_EMAIL users without leaking account existence."""
    normalized_email = normalize_email(email)
    user = db.scalar(select(AppUser).where(AppUser.email == normalized_email))
    if user is None or user.status != UserStatus.PENDING_EMAIL.value:
        return

    now = datetime.now(timezone.utc)
    code = _issue_email_token(
        db=db,
        user_id=user.id,
        purpose=PURPOSE_VERIFY_EMAIL,
        expire_minutes=settings.email_verify_token_expire_minutes,
        now=now,
    )
    db.commit()

    message = build_verification_email(
        to_email=user.email,
        code=code,
        expire_minutes=settings.email_verify_token_expire_minutes,
    )
    try:
        mail_sender.send(message)
    except MailDeliveryError as exc:
        raise AppError(
            code=ErrorCode.EMAIL_DELIVERY_FAILED,
            message="验证码邮件发送失败，请稍后重试。",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            details={"retryable": True},
        ) from exc


def login_user(
    db: Session,
    settings: Settings,
    email: str,
    password: str,
    user_agent: Optional[str],
    ip_address: Optional[str],
) -> Tuple[AppUser, str, str, int]:
    """Authenticate user credentials, block PENDING_EMAIL (AC-41), and issue JWT + refresh session."""
    normalized_email = normalize_email(email)
    user = db.scalar(select(AppUser).where(AppUser.email == normalized_email))
    if user is None or not verify_password(password, user.password_hash):
        raise AppError(
            code=ErrorCode.INVALID_CREDENTIALS,
            message="邮箱或密码错误。",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    if user.status == UserStatus.PENDING_EMAIL.value or user.email_verified_at is None:
        raise AppError(
            code=ErrorCode.ACCOUNT_EMAIL_UNVERIFIED,
            message="账号尚未完成邮箱验证，请先输入邮箱验证码激活后再登录。",
            status_code=status.HTTP_403_FORBIDDEN,
            details={"user_status": UserStatus.PENDING_EMAIL.value},
        )
    if user.status != UserStatus.ACTIVE.value:
        raise AppError(
            code=ErrorCode.ACCOUNT_DISABLED,
            message="账号已被禁用，请联系管理员。",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    now = datetime.now(timezone.utc)
    raw_refresh = generate_opaque_token(48)
    session_row = AuthRefreshSession(
        user_id=user.id,
        jti_hash=hash_token(raw_refresh),
        family_id=uuid.uuid4(),
        user_agent=user_agent[:255] if user_agent else None,
        ip_address=ip_address[:64] if ip_address else None,
        expires_at=now + timedelta(days=settings.refresh_token_expire_days),
    )
    db.add(session_row)
    db.commit()

    access_token = create_access_token(
        user_id=str(user.id),
        extra_claims={"email": user.email},
    )
    expires_in = settings.access_token_expire_minutes * 60
    return user, access_token, raw_refresh, expires_in


def refresh_session(
    db: Session,
    settings: Settings,
    raw_refresh: Optional[str],
    user_agent: Optional[str],
    ip_address: Optional[str],
) -> Tuple[AppUser, str, str, int]:
    """Rotate HttpOnly refresh session and revoke whole family on token reuse."""
    if not raw_refresh:
        raise AppError(
            code=ErrorCode.REFRESH_TOKEN_INVALID,
            message="缺少刷新会话凭证，请重新登录。",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    now = datetime.now(timezone.utc)
    jti_hash_val = hash_token(raw_refresh)
    session_row = db.scalar(
        select(AuthRefreshSession).where(AuthRefreshSession.jti_hash == jti_hash_val)
    )
    if session_row is None:
        raise AppError(
            code=ErrorCode.REFRESH_TOKEN_INVALID,
            message="刷新会话无效，请重新登录。",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    if session_row.revoked_at is not None:
        # Refresh token reuse detected -> revoke entire token family immediately
        db.execute(
            update(AuthRefreshSession)
            .where(
                AuthRefreshSession.family_id == session_row.family_id,
                AuthRefreshSession.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
        db.commit()
        raise AppError(
            code=ErrorCode.REFRESH_TOKEN_INVALID,
            message="检测到刷新凭证异常复用，已撤销当前会话链，请重新登录。",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    if ensure_utc(session_row.expires_at) <= now:
        session_row.revoked_at = now
        db.commit()
        raise AppError(
            code=ErrorCode.REFRESH_TOKEN_INVALID,
            message="登录会话已过期，请重新登录。",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    user = db.scalar(select(AppUser).where(AppUser.id == session_row.user_id))
    if (
        user is None
        or user.status != UserStatus.ACTIVE.value
        or user.email_verified_at is None
    ):
        raise AppError(
            code=ErrorCode.REFRESH_TOKEN_INVALID,
            message="账号状态异常，无法续期。",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    revoke_res = db.execute(
        update(AuthRefreshSession)
        .where(
            AuthRefreshSession.id == session_row.id,
            AuthRefreshSession.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    if revoke_res.rowcount != 1:
        db.rollback()
        raise AppError(
            code=ErrorCode.REFRESH_TOKEN_INVALID,
            message="刷新会话状态并发冲突，请重新登录。",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    new_raw_refresh = generate_opaque_token(48)
    new_session = AuthRefreshSession(
        user_id=user.id,
        jti_hash=hash_token(new_raw_refresh),
        family_id=session_row.family_id,
        rotated_from_id=session_row.id,
        user_agent=user_agent[:255] if user_agent else None,
        ip_address=ip_address[:64] if ip_address else None,
        expires_at=now + timedelta(days=settings.refresh_token_expire_days),
    )
    db.add(new_session)
    db.commit()

    access_token = create_access_token(
        user_id=str(user.id),
        extra_claims={"email": user.email},
    )
    expires_in = settings.access_token_expire_minutes * 60
    return user, access_token, new_raw_refresh, expires_in


def logout_session(db: Session, raw_refresh: Optional[str]) -> None:
    """Revoke only the current device's refresh session on logout."""
    if not raw_refresh:
        return
    now = datetime.now(timezone.utc)
    db.execute(
        update(AuthRefreshSession)
        .where(
            AuthRefreshSession.jti_hash == hash_token(raw_refresh),
            AuthRefreshSession.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    db.commit()


def request_password_reset(
    db: Session,
    mail_sender: MailSender,
    settings: Settings,
    email: str,
) -> None:
    """Issue RESET_PASSWORD 6-digit code for ACTIVE accounts with anti-enumeration behavior."""
    normalized_email = normalize_email(email)
    user = db.scalar(select(AppUser).where(AppUser.email == normalized_email))
    if user is None or user.status != UserStatus.ACTIVE.value:
        return

    now = datetime.now(timezone.utc)
    code = _issue_email_token(
        db=db,
        user_id=user.id,
        purpose=PURPOSE_RESET_PASSWORD,
        expire_minutes=settings.password_reset_token_expire_minutes,
        now=now,
    )
    db.commit()

    message = build_password_reset_email(
        to_email=user.email,
        code=code,
        expire_minutes=settings.password_reset_token_expire_minutes,
    )
    try:
        mail_sender.send(message)
    except MailDeliveryError as exc:
        raise AppError(
            code=ErrorCode.EMAIL_DELIVERY_FAILED,
            message="重置密码验证码发送失败，请稍后重试。",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            details={"retryable": True},
        ) from exc


def reset_password_with_code(
    db: Session,
    email: str,
    code: str,
    new_password: str,
) -> int:
    """Reset password via one-time 6-digit RESET_PASSWORD code and revoke all refresh sessions (AC-43)."""
    validate_password_strength(new_password)

    normalized_email = normalize_email(email)
    now = datetime.now(timezone.utc)
    user = db.scalar(select(AppUser).where(AppUser.email == normalized_email))

    token_row = None
    if user is not None:
        code_hash = _hash_email_code(PURPOSE_RESET_PASSWORD, user.id, code)
        token_row = db.scalar(
            select(AuthEmailToken).where(
                AuthEmailToken.user_id == user.id,
                AuthEmailToken.token_hash == code_hash,
            )
        )

    if (
        user is None
        or token_row is None
        or token_row.purpose != PURPOSE_RESET_PASSWORD
        or token_row.consumed_at is not None
        or ensure_utc(token_row.expires_at) <= now
    ):
        raise AppError(
            code=ErrorCode.INVALID_VERIFICATION_TOKEN,
            message="密码重置验证码无效、已使用或已过期，请重新获取验证码。",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    if user.status != UserStatus.ACTIVE.value:
        raise AppError(
            code=ErrorCode.INVALID_VERIFICATION_TOKEN,
            message="该账号当前不可重置密码。",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    consume_res = db.execute(
        update(AuthEmailToken)
        .where(
            AuthEmailToken.id == token_row.id,
            AuthEmailToken.consumed_at.is_(None),
        )
        .values(consumed_at=now)
    )
    if consume_res.rowcount != 1:
        db.rollback()
        raise AppError(
            code=ErrorCode.INVALID_VERIFICATION_TOKEN,
            message="密码重置验证码已被使用，请重新申请。",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    user.password_hash = hash_password(new_password)
    db.execute(
        update(AuthEmailToken)
        .where(
            AuthEmailToken.user_id == user.id,
            AuthEmailToken.purpose == PURPOSE_RESET_PASSWORD,
            AuthEmailToken.consumed_at.is_(None),
        )
        .values(consumed_at=now)
    )
    revoke_res = db.execute(
        update(AuthRefreshSession)
        .where(
            AuthRefreshSession.user_id == user.id,
            AuthRefreshSession.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    db.commit()
    return int(revoke_res.rowcount or 0)
