from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import sqlglot
from fastapi import status
from pydantic import ValidationError
from sqlglot import exp

from app.core.errors import AppError, ErrorCode
from app.modules.query.generators.s1_direct import LLMClient
from app.modules.query.planner.service import PlannerContext
from app.modules.query.schemas import (
    ResolvedQueryPlan,
    SQLCandidate,
    SQLConstructionPlan,
    SQLConstructionStep,
)


def _derive_construction_plan_from_sql(sql_text: str, dialect: str) -> SQLConstructionPlan:
    sqlglot_dialect = "postgres" if dialect == "postgresql" else dialect
    steps: List[SQLConstructionStep] = []
    join_path: List[str] = []
    uses_cte = False
    uses_window = False

    try:
        root = sqlglot.parse_one(sql_text.strip().rstrip(";"), read=sqlglot_dialect)
        cte_names = [c.alias_or_name for c in root.find_all(exp.CTE) if c.alias_or_name]
        if cte_names:
            uses_cte = True
            steps.append(
                SQLConstructionStep(
                    step_id="step_cte",
                    kind="cte",
                    description=f"构造 CTE 中间表: {', '.join(cte_names)}",
                    target_tables=cte_names,
                )
            )
        tables = [t.name for t in root.find_all(exp.Table) if t.name and t.name not in cte_names]
        steps.append(
            SQLConstructionStep(
                step_id="step_read",
                kind="read",
                description="读取已授权物理数据表",
                target_tables=list(dict.fromkeys(tables)),
            )
        )
        joins = list(root.find_all(exp.Join))
        if joins:
            join_path = [j.this.name for j in joins if isinstance(j.this, exp.Table) and j.this.name]
            steps.append(
                SQLConstructionStep(
                    step_id="step_join",
                    kind="join",
                    description="按已审核表关系执行关联",
                    target_tables=join_path,
                )
            )
        if root.find(exp.Where) is not None:
            steps.append(
                SQLConstructionStep(
                    step_id="step_filter",
                    kind="filter",
                    description="应用业务筛选与时间区间条件",
                )
            )
        if root.find(exp.Group) is not None or root.find(exp.AggFunc) is not None:
            steps.append(
                SQLConstructionStep(
                    step_id="step_agg",
                    kind="aggregate",
                    description="按请求维度执行聚合统计",
                )
            )
        if root.find(exp.Window) is not None:
            uses_window = True
            steps.append(
                SQLConstructionStep(
                    step_id="step_window",
                    kind="window",
                    description="执行窗口函数计算与组内排序",
                )
            )
        if root.find(exp.Order) is not None:
            steps.append(
                SQLConstructionStep(
                    step_id="step_sort",
                    kind="sort",
                    description="按目标指标排序",
                )
            )
    except sqlglot.errors.ParseError:
        steps.append(
            SQLConstructionStep(
                step_id="step_read",
                kind="read",
                description="生成只读结构化 SQL 查询",
            )
        )

    return SQLConstructionPlan(
        summary="Plan-First 结构化 SQL 执行计划",
        join_path=join_path,
        uses_cte=uses_cte,
        uses_window=uses_window,
        steps=steps,
    )


class S2PlanFirstGenerator:
    """Plan-First generator for multi-table JOIN, CTE, and window queries (P4-01 / SDD §6.1)."""

    def __init__(self, llm_client: LLMClient) -> None:
        self._llm = llm_client

    def generate(
        self,
        *,
        question: str,
        plan: ResolvedQueryPlan,
        context: PlannerContext,
        previous_error: Optional[str] = None,
        previous_sql: Optional[str] = None,
        few_shot_examples: Optional[List[Dict[str, Any]]] = None,
        evidence_notes: Optional[List[Dict[str, Any]]] = None,
    ) -> SQLCandidate:
        system_prompt = (
            f"You are DataPilot's Plan-First {context.dialect} SQL compiler for JOIN, CTE, subquery, and window queries.\n"
            "Output ONLY valid JSON: "
            '{"construction_plan": {"summary": "...", "join_path": [], "uses_cte": false, '
            '"uses_window": false, "output_grain": "...", "steps": '
            '[{"step_id": "s1", "kind": "read|filter|join|aggregate|window|cte|sort|limit", '
            '"description": "...", "target_tables": []}]}, "sql": "SELECT ...", "params": {}}.\n'
            "Rules:\n"
            "1. Use ONLY exact physical table names (tables[].physical_name), allowed columns (columns[].physical_name), and approved join_keys in trusted_schema.relations.\n"
            "2. Always apply every active filter rule in trusted_schema.table_rules for any referenced table (e.g. order_status = 'COMPLETED').\n"
            "3. Preserve join grain (pre-aggregate child tables in CTEs before joining 1:N to avoid fanout).\n"
            "4. When filtering a specific entity/group alongside window functions (RANK, ROW_NUMBER, SUM() OVER), compute aggregates and window functions inside a CTE first and filter in the outer SELECT (never filter inside HAVING before OVER()).\n"
            f"5. Emit a single valid {context.dialect} read-only SELECT or WITH CTE statement only."
        )
        user_payload: Dict[str, Any] = {
            "question": question,
            "sql_dialect": context.dialect,
            "resolved_plan": plan.model_dump(mode="json"),
            "trusted_schema": context.llm_context_payload,
        }
        if few_shot_examples:
            user_payload["few_shot_examples"] = few_shot_examples
        if evidence_notes:
            user_payload["evidence_notes"] = evidence_notes
        if previous_error and previous_sql:
            user_payload["repair_instruction"] = {
                "previous_sql": previous_sql,
                "error_feedback": previous_error,
            }

        raw = self._llm.generate_sql_candidate(
            system_prompt=system_prompt,
            user_prompt=json.dumps(user_payload, ensure_ascii=False),
        )
        sql_text = str(raw.get("sql") or "").strip()
        params = raw.get("params") if isinstance(raw.get("params"), dict) else {}
        if not sql_text:
            raise AppError(
                code=ErrorCode.SQL_GENERATION_FAILED,
                message="Plan-First 生成器未能产出有效的只读 SQL。",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )

        raw_cp = raw.get("construction_plan")
        if isinstance(raw_cp, dict):
            try:
                cp = SQLConstructionPlan.model_validate(raw_cp)
            except ValidationError:
                cp = _derive_construction_plan_from_sql(sql_text, context.dialect)
        else:
            cp = _derive_construction_plan_from_sql(sql_text, context.dialect)

        return SQLCandidate(
            sql=sql_text,
            params=params,
            strategy="S2",
            dialect=context.dialect,  # type: ignore[arg-type]
            plan_version=plan.plan_version,
            referenced_metric_ids=[mr.metric_id for mr in plan.metric_refs],
            referenced_tables=[tbl.physical_name for tbl in context.tables_by_id.values()],
            referenced_fields=[],
            confidence=0.85,
            construction_plan=cp.model_dump(mode="json"),
        )
