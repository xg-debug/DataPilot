from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class UserStatus(str, Enum):
    PENDING_EMAIL = "PENDING_EMAIL"
    ACTIVE = "ACTIVE"
    DISABLED = "DISABLED"


class UserPublic(BaseModel):
    id: str
    email: str
    status: UserStatus
    email_verified_at: Optional[datetime] = None
    created_at: datetime


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=8, max_length=128)


class RegisterResponse(BaseModel):
    email: str
    user_status: UserStatus
    verification_required: bool = True
    message: str


class VerifyEmailRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(..., min_length=3, max_length=255)
    code: str = Field(..., pattern=r"^\d{6}$")


class VerifyEmailResponse(BaseModel):
    user: UserPublic
    message: str


class ResendVerificationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(..., min_length=3, max_length=255)


class ForgotPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(..., min_length=3, max_length=255)


class ResetPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(..., min_length=3, max_length=255)
    code: str = Field(..., pattern=r"^\d{6}$")
    new_password: str = Field(..., min_length=8, max_length=128)


class ResetPasswordResponse(BaseModel):
    revoked_sessions: int
    message: str


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=1, max_length=128)


class AuthTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user_status: UserStatus
    user: UserPublic
    message: Optional[str] = None


class AcceptedMessageResponse(BaseModel):
    message: str


class LogoutResponse(BaseModel):
    message: str
