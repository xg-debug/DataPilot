from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, Set

import sqlglot
from fastapi import status
from sqlglot import exp

from app.core.config import get_settings
from app.core.errors import AppError, ErrorCode
from app.modules.query.execution.join_checks import validate_joins
from app.modules.query.execution.query_checks import check_model_query
from app.modules.query.planner.service import PlannerContext

_FORBIDDEN_AST_NODES = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Alter,
    exp.Create,
    exp.Command,
    exp.Merge,
    exp.Grant,
    exp.TruncateTable,
    exp.Into,
    exp.Copy,
    exp.LoadData,
)

_DANGEROUS_FUNCTIONS: Set[str] = {
    "pg_sleep",
    "sleep",
    "benchmark",
    "load_file",
    "into_outfile",
    "pg_read_file",
    "pg_read_binary_file",
    "pg_ls_dir",
    "pg_terminate_backend",
    "pg_cancel_backend",
    "query_to_xml",
    "dblink",
    "dblink_exec",
    "lo_import",
    "lo_export",
    "sys_exec",
    "sys_eval",
    "xp_cmdshell",
}

_FORBIDDEN_SYSTEM_SCHEMAS: Set[str] = {
    "information_schema",
    "pg_catalog",
    "pg_toast",
    "mysql",
    "performance_schema",
    "sys",
}


@dataclass(frozen=True)
class SqlGuardResult:
    safe_sql: str
    params: Dict[str, Any]
    applied_limit: int
    source_table_ids: tuple[str, ...] = ()
    relation_ids: tuple[str, ...] = ()


def _is_inside_count(node: exp.Expression) -> bool:
    parent = node.parent
    while parent is not None:
        if isinstance(parent, exp.Count):
            return True
        parent = parent.parent
    return False


