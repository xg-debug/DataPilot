from __future__ import annotations

import logging
import re
from typing import Tuple

_REDACTED = "[REDACTED]"

_PATTERNS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    # Authorization headers / Bearer tokens
    (
        re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[A-Za-z0-9._\-~+/]+=*"),
        rf"\1{_REDACTED}",
    ),
    (
        re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._\-~+/]{12,}=*"),
        rf"\1{_REDACTED}",
    ),
    # Cookie / Set-Cookie headers
    (
        re.compile(r"(?i)((?:set-)?cookie\s*[:=]\s*)[^\r\n;]+(?:;[^\r\n]*)*"),
        rf"\1{_REDACTED}",
    ),
    # Database or URL basic-auth credentials: scheme://user:pass@host
    (
        re.compile(r"([a-zA-Z][a-zA-Z0-9+.\-]*://[^:/\s@]+:)([^@\s/]+)(@)"),
        rf"\1{_REDACTED}\3",
    ),
    # Raw JWT tokens (header.payload.signature)
    (
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
        _REDACTED,
    ),
    # OpenAI / LLM style API keys
    (
        re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"),
        _REDACTED,
    ),
    # Query / JSON / key-value secret fields
    (
        re.compile(
            r"(?i)(\b(?:access_token|refresh_token|reset_token|verification_token|"
            r"download_token|token|password|passwd|secret|jwt_secret_key|api_key|"
            r"encryption_key|secret_key)\b\s*[:=]\s*[\"']?)([^\"'\s&,\}\]]+)"
        ),
        rf"\1{_REDACTED}",
    ),
)


def sanitize_text(text: str) -> str:
    """Mask tokens, passwords, cookies, DB credentials, and API keys in logs."""
    result = text
    for pattern, replacement in _PATTERNS:
        result = pattern.sub(replacement, result)
    return result


class SensitiveDataFilter(logging.Filter):
    """Logging filter that scrubs sensitive credentials from log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except (TypeError, ValueError, KeyError):
            rendered = str(record.msg)
        sanitized = sanitize_text(rendered)
        if sanitized != rendered:
            record.msg = sanitized
            record.args = ()
        if record.exc_text:
            record.exc_text = sanitize_text(record.exc_text)
        return True


def configure_logging() -> None:
    """Attach SensitiveDataFilter to root and ASGI server loggers."""
    filt = SensitiveDataFilter()
    target_names = ("", "uvicorn", "uvicorn.error", "uvicorn.access", "fastapi", "celery")
    for name in target_names:
        target_logger = logging.getLogger(name)
        if not any(isinstance(existing, SensitiveDataFilter) for existing in target_logger.filters):
            target_logger.addFilter(filt)
        for handler in target_logger.handlers:
            if not any(isinstance(existing, SensitiveDataFilter) for existing in handler.filters):
                handler.addFilter(filt)
