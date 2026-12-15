from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Dict, List, Literal, Optional, Protocol, Sequence

import pymysql
from fastapi import status

from app.core.config import Settings, get_settings
from app.core.errors import AppError, ErrorCode

_HOST_RE = re.compile(r"^[A-Za-z0-9.\-:\[\]]+$")
_DOCKER_HOST = "host.docker.internal"
_LOCAL_ALIASES = {"localhost", "127.0.0.1", "::1", "[::1]", _DOCKER_HOST}
_PRIVATE_V4 = tuple(ipaddress.ip_network(cidr) for cidr in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
))


@dataclass(frozen=True)
class IntrospectedColumn:
    physical_name: str
    data_type: str
    nullable: bool
    comment: str = ""
    is_primary_key: bool = False


@dataclass(frozen=True)
class IntrospectedForeignKey:
    left_column: str
    right_table: str
    right_column: str
    constraint_name: str = ""


@dataclass(frozen=True)
class IntrospectedTable:
    schema_name: str
    physical_name: str
    object_type: Literal["TABLE", "VIEW"]
    row_estimate: int
    comment: str = ""
    columns: Sequence[IntrospectedColumn] = field(default_factory=list)
    foreign_keys: Sequence[IntrospectedForeignKey] = field(default_factory=list)


class MySQLInspector(Protocol):
    """Read-only MySQL connectivity and schema introspection interface (P2-03)."""

    def test_connection(
        self,
        *,
        host: str,
        port: int,
        database: str,
        username: str,
        password: str,
    ) -> Dict[str, Any]: ...

    def introspect_schema(
        self,
        *,
        host: str,
        port: int,
        database: str,
        username: str,
        password: str,
        selected_tables: Optional[Sequence[str]] = None,
    ) -> List[IntrospectedTable]: ...


def _is_blocked_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address, allow_private: bool) -> bool:
    if ip_obj.is_link_local or ip_obj.is_unspecified or ip_obj.is_multicast or ip_obj.is_reserved:
        return True
    return not ip_obj.is_global and not (allow_private and ip_obj.is_private)


