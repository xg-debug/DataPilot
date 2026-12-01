from __future__ import annotations

import contextlib
import re
import time
import uuid
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Protocol

import pymysql
from fastapi import status
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.crypto import decrypt_secret
from app.core.errors import AppError, ErrorCode
from app.modules.datasets.models import Datasource
from app.modules.datasets.mysql_inspector import validate_mysql_target
from app.modules.datasets.versioning import acquire_version_lease, release_version_lease

if TYPE_CHECKING:
    from app.modules.query.planner.service import PlannerContext


@dataclass
class ExecutionOutput:
    columns: List[str]
    rows: List[Dict[str, Any]]
    duration_ms: int
    version_id: Optional[uuid.UUID] = None


class MySQLQueryRunner(Protocol):
    """Read-only MySQL query executor interface (mockable in unit tests)."""

    def execute_query(
        self,
        *,
        host: str,
        port: int,
        database: str,
        username: str,
        password: str,
        sql_text: str,
        params: Dict[str, Any],
        timeout_seconds: int,
    ) -> ExecutionOutput: ...


_NAMED_PARAM_RE = re.compile(r":([a-zA-Z_][a-zA-Z0-9_]*)")


def _convert_named_params_for_pymysql(sql_text: str) -> str:
    """Replace :param outside single-quoted string literals with %(param)s for PyMySQL."""
    parts = re.split(r"('(?:''|[^'])*')", sql_text)
    converted: List[str] = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            converted.append(part)
        else:
            converted.append(_NAMED_PARAM_RE.sub(r"%(\1)s", part))
    return "".join(converted)


class PyMySQLQueryRunner:
    """Direct read-only MySQL query executor with SSRF guard and bounded read timeout."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self._settings = settings or get_settings()

    def execute_query(
        self,
        *,
        host: str,
        port: int,
        database: str,
        username: str,
        password: str,
        sql_text: str,
        params: Dict[str, Any],
        timeout_seconds: int,
    ) -> ExecutionOutput:
        validate_mysql_target(host, port, self._settings)
        started = time.monotonic()
        conn = None
        try:
            conn = pymysql.connect(
                host=host,
                port=port,
                user=username,
                password=password,
                database=database,
                connect_timeout=self._settings.mysql_connect_timeout_seconds,
                read_timeout=timeout_seconds,
                write_timeout=timeout_seconds,
                charset="utf8mb4",
                cursorclass=pymysql.cursors.DictCursor,
            )
            with conn.cursor() as cur:
                with contextlib.suppress(pymysql.MySQLError):
                    cur.execute("SET SESSION TRANSACTION READ ONLY")
                cur.execute(_convert_named_params_for_pymysql(sql_text), params)
                cols = [desc[0] for desc in (cur.description or [])]
                fetched = cur.fetchall()
            rows = [dict(r) for r in fetched]
            return ExecutionOutput(
                columns=cols,
                rows=rows,
                duration_ms=int((time.monotonic() - started) * 1000),
            )
        except pymysql.err.OperationalError as exc:
            err_str = str(exc).lower()
            if "timeout" in err_str or "max_execution_time" in err_str or exc.args[0] in {2013, 3024}:
                raise AppError(
                    code=ErrorCode.QUERY_TIMEOUT,
                    message="MySQL 查询执行超时，请缩小查询范围或增加筛选条件后重试。",
                    status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                ) from exc
            raise AppError(
                code=ErrorCode.SQL_GENERATION_FAILED,
                message=f"MySQL 查询执行失败: {exc}",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            ) from exc
        finally:
            if conn is not None:
                with contextlib.suppress(pymysql.MySQLError):
                    conn.close()


@lru_cache(maxsize=1)
def get_mysql_query_runner() -> MySQLQueryRunner:
    return PyMySQLQueryRunner(get_settings())


def execute_readonly_sql(
    db: Session,
    *,
    context: PlannerContext,
    attempt_id: uuid.UUID,
    safe_sql: str,
    params: Dict[str, Any],
    mysql_runner: MySQLQueryRunner,
) -> ExecutionOutput:
    """Execute validated read-only SQL against local CoW physical tables or MySQL datasource."""
    settings = get_settings()
    dataset = context.dataset

    if dataset.source_type == "MYSQL":
        ds = db.scalar(select(Datasource).where(Datasource.id == dataset.datasource_id))
        if ds is None:
            raise AppError(
                code=ErrorCode.DATASET_NOT_FOUND,
                message="关联的 MySQL 数据源不存在。",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        password = decrypt_secret(ds.config_ciphertext)
        return mysql_runner.execute_query(
            host=ds.host,
            port=ds.port,
            database=ds.database_name,
            username=ds.username,
            password=password,
            sql_text=safe_sql,
            params=params,
            timeout_seconds=settings.sql_timeout_seconds,
        )

    # Excel / CSV physical query: acquire P-08 DatasetVersionRef lease and release in finally
    version, lease = acquire_version_lease(
        db,
        dataset_id=dataset.id,
        query_attempt_id=attempt_id,
        ttl_seconds=settings.dataset_version_lease_ttl_seconds,
    )
    started = time.monotonic()
    try:
        bind = db.get_bind()
        with bind.connect() as conn:
            trans = conn.begin()
            try:
                if bind.dialect.name == "postgresql":
                    timeout_ms = int(settings.sql_timeout_seconds * 1000)
                    conn.execute(text(f"SET LOCAL statement_timeout = {timeout_ms}"))
                    conn.execute(text("SET TRANSACTION READ ONLY"))
                res = conn.execute(text(safe_sql), params)
                columns = list(res.keys())
                rows = [dict(zip(columns, row)) for row in res.fetchall()]
                return ExecutionOutput(
                    columns=columns,
                    rows=rows,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    version_id=version.id,
                )
            except OperationalError as exc:
                msg = str(exc).lower()
                if "statement timeout" in msg or "timeout" in msg or "canceling statement" in msg:
                    raise AppError(
                        code=ErrorCode.QUERY_TIMEOUT,
                        message="查询执行超时，已安全终止。",
                        status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                    ) from exc
                raise AppError(
                    code=ErrorCode.SQL_GENERATION_FAILED,
                    message=f"SQL 执行错误: {exc.orig if hasattr(exc, 'orig') else exc}",
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                ) from exc
            except SQLAlchemyError as exc:
                raise AppError(
                    code=ErrorCode.SQL_GENERATION_FAILED,
                    message=f"SQL 执行错误: {exc}",
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                ) from exc
            finally:
                trans.rollback()
    finally:
        release_version_lease(db, lease.id)
