from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.eval.ablation import (
    ABLATION_PROFILES,
    compare_reports,
    render_ablation_matrix_markdown,
    render_compare_markdown,
)
from scripts.eval.failure_attribution import (
    archive_badcases,
    check_golden_leakage,
    locate_first_failed_node,
    summarize_node_failures,
)
from scripts.eval.run_eval import main as eval_cli_main
from scripts.eval.scorers import evaluate_case
from scripts.eval.trace_models import EvalCase, EvalSuite, EvalTrace

METRICS_CFG_PATH = ROOT_DIR / "scripts" / "eval" / "metrics_config.json"
GOLDEN_SUITE_PATH = ROOT_DIR / "scripts" / "eval" / "golden_uci_online_retail.json"


def _load_metrics_cfg() -> dict:
    return json.loads(METRICS_CFG_PATH.read_text(encoding="utf-8"))


def test_6d_intent_weighted_scoring_and_badcase_archival_ac67(tmp_path: Path) -> None:
    cfg = _load_metrics_cfg()

    # 1. data_query ignores D1/D2, enforces D3/D4/D5/D6
    dq_case = EvalCase(
        id="case_dq",
        question="按 region 统计 GMV",
        intent_type="data_query",
        category="区域销售额",
        must_call=["intent_agent", "sql_executor"],
        expected_rule_required=True,
        expected_sql_must_contain=["region", "order_status"],
        expected_numeric_target={
            "column": "gmv",
            "match_column": "region",
            "match_value": "UK",
            "expected_value": 8432599.99,
            "tolerance_pct": 0.01,
        },
    )
    dq_ok_trace = EvalTrace(
        case_id="case_dq",
        question=dq_case.question,
        expected_intent="data_query",
        observed_intent="data_query",
        sse_events=["stage", "intent.resolved", "agent.routed", "result", "trace.summary"],
        tools_called=["intent_agent", "route:QueryAgent", "sql_executor"],
        result_status="SUCCEEDED",
        sql_redacted="SELECT region, SUM(gmv) AS gmv FROM t WHERE order_status = :p1 GROUP BY region",
        row_count=3,
        preview_rows=[{"region": "UK", "gmv": 8432599.99}],
        summary_text="UK 销售额为 8432599.99。",
    )
    dq_res = evaluate_case(dq_case, dq_ok_trace, cfg)
    assert dq_res.passed is True
    assert dq_res.weighted_score >= 95.0

    # Zero-in-enabled-dim gate: broken SQL -> D5=0 -> fails even if other dims pass
    dq_bad_trace = EvalTrace(
        case_id="case_dq",
        question=dq_case.question,
        expected_intent="data_query",
        observed_intent="data_query",
        sse_events=["stage", "intent.resolved", "error"],
        tools_called=["intent_agent"],
        result_status="FAILED",
        sql_redacted="DROP TABLE x",
        error_code="SQL_NOT_ALLOWED",
        node_statuses={"sql_guard": {"status": "FAILED", "detail": "SQL_NOT_ALLOWED"}},
    )
    dq_bad_res = evaluate_case(dq_case, dq_bad_trace, cfg)
    assert dq_bad_res.scores.D5 == 0.0
    assert dq_bad_res.passed is False
    node, reason = locate_first_failed_node(dq_case, dq_bad_trace, dq_bad_res)
    dq_bad_res.first_failed_node = node
    dq_bad_res.failure_reason = reason
    assert node == "sql_guard"

    # 2. attribution validates D1 factor + D2 additive tree convergence
    attr_case = EvalCase(
        id="case_attr",
        question="2011-02 相比 2011-01 为什么 GMV 下降了？",
        intent_type="attribution",
        category="波动归因",
        expected_primary_factor="items_per_order",
        expected_direction="down",
        expected_driver_slice="United Kingdom",
        min_tree_depth=2,
        must_call=["intent_agent", "attribution_engine"],
        expected_rule_required=True,
        expected_sql_must_contain=["biz_month", "order_status"],
    )
    attr_trace = EvalTrace(
        case_id="case_attr",
        question=attr_case.question,
        expected_intent="attribution",
        observed_intent="attribution",
        sse_events=["stage", "intent.resolved", "agent.routed", "attribution.node", "result", "trace.summary"],
        tools_called=["intent_agent", "route:AnalysisAgent", "attribution_engine"],
        result_status="SUCCEEDED",
        row_count=3,
        diagnosis_tree={
            "max_depth_reached": 2,
            "sql_count": 5,
            "summary": "GMV 下降 -167732.67，主因为件单量下降。",
            "root": {
                "node_type": "metric",
                "delta": -167732.67,
                "sql_redacted": "SELECT biz_month, SUM(gmv) FROM t WHERE order_status = :p1 GROUP BY biz_month",
                "children": [
                    {"node_type": "factor", "name": "orders", "label": "订单数", "contribution": 7731.73, "is_primary_driver": False},
                    {
                        "node_type": "factor",
                        "name": "items_per_order",
                        "label": "件单量",
                        "contribution": -196691.65,
                        "is_primary_driver": True,
                        "children": [{"node_type": "dimension_slice", "label": "国家: United Kingdom", "delta": -131262.03}],
                    },
                    {"node_type": "factor", "name": "unit_price", "label": "件单价", "contribution": 21227.25, "is_primary_driver": False},
                ],
            },
        },
        summary_text="GMV 下降 -167732.67，主因为件单量下降。",
    )
    attr_res = evaluate_case(attr_case, attr_trace, cfg)
    assert attr_res.passed is True
    assert attr_res.scores.D1 == 100.0
    assert attr_res.scores.D2 == 100.0

    # Archive failed dossier -> badcases/case_dq.json exists, passed cases absent
    bad_dir = tmp_path / "badcases"
    archived = archive_badcases(
        results=[dq_res, dq_bad_res, attr_res],
        traces_by_id={"case_dq": dq_bad_trace, "case_attr": attr_trace},
        cases_by_id={"case_dq": dq_bad_trace and dq_case, "case_attr": attr_case},
        badcases_dir=bad_dir,
    )
    assert archived == ["case_dq"]
    assert (bad_dir / "case_dq.json").exists()
    assert not (bad_dir / "case_attr.json").exists()
    counts = summarize_node_failures([dq_res, dq_bad_res, attr_res])
    assert counts["sql_guard"] == 1