def validate_sql_candidate(
    sql_text: str,
    params: Dict[str, Any],
    context: PlannerContext,
    *,
    max_rows_limit: int | None = None,
    model_query: bool = False,
    expected_shape: str | None = None,
) -> SqlGuardResult:
    """Parse SQL via SQLGlot AST and enforce read-only, dataset scope, forbidden columns, and LIMIT."""
    settings = get_settings()
    limit_cap = max_rows_limit or settings.result_cache_max_rows
    sqlglot_dialect = "postgres" if context.dialect == "postgresql" else context.dialect

    raw = (sql_text or "").strip().rstrip(";").strip()
    if not raw:
        raise AppError(
            code=ErrorCode.SQL_NOT_ALLOWED,
            message="SQL 为空，已被安全网关拦截。",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    try:
        parsed = sqlglot.parse(raw, read=sqlglot_dialect)
    except sqlglot.errors.ParseError as exc:
        raise AppError(
            code=ErrorCode.SQL_NOT_ALLOWED,
            message=f"SQL 语法解析失败，已被安全网关拦截: {exc}",
            status_code=status.HTTP_400_BAD_REQUEST,
        ) from exc

    statements = [stmt for stmt in parsed if stmt is not None]
    if len(statements) != 1:
        raise AppError(
            code=ErrorCode.SQL_NOT_ALLOWED,
            message="禁止执行多语句 SQL，仅允许单条只读 SELECT/CTE 查询。",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    root = statements[0]
    if not isinstance(root, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        raise AppError(
            code=ErrorCode.SQL_NOT_ALLOWED,
            message="仅允许只读 SELECT 查询（禁止 DML/DDL 操作）。",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    cte_names: Set[str] = {
        cte.alias_or_name.lower() for cte in root.find_all(exp.CTE) if cte.alias_or_name
    }

    # Build authorized physical table lookup
    allowed_table_names: Set[str] = set()
    allowed_qualified: Set[tuple[str, str]] = set()
    table_id_by_ref: Dict[str, str] = {}
    for tbl in context.tables_by_id.values():
        tid = str(tbl.id)
        tname = tbl.physical_name.lower()
        allowed_table_names.add(tname)
        table_id_by_ref[tname] = tid
        schema_name = (tbl.physical_schema or "").lower()
        if schema_name:
            allowed_qualified.add((schema_name, tname))
            table_id_by_ref[f"{schema_name}.{tname}"] = tid

    forbidden_col_names = {
        str(ff["physical_name"]).lower() for ff in context.forbidden_fields if ff.get("physical_name")
    }
    referenced_physical_table_ids: Set[str] = set()

    for node in root.walk():
        if isinstance(node, _FORBIDDEN_AST_NODES):
            raise AppError(
                code=ErrorCode.SQL_NOT_ALLOWED,
                message="检测到非只读 SQL 语句节点，已被安全网关拦截。",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        if isinstance(node, (exp.Anonymous, exp.Func)):
            func_name = (
                node.name.lower() if hasattr(node, "name") and node.name else type(node).__name__.lower()
            )
            if func_name in _DANGEROUS_FUNCTIONS:
                raise AppError(
                    code=ErrorCode.SQL_NOT_ALLOWED,
                    message=f"禁止调用危险函数「{func_name}」，已被安全网关拦截。",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )

        if isinstance(node, exp.Table):
            t_name = (node.name or "").strip("`\"").lower()
            s_name = (node.db or "").strip("`\"").lower()
            if s_name in _FORBIDDEN_SYSTEM_SCHEMAS:
                raise AppError(
                    code=ErrorCode.SQL_NOT_ALLOWED,
                    message=f"禁止访问系统元数据表「{s_name}.{t_name}」。",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            if t_name in cte_names and not s_name:
                continue
            if s_name:
                if node.catalog or (s_name, t_name) not in allowed_qualified:
                    raise AppError(
                        code=ErrorCode.SQL_NOT_ALLOWED,
                        message=f"数据表「{s_name}.{t_name}」未获当前数据集授权，已被拦截。",
                        status_code=status.HTTP_403_FORBIDDEN,
                    )
                tid = table_id_by_ref.get(f"{s_name}.{t_name}") or table_id_by_ref.get(t_name)
                if tid:
                    referenced_physical_table_ids.add(tid)
            elif t_name not in allowed_table_names:
                raise AppError(
                    code=ErrorCode.SQL_NOT_ALLOWED,
                    message=f"数据表「{t_name}」未获当前数据集授权，已被拦截。",
                    status_code=status.HTTP_403_FORBIDDEN,
                )
            else:
                tid = table_id_by_ref.get(t_name)
                if tid:
                    referenced_physical_table_ids.add(tid)

        if isinstance(node, exp.Column):
            col_name = (node.name or "").strip("`\"").lower()
            if col_name and col_name in forbidden_col_names:
                raise AppError(
                    code=ErrorCode.SQL_NOT_ALLOWED,
                    message=f"禁止查询受限字段「{node.name}」，已被数据治理策略拦截。",
                    status_code=status.HTTP_403_FORBIDDEN,
                )

        if isinstance(node, exp.Star) and forbidden_col_names and not _is_inside_count(node):
            raise AppError(
                code=ErrorCode.SQL_NOT_ALLOWED,
                message="当前表包含受限字段，禁止使用 SELECT *，请显式指定允许的字段。",
                status_code=status.HTTP_403_FORBIDDEN,
            )

    # Approved-join governance gate (SDD §5.3 / §6.8): multi-table JOIN requires ACTIVE TableRelation
    if len(referenced_physical_table_ids) > 1 and root.find(exp.Join) is not None:
        adjacency: Dict[str, Set[str]] = {tid: set() for tid in referenced_physical_table_ids}
        for rel in context.relations_by_id.values():
            lt = str(rel.get("left_table_id") or "")
            rt = str(rel.get("right_table_id") or "")
            if lt in adjacency and rt in adjacency:
                adjacency[lt].add(rt)
                adjacency[rt].add(lt)

        start = next(iter(referenced_physical_table_ids))
        visited: Set[str] = set()
        stack = [start]
        while stack:
            cur = stack.pop()
            if cur in visited:
                continue
            visited.add(cur)
            stack.extend(adjacency[cur] - visited)

        if visited != referenced_physical_table_ids:
            raise AppError(
                code=ErrorCode.SQL_NOT_ALLOWED,
                message="两张数据表之间未配置已审核的关联关系，禁止自动 JOIN。",
                status_code=status.HTTP_403_FORBIDDEN,
            )

    relation_ids = validate_joins(root, context) if root.find(exp.Join) is not None else ()

    if model_query:
        check_model_query(root, context, params, expected_shape)

    # Enforce bounded LIMIT on the root SELECT / SetOperation
    applied_limit = limit_cap
    limit_expr = root.args.get("limit")
    if isinstance(limit_expr, exp.Limit) and isinstance(limit_expr.expression, exp.Literal):
        try:
            requested = int(limit_expr.expression.this)
            if 0 < requested <= limit_cap:
                applied_limit = requested
            else:
                root.set("limit", exp.Limit(expression=exp.Literal.number(limit_cap)))
        except ValueError:
            root.set("limit", exp.Limit(expression=exp.Literal.number(limit_cap)))
    else:
        root.set("limit", exp.Limit(expression=exp.Literal.number(limit_cap)))

    # Preserve clean bind param values (primitive scalars/lists only)
    safe_params: Dict[str, Any] = {}
    for k, v in (params or {}).items():
        if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", str(k)):
            raise AppError(
                code=ErrorCode.SQL_NOT_ALLOWED,
                message="SQL 参数名称不合法。",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        safe_params[str(k)] = v

    safe_sql = root.sql(dialect=sqlglot_dialect)
    return SqlGuardResult(
        safe_sql=safe_sql, params=safe_params, applied_limit=applied_limit,
        source_table_ids=tuple(sorted(referenced_physical_table_ids)), relation_ids=relation_ids,
    )
