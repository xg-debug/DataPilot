from __future__ import annotations

import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import Settings, validate_runtime_security
from app.core.errors import unhandled_exception_handler
from app.core.logging import SensitiveDataFilter, sanitize_text
from app.main import app


def test_sanitize_text_and_logging_filter_mask_secrets(caplog: pytest.LogCaptureFixture) -> None:
    raw = (
        "Authorization: Bearer abcdef1234567890.sig "
        "Cookie: dp_refresh_token=super-secret-cookie; Path=/ "
        "postgres://datapilot:my_super_secret_pw@postgres:5432/datapilot "
        "token=my-one-time-token api_key=sk-1234567890abcdef12345 "
        "jwt=eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
        "eyJzdWIiOiIxMjMiLCJ0eXBlIjoiYWNjZXNzIn0."
        "dGVzdHNpZ25hdHVyZTEyMzQ1"
    )
    cleaned = sanitize_text(raw)
    assert "abcdef1234567890" not in cleaned
    assert "super-secret-cookie" not in cleaned
    assert "my_super_secret_pw" not in cleaned
    assert "my-one-time-token" not in cleaned
    assert "sk-1234567890abcdef12345" not in cleaned
    assert "eyJhbGciOiJIUzI1NiI" not in cleaned
    assert "[REDACTED]" in cleaned

    logger = logging.getLogger("datapilot.test.redaction")
    logger.addFilter(SensitiveDataFilter())
    with caplog.at_level(logging.ERROR, logger="datapilot.test.redaction"):
        logger.error("Auth failed with password=%s and Bearer %s", "TopSecret999", "TokenValue123456")

    assert "TopSecret999" not in caplog.text
    assert "TokenValue123456" not in caplog.text
    assert "[REDACTED]" in caplog.text


def test_security_headers_and_request_id_on_responses(client: TestClient) -> None:
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.headers.get("X-Request-Id")
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("X-Frame-Options") == "DENY"
    assert resp.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"


def test_unhandled_exception_returns_sanitized_sdd_envelope(
    caplog: pytest.LogCaptureFixture,
) -> None:
    isolated = FastAPI()
    isolated.add_exception_handler(Exception, unhandled_exception_handler)

    @isolated.get("/boom")
    def _boom() -> dict:
        raise RuntimeError("DB failed at postgresql+psycopg://datapilot:LeakedPass123@db:5432/app")

    with (
        caplog.at_level(logging.ERROR),
        TestClient(isolated, raise_server_exceptions=False) as test_client,
    ):
        resp = test_client.get("/boom")

    assert resp.status_code == 500
    body = resp.json()
    assert body["error"]["code"] == "INTERNAL_SERVER_ERROR"
    assert "LeakedPass123" not in resp.text
    assert "LeakedPass123" not in caplog.text


def test_protected_business_routes_require_authentication(client: TestClient) -> None:
    protected_gets = (
        "/api/v1/workspace/summary",
        "/api/v1/datasets",
        "/api/v1/analyses",
        "/api/v1/sessions",
        "/api/v1/datasets/00000000-0000-0000-0000-000000000001/terms",
        "/api/v1/datasets/00000000-0000-0000-0000-000000000001/feedback",
        "/api/v1/tasks",
    )
    for path in protected_gets:
        resp = client.get(path)
        assert resp.status_code == 401, f"Expected 401 for unauthenticated GET {path}, got {resp.status_code}"


def test_no_arbitrary_sql_execution_endpoint_redline_p04() -> None:
    paths = app.openapi()["paths"]
    sql_path = "/api/v1/results/{result_id}/sql"
    assert sql_path in paths
    assert set(paths[sql_path].keys()) == {"get"}

    for path in paths:
        assert "execute" not in path.lower()
        assert "sql/run" not in path.lower()


def test_production_runtime_security_rejects_weak_defaults() -> None:
    weak_secret = Settings(
        app_env="production",
        jwt_secret_key="replace-with-strong-random-secret-at-least-32-chars",
        refresh_cookie_secure=True,
    )
    with pytest.raises(ValueError, match="JWT_SECRET_KEY"):
        validate_runtime_security(weak_secret)

    insecure_cookie = Settings(
        app_env="production",
        jwt_secret_key="a" * 48,
        refresh_cookie_secure=False,
    )
    with pytest.raises(ValueError, match="REFRESH_COOKIE_SECURE"):
        validate_runtime_security(insecure_cookie)

    weak_enc = Settings(
        app_env="production",
        jwt_secret_key="a" * 48,
        refresh_cookie_secure=True,
        datasource_encryption_key="replace-with-fernet-base64-key",
    )
    with pytest.raises(ValueError, match="DATASOURCE_ENCRYPTION_KEY"):
        validate_runtime_security(weak_enc)

    valid_prod = Settings(
        app_env="production",
        jwt_secret_key="x" * 48,
        refresh_cookie_secure=True,
        datasource_encryption_key="y" * 44,
    )
    validate_runtime_security(valid_prod)