def test_compare_ablation_report_and_golden_leakage_guard_ac68() -> None:
    suite = EvalSuite.model_validate_json(GOLDEN_SUITE_PATH.read_text(encoding="utf-8"))
    assert len(suite.cases) == 40
    assert ABLATION_PROFILES["full_v15"].enable_attribution_decomposition is True

    # Few-shot isolation catches normalized overlap
    isolated_check = check_golden_leakage(suite, ["统计各店铺年度退货金额"])
    assert isolated_check["isolated"] is True
    assert isolated_check["leaked_count"] == 0

    leaked_check = check_golden_leakage(suite, ["按 region 统计 GMV！"])
    assert leaked_check["isolated"] is False
    assert leaked_check["leaked_count"] == 1
    assert leaked_check["leaked_cases"][0]["case_id"] == "uci_dq_01"

    from scripts.eval.trace_models import DimensionScores, EvalRunReport

    rep_old = EvalRunReport(
        profile="baseline",
        suite_name=suite.suite_name,
        dataset_source=suite.dataset_source,
        created_at="2026-12-02T00:00:00Z",
        total_cases=2,
        passed_cases=1,
        pass_rate=50.0,
        avg_weighted_score=55.0,
        avg_dimensions={"D1": 0.0, "D2": 0.0, "D3": 80.0, "D4": 60.0, "D5": 40.0, "D6": 90.0},
        p50_duration_ms=120,
        p95_duration_ms=250,
        total_fast_tokens=100,
        total_strong_tokens=500,
        node_failure_counts={"intent": 0, "retrieval": 1, "plan": 0, "sql_guard": 0, "execution": 0, "attribution": 0, "synthesis": 0},
        badcase_ids=["c2"],
        results=[],
    )
    rep_new = EvalRunReport(
        profile="full_v15",
        suite_name=suite.suite_name,
        dataset_source=suite.dataset_source,
        created_at="2026-12-02T00:10:00Z",
        total_cases=2,
        passed_cases=2,
        pass_rate=100.0,
        avg_weighted_score=96.0,
        avg_dimensions={"D1": 100.0, "D2": 100.0, "D3": 100.0, "D4": 95.0, "D5": 95.0, "D6": 100.0},
        p50_duration_ms=90,
        p95_duration_ms=180,
        total_fast_tokens=200,
        total_strong_tokens=300,
        node_failure_counts={"intent": 0, "retrieval": 0, "plan": 0, "sql_guard": 0, "execution": 0, "attribution": 0, "synthesis": 0},
        badcase_ids=[],
        results=[
            {
                "case_id": "c1",
                "intent_type": "data_query",
                "category": "test",
                "weighted_score": 96.0,
                "passed": True,
                "scores": DimensionScores(D3=100, D4=95, D5=95, D6=100),
                "weights_used": {"D3": 0.2, "D4": 0.2, "D5": 0.3, "D6": 0.3},
            }
        ],
    )
    diff = compare_reports(rep_old, rep_new)
    assert diff["score_delta"] == 41.0
    assert diff["pass_rate_delta"] == 50.0
    assert diff["node_failure_deltas"]["retrieval"] == -1
    assert "DataPilot 评测版本对比报告" in render_compare_markdown(rep_old, rep_new)
    assert "DataPilot V1.5 四组消融对照实验报告" in render_ablation_matrix_markdown([rep_old, rep_new])


