from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Optional

from app.modules.query.planner.service import PlannerContext
from app.modules.query.schemas import ResolvedQueryPlan

_WINDOW_HINTS = (
    "窗口",
    "排名",
    "rank",
    "row_number",
    "dense_rank",
    "累计",
    "移动平均",
    "百分比",
    "占比",
    "top",
)
_CTE_OR_SUBQUERY_HINTS = (
    "子查询",
    "高于平均",
    "低于平均",
    "均值以上",
    "均值以下",
    "平均之上",
    "cte",
    "关联",
    "join",
)
_MULTI_STAGE_HINTS = (
    "同比",
    "环比",
    "留存",
    "队列",
    "cohort",
    "多阶段",
    "分步",
    "各期对比",
    "同期对比",
    "复购趋势",
)


@dataclass(frozen=True)
class ComplexityFeatures:
    """Rule-based structural complexity features for S0~S3 routing (SDD §6.2)."""

    compiler_coverage: bool
    join_count: int
    aggregation_depth: int
    needs_window: bool
    needs_cte_or_subquery: bool
    needs_multi_stage_dag: bool
    semantic_evidence_gap: bool


def extract_complexity_features(
    question: str,
    plan: ResolvedQueryPlan,
    context: Optional[PlannerContext] = None,
    *,
    s0_supported: bool = False,
) -> ComplexityFeatures:
    q_low = (question or "").lower()
    join_count = len(plan.join_relation_ids)

    # Check if 1:N / N:M fanout forces CTE pre-aggregation even with 1 join
    fanout_join = False
    if context is not None:
        all_metrics = {**context.metrics_by_id, **context.temporary_metrics}
        for rel_id in plan.join_relation_ids:
            rel = context.relations_by_id.get(rel_id)
            if not rel:
                continue
            card = str(rel.get("cardinality") or "").upper()
            lt = str(rel.get("left_table_id"))
            rt = str(rel.get("right_table_id"))
            if card == "N:M":
                fanout_join = True
            for mr in plan.metric_refs:
                m = all_metrics.get(mr.metric_id)
                if m and str(m.get("aggregation") or "").upper() in {"SUM", "AVG"}:
                    m_tid = str(m["table_id"])
                    if (card == "1:N" and m_tid == lt) or (card == "N:1" and m_tid == rt):
                        fanout_join = True

    needs_window = any(tok in q_low for tok in _WINDOW_HINTS)
    needs_cte_or_subquery = fanout_join or any(tok in q_low for tok in _CTE_OR_SUBQUERY_HINTS)
    needs_multi_stage_dag = any(tok in q_low for tok in _MULTI_STAGE_HINTS)

    aggregation_depth = 1
    if needs_multi_stage_dag:
        aggregation_depth = 3
    elif needs_window or needs_cte_or_subquery or join_count >= 1:
        aggregation_depth = 2

    return ComplexityFeatures(
        compiler_coverage=s0_supported,
        join_count=join_count,
        aggregation_depth=aggregation_depth,
        needs_window=needs_window,
        needs_cte_or_subquery=needs_cte_or_subquery,
        needs_multi_stage_dag=needs_multi_stage_dag,
        semantic_evidence_gap=bool(plan.is_temporary_metric),
    )


def choose_strategy(
    plan: ResolvedQueryPlan,
    *,
    s0_supported: bool,
    question: str = "",
    context: Optional[PlannerContext] = None,
) -> Literal["S0", "S1", "S2", "S3"]:
    """Deterministic rule-based strategy router (S0 priority -> S3/S2/S1, SDD §6.2)."""
    if s0_supported:
        return "S0"

    features = extract_complexity_features(
        question, plan, context, s0_supported=s0_supported
    )
    if features.needs_multi_stage_dag or features.aggregation_depth >= 3:
        return "S3"
    if (
        features.join_count >= 1
        or features.needs_window
        or features.needs_cte_or_subquery
        or features.aggregation_depth == 2
    ):
        return "S2"
    return "S1"
