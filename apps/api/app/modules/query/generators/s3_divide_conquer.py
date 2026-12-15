from __future__ import annotations

import json
from collections import deque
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
    SubtaskDAG,
    SubtaskNode,
)


def validate_subtask_dag(dag: SubtaskDAG) -> List[str]:
    """Verify SubtaskDAG is non-empty, references valid dependencies, and is acyclic (Kahn's)."""
    if not dag.nodes:
        raise AppError(
            code=ErrorCode.SQL_GENERATION_FAILED,
            message="S3 子任务 DAG 不能为空。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    node_ids = [n.subtask_id for n in dag.nodes]
    if len(set(node_ids)) != len(node_ids):
        raise AppError(
            code=ErrorCode.SQL_GENERATION_FAILED,
            message="S3 子任务 DAG 存在重复节点 ID。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    node_set = set(node_ids)
    in_degree: Dict[str, int] = {nid: 0 for nid in node_ids}
    children: Dict[str, List[str]] = {nid: [] for nid in node_ids}

    for node in dag.nodes:
        for dep in node.depends_on:
            if dep not in node_set or dep == node.subtask_id:
                raise AppError(
                    code=ErrorCode.SQL_GENERATION_FAILED,
                    message=f"S3 子任务依赖无效或自引用: {node.subtask_id} -> {dep}",
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                )
            children[dep].append(node.subtask_id)
            in_degree[node.subtask_id] += 1

    queue: deque[str] = deque(nid for nid, deg in in_degree.items() if deg == 0)
    topo_order: List[str] = []
    while queue:
        cur = queue.popleft()
        topo_order.append(cur)
        for nxt in children[cur]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)

    if len(topo_order) != len(node_ids):
        raise AppError(
            code=ErrorCode.SQL_GENERATION_FAILED,
            message="S3 子任务 DAG 存在循环依赖，已拒绝生成。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    return topo_order


def _derive_subtask_dag_from_sql(sql_text: str, dialect: str) -> SubtaskDAG:
    sqlglot_dialect = "postgres" if dialect == "postgresql" else dialect
    nodes: List[SubtaskNode] = []
    try:
        root = sqlglot.parse_one(sql_text.strip().rstrip(";"), read=sqlglot_dialect)
        ctes = list(root.find_all(exp.CTE))
        prev_ids: List[str] = []
        for idx, cte in enumerate(ctes, start=1):
            sid = f"t{idx}"
            cte_name = cte.alias_or_name or sid
            referenced = [t.name for t in cte.find_all(exp.Table) if t.name]
            deps = [
                n.subtask_id for n in nodes if n.cte_name and n.cte_name in referenced
            ]
            nodes.append(
                SubtaskNode(
                    subtask_id=sid,
                    description=f"计算阶段中间表 {cte_name}",
                    depends_on=deps,
                    cte_name=cte_name,
                )
            )
            prev_ids.append(sid)

        final_deps = prev_ids[-1:] if prev_ids else []
        nodes.append(
            SubtaskNode(
                subtask_id=f"t{len(nodes) + 1}",
                description="组合各阶段中间表并输出最终粒度结果",
                depends_on=final_deps,
            )
        )
    except sqlglot.errors.ParseError:
        nodes = [
            SubtaskNode(
                subtask_id="t1",
                description="多阶段子查询组合输出",
                depends_on=[],
            )
        ]

    return SubtaskDAG(
        summary="Divide-and-Conquer 多阶段子任务 DAG",
        combination_strategy="cte_pipeline",
        nodes=nodes,
    )


class S3DivideConquerGenerator:
    """Divide-and-Conquer Subtask DAG -> synthesized CTE/subquery generator (P4-02 / SDD §6.1)."""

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
            f"You are DataPilot's Divide-and-Conquer {context.dialect} SQL synthesizer for multi-stage, cohort, and period-comparison queries.\n"
            "Output ONLY valid JSON: "
            '{"subtask_dag": {"summary": "...", "final_grain": "...", "combination_strategy": "cte_pipeline", '
            '"nodes": [{"subtask_id": "t1", "description": "...", "depends_on": [], "output_grain": "...", "cte_name": "cte_1"}]}, '
            '"sql": "WITH ... SELECT ...", "params": {}}.\n'
            "Rules:\n"
            f"1. Synthesize all subtasks into ONE valid {context.dialect} read-only CTE/subquery SQL preserving final_grain.\n"
            "2. Use ONLY exact physical table names (tables[].physical_name), allowed columns (columns[].physical_name), and approved relations in trusted_schema.\n"
            "3. Always apply every active filter rule in trusted_schema.table_rules for any referenced table (e.g. order_status = 'COMPLETED').\n"
            "4. Ensure subtask_dag is acyclic."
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
                message="Divide-and-Conquer 生成器未能产出有效的只读 SQL。",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )

        raw_dag = raw.get("subtask_dag")
        if isinstance(raw_dag, dict):
            try:
                dag = SubtaskDAG.model_validate(raw_dag)
            except ValidationError:
                dag = _derive_subtask_dag_from_sql(sql_text, context.dialect)
        else:
            dag = _derive_subtask_dag_from_sql(sql_text, context.dialect)

        validate_subtask_dag(dag)

        return SQLCandidate(
            sql=sql_text,
            params=params,
            strategy="S3",
            dialect=context.dialect,  # type: ignore[arg-type]
            plan_version=plan.plan_version,
            referenced_metric_ids=[mr.metric_id for mr in plan.metric_refs],
            referenced_tables=[tbl.physical_name for tbl in context.tables_by_id.values()],
            referenced_fields=[],
            confidence=0.82,
            subtask_dag=dag.model_dump(mode="json"),
        )
