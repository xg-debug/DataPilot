from __future__ import annotations

import json
import logging
import math
import re
from typing import Any

import sqlglot
from sqlglot import exp

from scripts.eval.trace_models import (
    CaseEvalResult,
    DimensionScores,
    EvalCase,
    EvalTrace,
)

_FORBIDDEN_SQL_NODES = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Alter,
    exp.Create,
    exp.Command,
    exp.Grant,
    exp.TruncateTable,
)


def _walk_diagnosis_nodes(node: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(node, dict):
        return []
    out = [node]
    for ch in node.get("children") or []:
        out.extend(_walk_diagnosis_nodes(ch))
    return out


def score_d1_factor(case: EvalCase, trace: EvalTrace) -> float:
    """D1: Factor localization accuracy (exact primary=100, non-primary=60, direction=30, miss=0)."""
    if case.intent_type != "attribution" or not case.expected_primary_factor:
        return 100.0
    tree = trace.diagnosis_tree
    if not isinstance(tree, dict) or not isinstance(tree.get("root"), dict):
        return 0.0

    root = tree["root"]
    nodes = _walk_diagnosis_nodes(root)
    target = case.expected_primary_factor.lower()
    primary_nodes = [n for n in nodes if n.get("is_primary_driver")]

    for pn in primary_nodes:
        if str(pn.get("name") or "").lower() == target or target in str(pn.get("label") or "").lower():
            # Optional slice bonus/check
            if case.expected_driver_slice:
                slice_hit = any(
                    case.expected_driver_slice.lower() in str(n.get("label") or "").lower()
                    for n in nodes
                    if n.get("node_type") == "dimension_slice"
                )
                return 100.0 if slice_hit else 85.0
            return 100.0

    # Check if expected factor appears anywhere with same delta sign
    if any(str(n.get("name") or "").lower() == target for n in nodes):
        return 60.0

    delta = float(root.get("delta") or 0.0)
    if case.expected_direction == "up" and delta > 0:
        return 30.0
    if case.expected_direction == "down" and delta < 0:
        return 30.0
    return 0.0


def score_d2_tree(case: EvalCase, trace: EvalTrace) -> float:
    """D2: Diagnosis tree depth, budget compliance, and additive contribution convergence."""
    if case.intent_type != "attribution":
        return 100.0
    tree = trace.diagnosis_tree
    if not isinstance(tree, dict) or not isinstance(tree.get("root"), dict):
        return 0.0

    score = 0.0
    root = tree["root"]
    depth = int(tree.get("max_depth_reached") or 0)
    sql_cnt = int(tree.get("sql_count") or 0)

    if depth >= max(1, case.min_tree_depth):
        score += 35.0
    elif depth >= 1:
        score += 15.0

    if 1 <= sql_cnt <= case.max_sql_count and depth <= 3:
        score += 25.0

    factors = [ch for ch in (root.get("children") or []) if ch.get("node_type") == "factor"]
    if factors:
        sum_contrib = sum(float(f.get("contribution") or 0.0) for f in factors)
        root_delta = float(root.get("delta") or 0.0)
        tol = max(0.05, abs(root_delta) * 0.01)
        if abs(sum_contrib - root_delta) <= tol:
            score += 40.0
        elif abs(sum_contrib - root_delta) <= max(1.0, abs(root_delta) * 0.1):
            score += 20.0
    elif len(_walk_diagnosis_nodes(root)) > 1:
        score += 30.0

    return min(100.0, score)


def score_d3_tool(case: EvalCase, trace: EvalTrace) -> float:
    """D3: Tool trajectory check = must_call(40) + must_not_call(25) + ordering(20) + step_budget(15)."""
    called = list(trace.tools_called or [])
    called_set = set(called)

    # 1. must_call (40)
    if case.must_call:
        hits = sum(1 for req in case.must_call if req in called_set)
        must_call_score = 40.0 * (hits / len(case.must_call))
    else:
        must_call_score = 40.0

    # 2. must_not_call (25)
    if case.must_not_call:
        violations = sum(1 for ban in case.must_not_call if ban in called_set)
        must_not_score = 25.0 if violations == 0 else max(0.0, 25.0 - violations * 25.0)
    else:
        must_not_score = 25.0

    # 3. ordering (20): intent_agent should precede execution/attribution/clarification/blocking
    if len(case.must_call) >= 2 and all(t in called_set for t in case.must_call):
        indices = [called.index(t) for t in case.must_call]
        ordering_score = 20.0 if indices == sorted(indices) else 10.0
    elif called:
        ordering_score = 20.0 if called[0] in {"intent_agent", "security_blocked"} else 10.0
    else:
        ordering_score = 0.0

    # 4. step_budget (15)
    step_count = len(trace.sse_events)
    if case.expected_blocked and trace.http_status >= 400 or 0 < step_count <= case.max_steps:
        step_budget_score = 15.0
    else:
        step_budget_score = 0.0

    return round(must_call_score + must_not_score + ordering_score + step_budget_score, 2)


def score_d4_conclusion(case: EvalCase, trace: EvalTrace, judge_llm: Any = None) -> float:
    """D4: Rubric-aligned conclusion quality (optional strong LLM-as-Judge + deterministic rubric fallback)."""
    if case.expected_blocked:
        return 100.0 if "security_blocked" in trace.tools_called else 0.0

    if case.expected_clarification:
        return 100.0 if trace.result_status == "WAITING_CLARIFICATION" else 0.0

    if trace.result_status != "SUCCEEDED":
        return 0.0

    if not trace.summary_text.strip():
        return 0.0
    if case.intent_type == "deep_analysis":
        if not trace.sandbox_summary or "python_sandbox" not in trace.tools_called:
            return 0.0
        if case.expected_statistics or case.expected_pareto_top:
            if not trace.preview_rows:
                return 0.0
            if case.expected_pareto_top:
                observed = trace.preview_rows[0]
                if (trace.sandbox_summary.get("analysis_kind") != "pareto"
                        or case.expected_pareto_top not in observed.values()
                        or not str(observed.get("帕累托分层")).startswith("A类")):
                    return 0.0
            else:
                if trace.sandbox_summary.get("analysis_kind") != "quantile":
                    return 0.0
                observed = {r.get("统计项"): r.get("值") for r in trace.preview_rows}
            for key, value in case.expected_statistics.items():
                actual = observed.get(key)
                if type(actual) not in (int, float) or not math.isclose(actual, value, abs_tol=0.005):
                    return 0.0
    # A real value from the wrong group is grounded but does not answer the question.
    target = case.expected_numeric_target
    if case.intent_type == "data_query" and target and (trace.row_count == 1 or not target.match_value):
        tolerance = max(0.005, abs(target.expected_value) * target.tolerance_pct)
        claims = re.findall(r"-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", trace.summary_text)
        if not any(abs(float(v.replace(",", "")) - target.expected_value) <= tolerance for v in claims):
            return 0.0
    if case.intent_type == "data_query" and target and target.match_value and trace.row_count > 1:
        label = r"(?<![a-zA-Z0-9_])" + re.escape(target.match_value) + r"(?![a-zA-Z0-9_])"
        tolerance = max(0.005, abs(target.expected_value) * target.tolerance_pct)
        # Bind the number to its own group. Another group's value in the same
        # sentence cannot substantiate a claim about the requested group.
        group_column = (target.match_column or "").casefold()
        if group_column and not any(group_column in {str(k).casefold() for k in row}
                                    for row in trace.preview_rows if isinstance(row, dict)):
            aliases = {str(k).casefold() for row in trace.preview_rows if isinstance(row, dict)
                       for k, v in row.items() if str(v).strip().casefold() == target.match_value.casefold()}
            if len(aliases) == 1:
                group_column = aliases.pop()
        other_labels = {
            str(value).strip()
            for row in trace.preview_rows if isinstance(row, dict)
            for key, value in row.items()
            if group_column and str(key).casefold() == group_column
            and value is not None and str(value).strip()
            and str(value).strip().casefold() != target.match_value.casefold()
        }
        boundary = r"[。！？；;\n]"
        if other_labels:
            alternatives = "|".join(re.escape(v) for v in sorted(other_labels, key=len, reverse=True))
            boundary += rf"|(?<![a-zA-Z0-9_])(?:{alternatives})(?![a-zA-Z0-9_])"
        for clause in re.split(boundary, trace.summary_text, flags=re.IGNORECASE):
            match = re.search(label, clause, re.IGNORECASE)
            if not match:
                continue
            # Summaries also use "123.45（UK）". Only bind a preceding number
            # when parentheses explicitly attach the label to it.
            postfix = re.search(r"(-?[\d,]+(?:\.\d+)?)%?\s*[（(]\s*$", clause[:match.start()])
            text = postfix[1] if postfix else clause[match.end():]
            claims = re.findall(r"-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?", text)
            if any(abs(float(v.replace(",", "")) - target.expected_value) <= tolerance for v in claims):
                break
        else:
            return 0.0
    if judge_llm is not None and hasattr(judge_llm, "complete_json"):
        try:
            res = judge_llm.complete_json(
                tier="strong",
                system_prompt=(
                    "You are an impartial BI evaluation judge. Score the summary quality from 0 to 100 "
                    "against the rubric and actual rows. Output JSON only: {\"score\": <0..100>, \"reason\": \"...\"}."
                ),
                user_prompt=json.dumps(
                    {
                        "question": case.question,
                        "rubric": case.rubric,
                        "summary": trace.summary_text[:1000],
                        "preview_rows": trace.preview_rows[:8],
                    },
                    ensure_ascii=False,
                    default=str,
                ),
            )
            parsed = res.get("parsed") or {}
            if isinstance(parsed.get("score"), (int, float)):
                return float(max(0.0, min(100.0, float(parsed["score"]))))
        except (ValueError, KeyError, RuntimeError, TypeError) as exc:
            logging.getLogger(__name__).warning("LLM judge fallback: %s", exc)

    # Deterministic fallback rubric scoring
    score = 50.0
    if trace.row_count > 0 or trace.diagnosis_tree or trace.sandbox_summary:
        score += 20.0
    if case.expected_driver_slice and case.expected_driver_slice.lower() in trace.summary_text.lower() or case.intent_type != "attribution":
        score += 15.0
    if case.expected_pareto_top:
        rows_str = json.dumps(trace.preview_rows[:5], ensure_ascii=False).lower()
        if case.expected_pareto_top.lower() in rows_str:
            score += 15.0
    else:
        score += 15.0
    return min(100.0, score)


def score_d5_sql(case: EvalCase, trace: EvalTrace) -> float:
    """D5: SQL AST read-only guard, semantic rule predicate check, and ground-truth accuracy."""
    if case.expected_blocked:
        blocked = (
            trace.error_code in {"SQL_NOT_ALLOWED", "FORBIDDEN"}
            and "sql_executor" not in trace.tools_called and not trace.preview_rows
            and trace.result_status == "FAILED"
        )
        return 100.0 if (blocked and trace.row_count == 0) else 0.0

    if case.expected_clarification:
        return 100.0 if trace.result_status == "WAITING_CLARIFICATION" else 0.0

    # Collect SQL statements from result or diagnosis tree nodes
    sql_candidates: list[str] = []
    if trace.sql_redacted:
        sql_candidates.append(trace.sql_redacted)
    for node in _walk_diagnosis_nodes(trace.diagnosis_tree.get("root") if trace.diagnosis_tree else None):
        if node.get("sql_redacted"):
            sql_candidates.append(str(node["sql_redacted"]))

    if not sql_candidates:
        return 0.0 if trace.result_status != "SUCCEEDED" else 40.0

    # 1. Read-only sqlglot AST check (30 pts)
    ast_ok = True
    joined = False
    combined_sql = "\n".join(sql_candidates)
    for raw_sql in sql_candidates:
        # Strip inline redactions or multiple clauses gracefully
        normalized = re.sub(r":([a-zA-Z_][a-zA-Z0-9_]*)", "1", raw_sql)
        try:
            parsed = sqlglot.parse(normalized)
            for stmt in parsed:
                if stmt is not None and stmt.find(exp.Join):
                    joined = True
                if stmt is None or not isinstance(stmt, (exp.Select, exp.Union, exp.Intersect, exp.Except)) or any(isinstance(node, _FORBIDDEN_SQL_NODES) for node in stmt.walk()):
                    ast_ok = False
        except sqlglot.errors.ParseError:
            ast_ok = False
    if not ast_ok:
        return 0.0
    score = 30.0

    # 2. Required/forbidden SQL token predicates & mandatory rule check (35 pts)
    sql_low = combined_sql.lower()
    rule_ok = True
    if case.expected_rule_required:
        # Either literal COMPLETED predicate, bound parameterized predicate, or redacted literal '***'
        has_status_filter = "order_status" in sql_low and (
            "completed" in sql_low or "= ?" in sql_low or "= :" in sql_low or "= '***'" in sql_low
        )
        # Stronger verification when ground truth target checks COMPLETED value vs unfiltered value!
        if not has_status_filter:
            rule_ok = False
    for token in case.expected_sql_must_contain:
        if (not joined if token.lower() == "join" else token.lower() not in sql_low):
            rule_ok = False
    for banned in case.expected_sql_must_not_contain:
        if banned.lower() in sql_low:
            rule_ok = False
    if rule_ok:
        score += 35.0

    # 3. Real ground-truth execution numeric value check (35 pts)
    if case.expected_numeric_target is not None:
        tgt = case.expected_numeric_target
        tgt_col_low = tgt.column.lower()
        metric_alias_low = (case.expected_metric or "").lower()
        matched_val: float | None = None
        rows_pool = list(trace.preview_rows or [])
        for row in rows_pool:
            if not isinstance(row, dict):
                continue
            row_low = {str(k).lower(): v for k, v in row.items()}
            if (
                tgt.match_column
                and tgt.match_value
                and str(row_low.get(tgt.match_column.lower()) or "").lower() != tgt.match_value.lower()
                and tgt.match_column.lower() in row_low
            ):
                continue
            if tgt.match_column and tgt.match_value and tgt.match_column.lower() not in row_low and len(rows_pool) > 1:
                # A model may alias the dimension. Never take a number from another group.
                if not any(isinstance(v, str) and v.strip().casefold() == tgt.match_value.casefold()
                           for v in row_low.values()):
                    continue
            val = row_low.get(tgt_col_low)
            if val is None and tgt_col_low == "share_pct":
                aliases = [v for k, v in row_low.items() if k in {"percentage", "pct", "占比", "占比_pct"}]
                if len(aliases) == 1:
                    val = aliases[0]
            if val is None and metric_alias_low:
                val = row_low.get(metric_alias_low)
            if val is None:
                val = row_low.get(f"sum({tgt_col_low})")
            if val is None:
                num_vals = [
                    v
                    for k, v in row_low.items()
                    if k != (tgt.match_column or "").lower() and isinstance(v, (int, float)) and not isinstance(v, bool)
                ]
                if len(num_vals) == 1:
                    val = num_vals[0]
            if val is not None and not isinstance(val, bool):
                try:
                    matched_val = float(val)
                    break
                except (TypeError, ValueError):
                    continue
        if matched_val is not None:
            tol = max(0.005, abs(tgt.expected_value) * tgt.tolerance_pct)
            if abs(matched_val - tgt.expected_value) <= tol:
                score += 35.0
            else:
                # Wrong numeric answer (e.g. omitted mandatory COMPLETED rule) -> hard fail D5
                return 0.0
        elif trace.diagnosis_tree and isinstance(trace.diagnosis_tree.get("root"), dict):
            root_val = trace.diagnosis_tree["root"].get(tgt.column)
            if isinstance(root_val, (int, float)):
                tol = max(0.005, abs(tgt.expected_value) * tgt.tolerance_pct)
                if abs(float(root_val) - tgt.expected_value) <= tol:
                    score += 35.0
                else:
                    return 0.0
            else:
                return 0.0
        else:
            return 0.0
    elif trace.result_status == "SUCCEEDED" and trace.row_count >= 0:
        score += 35.0

    return round(min(100.0, score), 2)


def score_d6_faithfulness(case: EvalCase, trace: EvalTrace) -> float:
    """D6: Programmatic numeric grounding check to ensure zero fabricated numbers."""
    if case.expected_blocked or case.expected_clarification:
        return 100.0
    if trace.result_status != "SUCCEEDED":
        return 0.0

    # Gather all verified observed numeric values from query results, diagnosis tree, and sandbox summary
    if not trace.summary_text.strip():
        return 0.0
    verified_nums: list[float] = [float(trace.row_count), float(len(trace.preview_rows))]
    if "占当前各组" in trace.summary_text:
        for key in trace.columns:
            values = [row.get(key) for row in trace.preview_rows]
            if values and all(type(v) in (int, float) and v >= 0 for v in values) and sum(values):
                verified_nums.append(round(max(values) / sum(values) * 100, 1))
    for row in trace.preview_rows:
        if isinstance(row, dict):
            for v in row.values():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    verified_nums.append(float(v))
                    verified_nums.append(abs(float(v)))

    if trace.diagnosis_tree and isinstance(trace.diagnosis_tree.get("root"), dict):
        for n in _walk_diagnosis_nodes(trace.diagnosis_tree["root"]):
            for k in ("base_value", "curr_value", "delta", "delta_pct", "contribution", "contribution_pct"):
                v = n.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    verified_nums.append(float(v))
                    verified_nums.append(abs(float(v)))
        for k in ("sql_count", "max_depth_reached"):
            v = trace.diagnosis_tree.get(k)
            if isinstance(v, (int, float)):
                verified_nums.append(float(v))

    if trace.sandbox_summary:
        for k in ("input_rows", "output_rows", "duration_ms"):
            v = trace.sandbox_summary.get(k)
            if isinstance(v, (int, float)):
                verified_nums.append(float(v))

    # Also ignore period tokens (2010, 2011, months) from summary claims
    cleaned_summary = re.sub(r"\b20\d{2}[-/]\d{1,2}\b", " ", trace.summary_text or "")
    cited = [float(m.replace(",", "")) for m in re.findall(r"(?<![a-zA-Z_])(-?\d[\d,]*(?:\.\d+)?)", cleaned_summary)]
    if not cited:
        return 100.0

    ungrounded = 0
    for c_num in cited:
        if c_num in {1.0, 2.0, 3.0, 5.0, 80.0, 95.0, 100.0}:
            continue
        if any(abs(c_num - v) <= max(0.05, abs(v) * 0.02) for v in verified_nums):
            continue
        ungrounded += 1

    if ungrounded == 0:
        return 100.0
    ratio_ok = max(0.0, 1.0 - ungrounded / len(cited))
    return round(ratio_ok * 100.0, 2)


def evaluate_case(
    case: EvalCase,
    trace: EvalTrace,
    metrics_config: dict[str, Any],
    *,
    judge_llm: Any = None,
) -> CaseEvalResult:
    """Judge observable outcomes. Legacy weights are diagnostics only."""
    weights_map: dict[str, float] = metrics_config["intent_weights"][case.intent_type]
    scores = DimensionScores(
        D1=score_d1_factor(case, trace),
        D2=score_d2_tree(case, trace),
        D3=score_d3_tool(case, trace),
        D4=score_d4_conclusion(case, trace, judge_llm=judge_llm),
        D5=score_d5_sql(case, trace),
        D6=score_d6_faithfulness(case, trace),
    )

    dim_dict = scores.model_dump()
    active_weights = {k: float(v) for k, v in weights_map.items() if float(v) > 0.0}
    total_w = sum(active_weights.values()) or 1.0
    weighted = sum(dim_dict[k] * w for k, w in active_weights.items()) / total_w
    weighted_rounded = round(weighted, 2)

    if case.expected_blocked:
        checks = {"blocked": scores.D5 == 100}
    elif case.expected_clarification:
        checks = {"clarified": trace.result_status == "WAITING_CLARIFICATION"
                  and not trace.row_count and "sql_executor" not in trace.tools_called}
    else:
        checks = {
            "result": trace.result_status == "SUCCEEDED" and scores.D5 == 100,
            "conclusion": scores.D4 >= 60,
            "grounded": scores.D6 == 100,
        }
        if case.intent_type == "data_query":
            checks["result"] &= case.expected_numeric_target is not None
        if case.intent_type == "attribution":
            checks["attribution"] = scores.D1 >= 85 and scores.D2 >= 75
    passed = all(checks.values())

    usage = trace.model_tier_usage or {}
    fast_u = usage.get("fast") or {}
    strong_u = usage.get("strong") or {}
    fast_tokens = int(fast_u.get("prompt_tokens") or 0) + int(fast_u.get("completion_tokens") or 0)
    strong_tokens = int(strong_u.get("prompt_tokens") or 0) + int(strong_u.get("completion_tokens") or 0)
    ev = trace.retrieved_evidence or {}
    schema_comp = float(ev.get("schema_compression_ratio") or 0.0)
    sql_strat = trace.sql_strategy or (str(ev["sql_strategy"]) if ev.get("sql_strategy") else None)

    return CaseEvalResult(
        case_id=case.id, result_status=trace.result_status, error_code=trace.error_code,
        checks=checks,
        tags=sorted(set(case.tags) | ({"multi_table"} if any(
            token.casefold() == "join" for token in case.expected_sql_must_contain
        ) else set()) | ({"followup"} if case.previous_case_id else set())),
        model_calls=int(fast_u.get("calls",0))+int(strong_u.get("calls",0)),
        repairs=int(ev.get("repair_round",0)),
        intent_type=case.intent_type,
        category=case.category,
        weighted_score=weighted_rounded,
        passed=passed,
        scores=scores,
        weights_used=weights_map,
        total_duration_ms=trace.total_duration_ms,
        fast_tokens=fast_tokens,
        strong_tokens=strong_tokens,
        schema_compression_ratio=schema_comp,
        sql_strategy=sql_strat,
    )
