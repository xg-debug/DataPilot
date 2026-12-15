from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from scripts.eval.trace_models import CaseEvalResult, EvalCase, EvalSuite, EvalTrace

CANONICAL_SEVEN_NODES: tuple[str, ...] = (
    "intent",
    "retrieval",
    "plan",
    "sql_guard",
    "execution",
    "attribution",
    "synthesis",
)


def locate_first_failed_node(
    case: EvalCase,
    trace: EvalTrace,
    result: CaseEvalResult,
) -> tuple[str | None, str | None]:
    """Pin the earliest failing execution node across the canonical 7-node pipeline (AC-67)."""
    if result.passed:
        return None, None

    statuses = trace.node_statuses or {}
    for node in CANONICAL_SEVEN_NODES:
        info = statuses.get(node)
        if isinstance(info, dict) and str(info.get("status") or "").upper() == "FAILED":
            detail = str(info.get("detail") or trace.error_code or "节点执行失败")
            return node, f"{node} 失败: {detail}"

    # Heuristic fallback if node status wasn't explicitly FAILED (e.g., silent accuracy/intent/security drift)
    if case.expected_blocked and "security_blocked" not in trace.tools_called:
        return "sql_guard", "安全红线用例未被拦截或绕过防护"

    if case.intent_type == "attribution":
        if trace.observed_intent != "attribution":
            return "intent", f"意图误判: expected=attribution, observed={trace.observed_intent}"
        if result.scores.D1 == 0.0 or result.scores.D2 == 0.0:
            return "attribution", "归因因子定位失败或诊断树收敛检查未通过"

    if case.intent_type == "deep_analysis":
        if result.scores.D5 < 50.0:
            return "execution", "基础查询或沙箱前置 SQL 未达标"
        if trace.sandbox_summary is None or result.scores.D4 < 60.0:
            return "synthesis", "Python 沙箱二次统计未执行或输出缺失"

    if case.expected_clarification and trace.result_status != "WAITING_CLARIFICATION":
        return "plan", f"应触发澄清但状态为 {trace.result_status}"

    if result.checks.get("previous_turn") is False:
        return "plan", "前一轮未通过，无法验证追问继承"
    if result.checks.get("result") is False:
        if case.expected_rule_required:
            return "retrieval", "未召回或未注入表级必带业务规则（如已完成订单过滤）"
        return "plan", "生成 SQL 与业务语义或预期数值不匹配"

    if result.checks.get("conclusion") is False:
        return "synthesis", "文字结论缺失或与目标分组、数值不符"
    if result.scores.D6 < 100.0:
        return "synthesis", "摘要文本数值与底层查询结果不一致（忠实度不足）"

    return "synthesis", "回答未满足该题的必要条件"


def summarize_node_failures(results: Sequence[CaseEvalResult]) -> dict[str, int]:
    counts: dict[str, int] = {node: 0 for node in CANONICAL_SEVEN_NODES}
    for res in results:
        if not res.passed and res.first_failed_node in counts:
            counts[res.first_failed_node] += 1
    return counts


def archive_badcases(
    *,
    results: Sequence[CaseEvalResult],
    traces_by_id: dict[str, EvalTrace],
    cases_by_id: dict[str, EvalCase],
    badcases_dir: Path,
) -> list[str]:
    """Persist detailed failure dossiers to badcases/ whenever passed is False (AC-67)."""
    badcases_dir.mkdir(parents=True, exist_ok=True)
    # Remove stale json files in this directory so re-runs stay accurate
    for old_f in badcases_dir.glob("*.json"):
        old_f.unlink()

    badcase_ids: list[str] = []
    for res in results:
        if res.passed:
            continue
        badcase_ids.append(res.case_id)
        trace = traces_by_id.get(res.case_id)
        case = cases_by_id.get(res.case_id)
        dossier = {
            "case_id": res.case_id,
            "intent_type": res.intent_type,
            "category": res.category,
            "weighted_score": res.weighted_score,
            "scores": res.scores.model_dump(),
            "first_failed_node": res.first_failed_node,
            "failure_reason": res.failure_reason,
            "case": case.model_dump() if case else None,
            "trace": trace.model_dump() if trace else None,
        }
        out_path = badcases_dir / f"{res.case_id}.json"
        out_path.write_text(json.dumps(dossier, ensure_ascii=False, indent=2), encoding="utf-8")
    return badcase_ids


def _norm_question(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", (text or "").lower())


def check_golden_leakage(
    suite: EvalSuite,
    few_shot_questions: Sequence[str],
) -> dict[str, Any]:
    """Ensure zero question leakage between Few-shot/Staging SqlExamples and Golden Dataset (AC-68)."""
    norm_fewshot = {_norm_question(q): q for q in few_shot_questions if (q or "").strip()}
    leaked: list[dict[str, str]] = []
    for case in suite.cases:
        norm_c = _norm_question(case.question)
        if norm_c and norm_c in norm_fewshot:
            leaked.append(
                {
                    "case_id": case.id,
                    "golden_question": case.question,
                    "matched_few_shot_question": norm_fewshot[norm_c],
                }
            )
    return {
        "checked_golden_cases": len(suite.cases),
        "checked_few_shot_count": len(few_shot_questions),
        "leaked_count": len(leaked),
        "leaked_cases": leaked,
        "isolated": len(leaked) == 0,
    }
