from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.errors import AppError, build_error_payload
from app.core.rate_limit import RateLimiter, enforce_rate_limit, get_rate_limiter
from app.core.security import normalize_email
from app.modules.identity import service
from app.modules.identity.deps import get_current_active_user, verify_cookie_csrf_origin
from app.modules.identity.mailer import MailSender, get_mail_sender
from app.modules.identity.models import AppUser
from app.modules.identity.schemas import (
    AcceptedMessageResponse,
    AuthTokenResponse,
    ForgotPasswordRequest,
    LoginRequest,
    LogoutResponse,
    RegisterRequest,
    RegisterResponse,
    ResendVerificationRequest,
    ResetPasswordRequest,
    ResetPasswordResponse,
    UserPublic,
    UserStatus,
    VerifyEmailRequest,
    VerifyEmailResponse,
)

router = APIRouter(prefix="/auth", tags=["identity"])


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _set_refresh_cookie(response: Response, raw_refresh: str, settings: Settings) -> None:
    response.set_cookie(
        key=settings.refresh_cookie_name,
        value=raw_refresh,
        max_age=settings.refresh_token_expire_days * 24 * 60 * 60,
        httponly=True,
        secure=settings.refresh_cookie_secure,
        samesite=settings.refresh_cookie_samesite,
        path=settings.refresh_cookie_path,
        domain=settings.refresh_cookie_domain,
    )


def _clear_refresh_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        key=settings.refresh_cookie_name,
        path=settings.refresh_cookie_path,
        domain=settings.refresh_cookie_domain,
        httponly=True,
        secure=settings.refresh_cookie_secure,
        samesite=settings.refresh_cookie_samesite,
    )


