from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from fastapi import HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.core.logging import sanitize_text

logger = logging.getLogger(__name__)


class ErrorCode:
    """Canonical error codes defined in SDD V1.2 §10.5 & Phase 1 auth contracts."""

    DATASET_NOT_FOUND = "DATASET_NOT_FOUND"
    SEMANTIC_CLARIFICATION_REQUIRED = "SEMANTIC_CLARIFICATION_REQUIRED"
    SCHEMA_CHANGED = "SCHEMA_CHANGED"
    SQL_NOT_ALLOWED = "SQL_NOT_ALLOWED"
    SQL_GENERATION_FAILED = "SQL_GENERATION_FAILED"
    QUERY_TIMEOUT = "QUERY_TIMEOUT"
    MODEL_UNAVAILABLE = "MODEL_UNAVAILABLE"
    TASK_FAILED = "TASK_FAILED"
    RESOURCE_LIMIT_EXCEEDED = "RESOURCE_LIMIT_EXCEEDED"
    ACCOUNT_EMAIL_UNVERIFIED = "ACCOUNT_EMAIL_UNVERIFIED"
    INVALID_VERIFICATION_TOKEN = "INVALID_VERIFICATION_TOKEN"
    SESSION_QUERY_IN_PROGRESS = "SESSION_QUERY_IN_PROGRESS"
    DATASOURCE_IN_USE = "DATASOURCE_IN_USE"
    DATASET_VERSION_UNAVAILABLE = "DATASET_VERSION_UNAVAILABLE"
    IMPORT_VALIDATION_FAILED = "IMPORT_VALIDATION_FAILED"
    SSRF_BLOCKED = "SSRF_BLOCKED"
    DATASOURCE_CONNECTION_FAILED = "DATASOURCE_CONNECTION_FAILED"
    EXPORT_SOURCE_CHANGED = "EXPORT_SOURCE_CHANGED"
    INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
    ACCOUNT_DISABLED = "ACCOUNT_DISABLED"
    EMAIL_ALREADY_EXISTS = "EMAIL_ALREADY_EXISTS"
    AUTHENTICATION_REQUIRED = "AUTHENTICATION_REQUIRED"
    INVALID_TOKEN = "INVALID_TOKEN"
    TOKEN_EXPIRED = "TOKEN_EXPIRED"
    REFRESH_TOKEN_INVALID = "REFRESH_TOKEN_INVALID"
    RATE_LIMITED = "RATE_LIMITED"
    EMAIL_DELIVERY_FAILED = "EMAIL_DELIVERY_FAILED"
    CSRF_ORIGIN_MISMATCH = "CSRF_ORIGIN_MISMATCH"
    FORBIDDEN = "FORBIDDEN"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    NOT_FOUND = "NOT_FOUND"
    NOT_IMPLEMENTED_YET = "NOT_IMPLEMENTED_YET"
    INTERNAL_SERVER_ERROR = "INTERNAL_SERVER_ERROR"


class ErrorBody(BaseModel):
    code: str
    message: str
    details: Optional[Dict[str, Any]] = None
    request_id: Optional[str] = None


class ErrorEnvelope(BaseModel):
    error: ErrorBody


class AppError(Exception):
    """Domain error serialized to the SDD §10.1 error envelope."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = status.HTTP_400_BAD_REQUEST,
        details: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details
        self.headers = headers


def build_error_payload(
    request: Request,
    code: str,
    message: str,
    details: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build SDD §10.1 standard error payload with request_id."""
    request_id = getattr(request.state, "request_id", None)
    return ErrorEnvelope(
        error=ErrorBody(
            code=code,
            message=message,
            details=details,
            request_id=request_id,
        )
    ).model_dump()


async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content=build_error_payload(request, exc.code, exc.message, exc.details),
        headers=exc.headers,
    )


async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content=build_error_payload(request, "HTTP_ERROR", str(exc.detail), None),
        headers=exc.headers,
    )


async def validation_exception_handler(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    sanitized_errors = [
        {
            "loc": [str(part) for part in err.get("loc", ())],
            "msg": str(err.get("msg", "Invalid input")),
            "type": str(err.get("type", "value_error")),
        }
        for err in exc.errors()
    ]
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content=build_error_payload(
            request,
            ErrorCode.VALIDATION_ERROR,
            "请求参数校验失败，请检查输入格式。",
            {"fields": sanitized_errors},
        ),
    )


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Log sanitized unexpected errors and return SDD §10.1 envelope without leaking secrets."""
    request_id = getattr(request.state, "request_id", None)
    safe_detail = sanitize_text(str(exc))
    logger.error(
        "Unhandled %s on %s %s (request_id=%s): %s",
        type(exc).__name__,
        request.method,
        request.url.path,
        request_id,
        safe_detail,
    )
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content=build_error_payload(
            request,
            ErrorCode.INTERNAL_SERVER_ERROR,
            "服务内部异常，请稍后重试。",
            None,
        ),
    )