def validate_mysql_target(host: str, port: int, settings: Optional[Settings] = None) -> str:
    """Return the validated IP to connect to, without a second DNS lookup."""
    cfg = settings or get_settings()
    clean_host = host.strip()
    if not clean_host or len(clean_host) > 255 or not _HOST_RE.match(clean_host):
        raise AppError(
            code=ErrorCode.SSRF_BLOCKED,
            message="MySQL 主机地址格式不合法。",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    if port not in cfg.mysql_allowed_ports:
        raise AppError(
            code=ErrorCode.SSRF_BLOCKED,
            message=f"端口 {port} 不在允许连接的 MySQL 端口白名单内。",
            status_code=status.HTTP_400_BAD_REQUEST,
            details={"allowed_ports": sorted(cfg.mysql_allowed_ports)},
        )

    docker_host = (
        cfg.app_env.lower() == "development"
        and cfg.mysql_docker_host_port > 0
        and port == cfg.mysql_docker_host_port
        and clean_host.lower() in _LOCAL_ALIASES
    )
    unbracketed = _DOCKER_HOST if docker_host else clean_host.strip("[]")
    if unbracketed.lower() in {"localhost", "localhost.localdomain"} and not cfg.mysql_allow_private_networks:
        raise AppError(
            code=ErrorCode.SSRF_BLOCKED,
            message="安全策略禁止连接本机回环地址。",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    resolved_ips: List[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    try:
        resolved_ips.append(ipaddress.ip_address(unbracketed))
    except ValueError:
        try:
            infos = socket.getaddrinfo(
                unbracketed, port, family=socket.AF_INET if docker_host else socket.AF_UNSPEC,
                type=socket.SOCK_STREAM,
            )
        except OSError as exc:
            raise AppError(
                code=ErrorCode.DATASOURCE_CONNECTION_FAILED,
                message="无法解析目标 MySQL 主机地址。",
                status_code=status.HTTP_400_BAD_REQUEST,
            ) from exc
        for info in infos:
            ip_str = info[4][0].split("%", 1)[0]
            resolved_ips.append(ipaddress.ip_address(ip_str))

    if not resolved_ips:
        raise AppError(
            code=ErrorCode.DATASOURCE_CONNECTION_FAILED,
            message="无法解析目标 MySQL 主机地址。",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    for ip_obj in resolved_ips:
        if docker_host:
            blocked = not any(ip_obj in network for network in _PRIVATE_V4)
        else:
            blocked = _is_blocked_ip(ip_obj, allow_private=cfg.mysql_allow_private_networks)
        if blocked:
            hint = ""
            if cfg.app_env.lower() == "development" and cfg.mysql_docker_host_port:
                hint = f"如需连接本机数据库，请填写 localhost，端口 {cfg.mysql_docker_host_port}。"
            raise AppError(
                code=ErrorCode.SSRF_BLOCKED,
                message=f"安全策略禁止连接该地址。{hint}",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
    return str(resolved_ips[0])


def foreign_key_groups(table: IntrospectedTable) -> list[list[IntrospectedForeignKey]]:
    """Preserve complete composite constraints and parallel paths between two tables."""
    grouped: dict[tuple[str, str, int], list[IntrospectedForeignKey]] = {}
    for index, key in enumerate(table.foreign_keys):
        if table.physical_name == key.right_table:
            continue
        group = (key.right_table, key.constraint_name, -1 if key.constraint_name else index)
        grouped.setdefault(group, []).append(key)
    return list(grouped.values())


def serialize_introspected_table(table: IntrospectedTable) -> Dict[str, Any]:
    """Serialize introspected table metadata and column definitions for API responses."""
    return {
        "name": table.physical_name,
        "object_type": table.object_type,
        "row_estimate": table.row_estimate,
        "comment": table.comment,
        "column_count": len(table.columns),
        "foreign_keys": [
            {
                "target_table": keys[0].right_table,
                "columns": [key.left_column for key in keys],
                "target_columns": [key.right_column for key in keys],
            }
            for keys in foreign_key_groups(table)
        ],
        "columns": [
            {
                "name": col.physical_name,
                "data_type": col.data_type,
                "nullable": col.nullable,
                "comment": col.comment,
                "is_primary_key": col.is_primary_key,
            }
            for col in table.columns
        ],
    }


class PyMySQLInspector:
    """Real read-only PyMySQL inspector with strict timeouts and zero writes."""

    def _connect(
        self,
        *,
        host: str,
        port: int,
        database: str,
        username: str,
        password: str,
    ) -> pymysql.Connection:
        cfg = get_settings()
        target_ip = validate_mysql_target(host, port, cfg)
        try:
            return pymysql.connect(
                host=target_ip,
                port=port,
                user=username,
                password=password,
                database=database,
                charset="utf8mb4",
                connect_timeout=cfg.mysql_connect_timeout_seconds,
                read_timeout=cfg.mysql_read_timeout_seconds,
                write_timeout=cfg.mysql_read_timeout_seconds,
                cursorclass=pymysql.cursors.DictCursor,
                autocommit=True,
            )
        except pymysql.MySQLError as exc:
            raise AppError(
                code=ErrorCode.DATASOURCE_CONNECTION_FAILED,
                message="MySQL 只读连接失败，请检查网络、账号与数据库名称。",
                status_code=status.HTTP_400_BAD_REQUEST,
                details={"error": type(exc).__name__},
            ) from exc

    def test_connection(
        self,
        *,
        host: str,
        port: int,
        database: str,
        username: str,
        password: str,
    ) -> Dict[str, Any]:
        conn = self._connect(
            host=host,
            port=port,
            database=database,
            username=username,
            password=password,
        )
        try:
            with conn.cursor() as cur:
                cur.execute("SET SESSION TRANSACTION READ ONLY")
                cur.execute("SELECT 1 AS ok, VERSION() AS version")
                row = cur.fetchone() or {}
            tables = self.introspect_schema(
                host=host,
                port=port,
                database=database,
                username=username,
                password=password,
            )
            return {
                "connected": True,
                "server_version": str(row.get("version", "")),
                "available_tables": [serialize_introspected_table(t) for t in tables],
            }
        finally:
            conn.close()

    def introspect_schema(
        self,
        *,
        host: str,
        port: int,
        database: str,
        username: str,
        password: str,
        selected_tables: Optional[Sequence[str]] = None,
    ) -> List[IntrospectedTable]:
        conn = self._connect(
            host=host,
            port=port,
            database=database,
            username=username,
            password=password,
        )
        try:
            selected_set = set(selected_tables) if selected_tables is not None else None
            with conn.cursor() as cur:
                cur.execute("SET SESSION TRANSACTION READ ONLY")
                cur.execute(
                    """
                    SELECT TABLE_NAME, TABLE_TYPE, TABLE_ROWS, TABLE_COMMENT
                    FROM information_schema.TABLES
                    WHERE TABLE_SCHEMA = %s
                    ORDER BY TABLE_NAME
                    """,
                    (database,),
                )
                table_rows = cur.fetchall()

                cur.execute(
                    """
                    SELECT TABLE_NAME, COLUMN_NAME, DATA_TYPE, COLUMN_TYPE, IS_NULLABLE,
                           COLUMN_KEY, COLUMN_COMMENT
                    FROM information_schema.COLUMNS
                    WHERE TABLE_SCHEMA = %s
                    ORDER BY TABLE_NAME, ORDINAL_POSITION
                    """,
                    (database,),
                )
                col_rows = cur.fetchall()

                cur.execute(
                    """
                    SELECT TABLE_NAME, CONSTRAINT_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME
                    FROM information_schema.KEY_COLUMN_USAGE
                    WHERE TABLE_SCHEMA = %s AND REFERENCED_TABLE_SCHEMA = TABLE_SCHEMA
                      AND REFERENCED_TABLE_NAME IS NOT NULL
                    ORDER BY TABLE_NAME, CONSTRAINT_NAME, ORDINAL_POSITION
                    """,
                    (database,),
                )
                fk_rows = cur.fetchall()

            cols_by_table: Dict[str, List[IntrospectedColumn]] = {}
            for r in col_rows:
                tname = str(r["TABLE_NAME"])
                cols_by_table.setdefault(tname, []).append(
                    IntrospectedColumn(
                        physical_name=str(r["COLUMN_NAME"]),
                        data_type=str(r["COLUMN_TYPE"] or r["DATA_TYPE"]).upper(),
                        nullable=(str(r["IS_NULLABLE"]).upper() == "YES"),
                        comment=str(r["COLUMN_COMMENT"] or ""),
                        is_primary_key=(str(r["COLUMN_KEY"]).upper() == "PRI"),
                    )
                )

            fks_by_table: Dict[str, List[IntrospectedForeignKey]] = {}
            visible = {str(row["TABLE_NAME"]) for row in table_rows}
            for r in fk_rows:
                if str(r["REFERENCED_TABLE_NAME"]) not in visible:
                    continue
                tname = str(r["TABLE_NAME"])
                fks_by_table.setdefault(tname, []).append(
                    IntrospectedForeignKey(
                        constraint_name=str(r["CONSTRAINT_NAME"]),
                        left_column=str(r["COLUMN_NAME"]),
                        right_table=str(r["REFERENCED_TABLE_NAME"]),
                        right_column=str(r["REFERENCED_COLUMN_NAME"]),
                    )
                )

            result: List[IntrospectedTable] = []
            for r in table_rows:
                tname = str(r["TABLE_NAME"])
                if selected_set is not None and tname not in selected_set:
                    continue
                obj_type: Literal["TABLE", "VIEW"] = (
                    "VIEW" if str(r["TABLE_TYPE"]).upper() == "VIEW" else "TABLE"
                )
                result.append(
                    IntrospectedTable(
                        schema_name=database,
                        physical_name=tname,
                        object_type=obj_type,
                        row_estimate=int(r["TABLE_ROWS"] or 0),
                        comment=str(r["TABLE_COMMENT"] or ""),
                        columns=cols_by_table.get(tname, []),
                        foreign_keys=fks_by_table.get(tname, []),
                    )
                )
            return result
        finally:
            conn.close()


class InMemoryMySQLInspector:
    """Test double that still enforces SSRF validation while serving deterministic schemas."""

    def __init__(self) -> None:
        self.schemas: Dict[str, List[IntrospectedTable]] = {}
        self.calls: List[str] = []

    def register_database(self, database: str, tables: Sequence[IntrospectedTable]) -> None:
        self.schemas[database] = list(tables)

    def test_connection(
        self,
        *,
        host: str,
        port: int,
        database: str,
        username: str,
        password: str,
    ) -> Dict[str, Any]:
        validate_mysql_target(host, port, get_settings())
        self.calls.append(f"test:{host}:{port}/{database}")
        if database not in self.schemas:
            raise AppError(
                code=ErrorCode.DATASOURCE_CONNECTION_FAILED,
                message="目标数据库不存在或无权访问。",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        tables = self.schemas[database]
        return {
            "connected": True,
            "server_version": "8.0.36-readonly-mock",
            "available_tables": [serialize_introspected_table(t) for t in tables],
        }

    def introspect_schema(
        self,
        *,
        host: str,
        port: int,
        database: str,
        username: str,
        password: str,
        selected_tables: Optional[Sequence[str]] = None,
    ) -> List[IntrospectedTable]:
        validate_mysql_target(host, port, get_settings())
        self.calls.append(f"introspect:{host}:{port}/{database}")
        if database not in self.schemas:
            raise AppError(
                code=ErrorCode.DATASOURCE_CONNECTION_FAILED,
                message="目标数据库不存在或无权访问。",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        tables = self.schemas[database]
        if selected_tables is None:
            return list(tables)
        selected_set = set(selected_tables)
        return [t for t in tables if t.physical_name in selected_set]


def detect_sensitive_field_reason(column_name: str) -> Optional[str]:
    from app.modules.datasets.file_parser import detect_sensitive_reason

    return detect_sensitive_reason(column_name)


@lru_cache(maxsize=1)
def _default_mysql_inspector() -> MySQLInspector:
    return PyMySQLInspector()


def get_mysql_inspector() -> MySQLInspector:
    return _default_mysql_inspector()