@router.post("/register", response_model=RegisterResponse, status_code=status.HTTP_202_ACCEPTED)
async def register(
    payload: RegisterRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    mail_sender: Annotated[MailSender, Depends(get_mail_sender)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> RegisterResponse:
    """Create PENDING_EMAIL account and dispatch verification email (P-01 / AC-01)."""
    ip = _client_ip(request)
    enforce_rate_limit(
        limiter,
        "auth:register:ip",
        ip,
        settings.auth_register_rate_limit,
        settings.auth_rate_limit_window_seconds,
    )
    user = service.register_user(
        db=db,
        mail_sender=mail_sender,
        settings=settings,
        email=payload.email,
        password=payload.password,
    )
    return RegisterResponse(
        email=user.email,
        user_status=UserStatus(user.status),
        verification_required=True,
        message="账号已创建，请查收邮箱中的 6 位数字验证码完成激活。",
    )


@router.post("/verify-email", response_model=VerifyEmailResponse)
async def verify_email(
    payload: VerifyEmailRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> VerifyEmailResponse:
    """Consume one-time 6-digit verification code and activate account (AC-42)."""
    normalized = normalize_email(payload.email)
    enforce_rate_limit(
        limiter,
        "auth:verify:ip",
        _client_ip(request),
        settings.auth_verify_email_rate_limit,
        settings.auth_rate_limit_window_seconds,
    )
    enforce_rate_limit(
        limiter,
        "auth:verify:email",
        normalized,
        settings.auth_verify_email_rate_limit,
        settings.auth_rate_limit_window_seconds,
    )
    user = service.verify_email_code(db=db, email=normalized, code=payload.code)
    return VerifyEmailResponse(
        user=service.to_user_public(user),
        message="邮箱验证成功，账号已激活，请登录。",
    )


@router.post(
    "/resend-verification",
    response_model=AcceptedMessageResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def resend_verification(
    payload: ResendVerificationRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    mail_sender: Annotated[MailSender, Depends(get_mail_sender)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AcceptedMessageResponse:
    """Anti-enumeration, rate-limited verification resend (P-01)."""
    normalized = normalize_email(payload.email)
    enforce_rate_limit(
        limiter,
        "auth:resend:ip",
        _client_ip(request),
        settings.auth_resend_rate_limit,
        settings.auth_rate_limit_window_seconds,
    )
    enforce_rate_limit(
        limiter,
        "auth:resend:email",
        normalized,
        settings.auth_resend_rate_limit,
        settings.auth_rate_limit_window_seconds,
    )
    service.resend_verification_email(
        db=db,
        mail_sender=mail_sender,
        settings=settings,
        email=normalized,
    )
    return AcceptedMessageResponse(
        message="如果该邮箱处于待验证状态，系统已重新发送验证码邮件。",
    )


@router.post(
    "/forgot-password",
    response_model=AcceptedMessageResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    mail_sender: Annotated[MailSender, Depends(get_mail_sender)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AcceptedMessageResponse:
    """Anti-enumeration password reset request (P-01)."""
    normalized = normalize_email(payload.email)
    enforce_rate_limit(
        limiter,
        "auth:forgot:ip",
        _client_ip(request),
        settings.auth_forgot_password_rate_limit,
        settings.auth_rate_limit_window_seconds,
    )
    enforce_rate_limit(
        limiter,
        "auth:forgot:email",
        normalized,
        settings.auth_forgot_password_rate_limit,
        settings.auth_rate_limit_window_seconds,
    )
    service.request_password_reset(
        db=db,
        mail_sender=mail_sender,
        settings=settings,
        email=normalized,
    )
    return AcceptedMessageResponse(
        message="如果该邮箱已注册且已激活，系统已发送重置密码验证码邮件。",
    )


@router.post("/reset-password", response_model=ResetPasswordResponse)
async def reset_password(
    payload: ResetPasswordRequest,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ResetPasswordResponse:
    """Reset password using one-time 6-digit RESET_PASSWORD code and revoke all refresh sessions (AC-43)."""
    normalized = normalize_email(payload.email)
    enforce_rate_limit(
        limiter,
        "auth:reset:ip",
        _client_ip(request),
        settings.auth_reset_password_rate_limit,
        settings.auth_rate_limit_window_seconds,
    )
    enforce_rate_limit(
        limiter,
        "auth:reset:email",
        normalized,
        settings.auth_reset_password_rate_limit,
        settings.auth_rate_limit_window_seconds,
    )
    revoked_count = service.reset_password_with_code(
        db=db,
        email=normalized,
        code=payload.code,
        new_password=payload.new_password,
    )
    _clear_refresh_cookie(response, settings)
    return ResetPasswordResponse(
        revoked_sessions=revoked_count,
        message="密码重置成功，该账号下其他设备的登录状态已注销，请使用新密码登录。",
    )


@router.post("/login", response_model=AuthTokenResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthTokenResponse:
    """Authenticate verified user and issue JWT Access + HttpOnly Refresh Cookie (D-11 / AC-41)."""
    normalized = normalize_email(payload.email)
    ip = _client_ip(request)
    enforce_rate_limit(
        limiter,
        "auth:login:ip",
        ip,
        settings.auth_login_rate_limit,
        settings.auth_rate_limit_window_seconds,
    )
    enforce_rate_limit(
        limiter,
        "auth:login:email",
        normalized,
        settings.auth_login_rate_limit,
        settings.auth_rate_limit_window_seconds,
    )
    user, access_token, raw_refresh, expires_in = service.login_user(
        db=db,
        settings=settings,
        email=normalized,
        password=payload.password,
        user_agent=request.headers.get("User-Agent"),
        ip_address=ip,
    )
    _set_refresh_cookie(response, raw_refresh, settings)
    return AuthTokenResponse(
        access_token=access_token,
        expires_in=expires_in,
        user_status=UserStatus(user.status),
        user=service.to_user_public(user),
        message="登录成功。",
    )


@router.post(
    "/refresh",
    response_model=AuthTokenResponse,
    dependencies=[Depends(verify_cookie_csrf_origin)],
)
async def refresh_token(
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
):
    """Rotate HttpOnly refresh cookie and return a fresh JWT Access token (D-11)."""
    raw_refresh = request.cookies.get(settings.refresh_cookie_name)
    try:
        user, access_token, new_raw_refresh, expires_in = service.refresh_session(
            db=db,
            settings=settings,
            raw_refresh=raw_refresh,
            user_agent=request.headers.get("User-Agent"),
            ip_address=_client_ip(request),
        )
    except AppError as exc:
        err_response = JSONResponse(
            status_code=exc.status_code,
            content=build_error_payload(request, exc.code, exc.message, exc.details),
            headers=exc.headers,
        )
        _clear_refresh_cookie(err_response, settings)
        return err_response

    _set_refresh_cookie(response, new_raw_refresh, settings)
    return AuthTokenResponse(
        access_token=access_token,
        expires_in=expires_in,
        user_status=UserStatus(user.status),
        user=service.to_user_public(user),
    )


@router.post(
    "/logout",
    response_model=LogoutResponse,
    dependencies=[Depends(verify_cookie_csrf_origin)],
)
async def logout(
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> LogoutResponse:
    """Revoke current device refresh session and clear HttpOnly cookie."""
    raw_refresh = request.cookies.get(settings.refresh_cookie_name)
    service.logout_session(db=db, raw_refresh=raw_refresh)
    _clear_refresh_cookie(response, settings)
    return LogoutResponse(message="已安全退出当前设备的登录。")


@router.get("/me", response_model=UserPublic)
async def get_me(
    current_user: Annotated[AppUser, Depends(get_current_active_user)],
) -> UserPublic:
    """Return authenticated active user profile."""
    return service.to_user_public(current_user)
