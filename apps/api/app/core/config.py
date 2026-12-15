from __future__ import annotations

from functools import lru_cache
from typing import Any, List, Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings aligned with SDD V1.2 §13.2 & D-06 / P-10."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "development"
    app_name: str = "DataPilot"
    api_prefix: str = "/api/v1"
    cors_origins_raw: str = Field(
        default="http://localhost:5173,http://127.0.0.1:5173",
        alias="CORS_ORIGINS",
    )

    # PostgreSQL / Redis / MinIO
    database_url: str = "postgresql+psycopg://datapilot:datapilot_dev_password@localhost:5432/datapilot"
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str = "redis://localhost:6379/1"
    celery_result_backend: str = "redis://localhost:6379/2"

    minio_endpoint: str = "localhost:9000"
    minio_access_key: str = "minioadmin"
    minio_secret_key: str = "minioadmin_dev_only"
    minio_bucket: str = "datapilot-private"
    minio_secure: bool = False
    export_url_ttl_seconds: int = 900

    # JWT / Cookie / Email (D-11 / P-01)
    jwt_secret_key: str = "dev-only-secret-change-me"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 14
    refresh_cookie_name: str = "dp_refresh_token"
    refresh_cookie_secure: bool = False
    refresh_cookie_samesite: str = "lax"
    refresh_cookie_path: str = "/api/v1/auth"
    refresh_cookie_domain: Optional[str] = None
    email_verify_token_expire_minutes: int = 10
    password_reset_token_expire_minutes: int = 10

    # Mail delivery (P-01 / P1-04A)
    mail_provider: str = "console"
    smtp_host: str = "localhost"
    smtp_port: int = 1025
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_use_tls: bool = False
    mail_from: str = "no-reply@datapilot.local"
    frontend_base_url: str = "http://localhost:5173"

    # Rate limiting (P-01 / P1-04A)
    rate_limit_backend: str = "auto"

    # Datasource encryption & MySQL SSRF / timeouts (P2-03)
    datasource_encryption_key: str = "replace-with-fernet-base64-key"
    mysql_connect_timeout_seconds: int = 5
    mysql_read_timeout_seconds: int = 15
    mysql_allowed_ports_raw: str = Field(default="3306,3307,13306", alias="MYSQL_ALLOWED_PORTS")
    mysql_allow_private_networks: bool = False
    # Enabled only by the development Compose stack. Zero disables the host alias.
    mysql_docker_host_port: int = Field(default=0, ge=0, le=65535)

    # Dataset CoW version leases & cleanup (P-08 / P2-06)
    dataset_version_lease_ttl_seconds: int = 300
    dataset_version_grace_seconds: int = 0

    # Background task event bus & SSE (D-05 / P1-07)
    task_event_bus_backend: str = "auto"
    task_stream_ttl_seconds: int = 86400
    task_sse_poll_ms: int = 500
    auth_rate_limit_window_seconds: int = 60
    auth_register_rate_limit: int = 5
    auth_login_rate_limit: int = 10
    auth_resend_rate_limit: int = 3
    auth_forgot_password_rate_limit: int = 3
    auth_reset_password_rate_limit: int = 5
    auth_verify_email_rate_limit: int = 10

    # Configurable resource budgets (D-06 / P-10)
    max_active_query_per_user: int = 2
    sql_timeout_seconds: int = 60
    query_timeout_seconds: int = 180
    upload_max_mb: int = 100
    import_max_sheets: int = 20
    import_max_rows_per_table: int = 500_000
    import_max_total_rows: int = 1_000_000
    import_timeout_seconds: int = 300
    result_initial_rows: int = 200
    export_max_rows: int = 200_000
    max_sql_repairs: int = 2
    max_react_tool_batches: int = 2
    few_shot_top_k: int = 3
    few_shot_max_k: int = 5
    result_cache_max_rows: int = 2000

    # OpenAI-compatible LLM & Embedding gateway (D-04 / D-10 / D-14 Alibaba Cloud Bailian defaults)
    llm_api_base: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_fast_model: str = ""
    llm_strong_model: str = ""
    llm_enable_thinking: Optional[bool] = None
    llm_timeout_seconds: int = 45
    embedding_api_base: str = ""
    embedding_api_key: str = ""
    embedding_model: str = "text-embedding-v3"
    embedding_dimensions: int = 1024
    embedding_batch_size: int = 10
    embedding_timeout_seconds: int = 30

    @field_validator("llm_enable_thinking", mode="before")
    @classmethod
    def _empty_str_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    # V1.5 Attribution & Sandbox Guardrails (D-16)
    attribution_max_depth: int = 3
    attribution_max_sqls: int = 12
    sandbox_max_rows: int = 5000
    sandbox_timeout_seconds: int = 5
    sandbox_memory_mb: int = 256

    @property
    def resolved_fast_model(self) -> str:
        return (self.llm_fast_model or self.llm_model).strip()

    @property
    def resolved_strong_model(self) -> str:
        return (self.llm_strong_model or self.llm_model).strip()

    @property
    def resolved_embedding_api_base(self) -> str:
        return (self.embedding_api_base or self.llm_api_base).strip()

    @property
    def resolved_embedding_api_key(self) -> str:
        return (self.embedding_api_key or self.llm_api_key).strip()

    @property
    def cors_origins(self) -> List[str]:
        return [item.strip() for item in self.cors_origins_raw.split(",") if item.strip()]

    @property
    def mysql_allowed_ports(self) -> set[int]:
        ports: set[int] = set()
        for item in self.mysql_allowed_ports_raw.split(","):
            part = item.strip()
            if part.isdigit():
                ports.add(int(part))
        return ports or {3306}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def validate_runtime_security(settings: Settings) -> None:
    """Fail fast on insecure secrets or cookie configuration in production/staging."""
    if settings.app_env.lower() not in {"production", "staging"}:
        return

    insecure_prefixes = ("dev-only-", "replace-with-")
    secret = settings.jwt_secret_key.strip()
    if len(secret) < 32 or secret.startswith(insecure_prefixes):
        raise ValueError("Production/staging requires a strong JWT_SECRET_KEY (>= 32 chars).")
    if not settings.refresh_cookie_secure:
        raise ValueError("Production/staging requires REFRESH_COOKIE_SECURE=true.")
    enc_key = settings.datasource_encryption_key.strip()
    if len(enc_key) < 32 or enc_key.startswith(insecure_prefixes):
        raise ValueError(
            "Production/staging requires a strong DATASOURCE_ENCRYPTION_KEY (Fernet key)."
        )