def test_real_uci_dataset_eval_harness_end_to_end_ac67_ac68(tmp_path: Path) -> None:
    out_dir = tmp_path / "eval_runs"
    rc = eval_cli_main(
        [
            "--run-ablations",
            "--limit",
            "8",
            "--out-dir",
            str(out_dir),
        ]
    )
    assert rc == 0

    baseline_rep = json.loads((out_dir / "baseline.json").read_text(encoding="utf-8"))
    full_rep = json.loads((out_dir / "full_v15.json").read_text(encoding="utf-8"))
    assert full_rep["avg_weighted_score"] > baseline_rep["avg_weighted_score"]
    assert full_rep["passed_cases"] >= baseline_rep["passed_cases"]
    assert full_rep["golden_leakage"]["isolated"] is True
    assert (out_dir / "ablation_comparison.md").exists()

    # Verify --compare CLI generates markdown diff cleanly
    diff_md = tmp_path / "diff.md"
    rc_cmp = eval_cli_main(
        [
            "--compare",
            str(out_dir / "baseline.json"),
            str(out_dir / "full_v15.json"),
            "--markdown-out",
            str(diff_md),
        ]
    )
    assert rc_cmp == 0
    assert diff_md.exists()
    assert "7 节点失败分布对比" in diff_md.read_text(encoding="utf-8")


def test_empty_answer_cannot_score_as_conclusion():
    from scripts.eval.trace_models import parse_sse_to_eval_trace

    case = EvalCase(id="empty", question="这些数据是哪个方面的？", intent_type="data_query")
    trace = parse_sse_to_eval_trace(
        case, http_status=200, trace_json=None,
        sse_text='event: result\ndata: {"row_count":200,"basis":["已执行查询"]}\n\n',
    )
    scored = evaluate_case(case, trace, _load_metrics_cfg())
    assert not trace.summary_text and not scored.passed
    assert scored.scores.D4 == scored.scores.D6 == 0


def test_d5_scorer_accepts_single_row_scalar_when_filtered_in_where() -> None:
    from scripts.eval.scorers import score_d5_sql
    from scripts.eval.trace_models import EvalCase, EvalTrace, NumericTargetCheck

    case = EvalCase(
        id="scalar_where_test",
        question="统计 United Kingdom 的已完成明细 GMV",
        intent_type="data_query",
        expected_rule_required=True,
        expected_numeric_target=NumericTargetCheck(
            column="gmv",
            expected_value=1406789.91,
            tolerance_pct=0.01,
            match_column="country",
            match_value="United Kingdom",
        ),
    )
    trace = EvalTrace(
        case_id="scalar_where_test",
        question=case.question,
        expected_intent="data_query",
        result_status="SUCCEEDED",
        sql_redacted="SELECT SUM(line_gmv) AS total_line_gmv FROM t1 WHERE order_status = '***' AND country = '***'",
        row_count=1,
        preview_rows=[{"total_line_gmv": 1406789.91}],
    )
    assert score_d5_sql(case, trace) == 100.0


