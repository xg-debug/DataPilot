from __future__ import annotations

import base64
import hashlib
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import Settings, get_settings


def _resolve_fernet(settings: Optional[Settings] = None) -> Fernet:
    cfg = settings or get_settings()
    raw = cfg.datasource_encryption_key.strip()
    try:
        key_bytes = raw.encode("utf-8")
        return Fernet(key_bytes)
    except (ValueError, TypeError):
        if cfg.app_env.lower() in {"production", "staging"}:
            raise ValueError("Invalid Fernet key configured for DATASOURCE_ENCRYPTION_KEY.")
        # Deterministic dev/test fallback derived from configured key string
        digest = hashlib.sha256(raw.encode("utf-8")).digest()
        derived_key = base64.urlsafe_b64encode(digest)
        return Fernet(derived_key)


def encrypt_secret(plaintext: str, settings: Optional[Settings] = None) -> str:
    """Encrypt datasource credentials with Fernet symmetric encryption."""
    fernet = _resolve_fernet(settings)
    return fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_secret(ciphertext: str, settings: Optional[Settings] = None) -> str:
    """Decrypt datasource credentials stored in PostgreSQL."""
    fernet = _resolve_fernet(settings)
    try:
        return fernet.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Failed to decrypt datasource secret.") from exc