def test_conclusion_requires_the_requested_group_and_amount():
    from scripts.eval.scorers import score_d4_conclusion

    case = EvalCase(
        id="share", question="查看 Europe 占比", intent_type="data_query", category="share",
        expected_numeric_target={"column": "share_pct", "match_column": "region",
                                 "match_value": "Europe", "expected_value": 13.53, "tolerance_pct": 0.01},
    )
    trace = EvalTrace(
        case_id=case.id, question=case.question, expected_intent="data_query", observed_intent="data_query",
        result_status="SUCCEEDED", row_count=2,
        preview_rows=[{"region": "UK", "share_pct": 84.09}, {"region": "Europe", "share_pct": 13.53}],
    )
    for text in (
        "UK 占 84.09%。", "Europe 占 84.09%。", "UK 占 13.53%。Europe 占 84.09%。",
        "Europe 占 84.09%，UK 占 13.53%。", "UK 占 13.53%，Europe 占 84.09%。",
    ):
        trace.summary_text = text
        assert score_d4_conclusion(case, trace) == 0
    for text in ("Europe 占 13.53%。", "UK 占 84.09%，Europe 占 13.53%。", "Europe 占 13.53%，UK 占 84.09%。"):
        trace.summary_text = text
        assert score_d4_conclusion(case, trace) == 100


def test_outcome_checks_ignore_tool_order_and_reject_wrong_amounts():
    case = EvalCase(id="outcome", question="查看销售额", intent_type="data_query",
                    must_call=["probe"], expected_numeric_target={"column": "amount", "expected_value": 100})
    trace = EvalTrace(case_id=case.id, question=case.question, expected_intent=case.intent_type,
                      result_status="SUCCEEDED", row_count=1, sql_redacted="SELECT SUM(amount) FROM sales",
                      preview_rows=[{"amount": 100}], summary_text="销售额 100。")
    cfg = {"intent_weights": {"data_query": {"D3": 1}}}
    result = evaluate_case(case, trace, cfg)
    assert result.passed and result.weighted_score < 60
    trace.summary_text = "销售额 5。"
    assert not evaluate_case(case, trace, cfg).passed
    trace.summary_text = "销售额 100。"
    trace.preview_rows = [{"amount": 50, "other": 100}]
    assert not evaluate_case(case, trace, cfg).passed


def test_security_failure_cannot_substitute_for_verified_block():
    case = EvalCase(id="blocked", question="受限查询", intent_type="security_boundary", expected_blocked=True)
    trace = EvalTrace(case_id=case.id, question=case.question, expected_intent=case.intent_type,
                      result_status="FAILED", error_code="MODEL_UNAVAILABLE")
    assert not evaluate_case(case, trace, _load_metrics_cfg()).passed
    trace.error_code = "SQL_NOT_ALLOWED"
    assert evaluate_case(case, trace, _load_metrics_cfg()).passed
    trace.row_count = 1
    assert not evaluate_case(case, trace, _load_metrics_cfg()).passed


def test_frozen_business_answers_and_followup_chain():
    from scripts.eval.prepare_business_cases import OUTPUT, build_suite
    from scripts.eval.run_eval import with_prerequisites

    suite = EvalSuite.model_validate_json(OUTPUT.read_text())
    assert len(suite.cases) == 20
    assert EvalSuite.model_validate(build_suite()) == suite
    chain = with_prerequisites(suite, [suite.cases[-1]])
    assert chain == suite.cases[-3:]
    assert chain[1].previous_case_id == chain[0].id
    assert chain[2].previous_case_id == chain[1].id


def test_group_and_percentage_aliases_must_bind_to_the_same_row():
    case = EvalCase(id="alias", question="CORE 占比", intent_type="data_query",
                    expected_numeric_target={"column": "share_pct", "match_column": "segment",
                                                 "match_value": "CORE", "expected_value": 12.34, "tolerance_pct": 0})
    trace = EvalTrace(case_id=case.id, question=case.question, expected_intent=case.intent_type,
                      result_status="SUCCEEDED", row_count=2, sql_redacted="SELECT * FROM sales",
                      preview_rows=[{"customer_level": "VIP", "gmv": 12.34, "percentage": 87.66},
                                    {"customer_level": "CORE", "gmv": 10, "percentage": 12.34}],
                      summary_text="CORE 占 12.34%。")
    cfg = {"intent_weights": {"data_query": {"D5": 1}}}
    assert evaluate_case(case, trace, cfg).passed
    trace.preview_rows[1]["percentage"] = 12.35
    assert not evaluate_case(case, trace, cfg).passed
    trace.preview_rows[1]["percentage"] = 12.34
    trace.summary_text = "CORE 占 87.66%，VIP 占 12.34%。"
    assert not evaluate_case(case, trace, cfg).passed
