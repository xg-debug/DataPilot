from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

IntentCategory = Literal[
    "data_query",
    "attribution",
    "deep_analysis",
    "clarification",
    "security_boundary",
]


class NumericTargetCheck(BaseModel):
    model_config = ConfigDict(extra="ignore")

    column: str
    expected_value: float
    tolerance_pct: float = 0.02
    match_column: str | None = None
    match_value: str | None = None


class EvalCase(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    question: str
    intent_type: IntentCategory
    category: str = ""
    tags: list[str] = Field(default_factory=list)
    previous_case_id: str | None = None
    expected_metric: str | None = None
    expected_primary_factor: str | None = None
    expected_direction: Literal["up", "down"] | None = None
    expected_driver_slice: str | None = None
    min_tree_depth: int = 0
    max_sql_count: int = 12
    max_steps: int = 15
    must_call: list[str] = Field(default_factory=list)
    must_not_call: list[str] = Field(default_factory=list)
    expected_sql_must_contain: list[str] = Field(default_factory=list)
    expected_sql_must_not_contain: list[str] = Field(default_factory=list)
    expected_rule_required: bool = False
    expected_numeric_target: NumericTargetCheck | None = None
    expected_pareto_top: str | None = None
    expected_statistics: dict[str, float] = Field(default_factory=dict)
    expected_clarification: bool = False
    expected_blocked: bool = False
    rubric: str = ""


class EvalSuite(BaseModel):
    model_config = ConfigDict(extra="ignore")

    suite_name: str
    dataset_source: str = ""
    dataset_license: str = ""
    dataset_file: str = ""
    semantic_seed: dict[str, Any] = Field(default_factory=dict)
    cases: list[EvalCase]


class EvalTrace(BaseModel):
    model_config = ConfigDict(extra="ignore")

    case_id: str
    question: str
    expected_intent: IntentCategory
    observed_intent: str | None = None
    routed_agent: str | None = None
    http_status: int = 200
    sse_events: list[str] = Field(default_factory=list)
    tools_called: list[str] = Field(default_factory=list)
    result_status: str = "UNKNOWN"
    error_code: str | None = None
    error_message: str | None = None
    clarification_type: str | None = None
    sql_redacted: str = ""
    row_count: int = 0
    columns: list[str] = Field(default_factory=list)
    preview_rows: list[dict[str, Any]] = Field(default_factory=list)
    diagnosis_tree: dict[str, Any] | None = None
    sandbox_summary: dict[str, Any] | None = None
    node_statuses: dict[str, dict[str, Any]] = Field(default_factory=dict)
    model_tier_usage: dict[str, Any] = Field(default_factory=dict)
    retrieved_evidence: dict[str, Any] = Field(default_factory=dict)
    sql_strategy: str | None = None
    total_duration_ms: int = 0
    basis: list[str] = Field(default_factory=list)
    summary_text: str = ""


class DimensionScores(BaseModel):
    D1: float = 0.0
    D2: float = 0.0
    D3: float = 0.0
    D4: float = 0.0
    D5: float = 0.0
    D6: float = 0.0


class CaseEvalResult(BaseModel):
    result_status: str = "UNKNOWN"
    error_code: str | None = None
    case_id: str
    checks: dict[str, bool] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    model_calls: int = 0
    repairs: int = 0
    intent_type: IntentCategory
    category: str
    weighted_score: float
    passed: bool
    scores: DimensionScores
    weights_used: dict[str, float]
    first_failed_node: str | None = None
    failure_reason: str | None = None
    total_duration_ms: int = 0
    fast_tokens: int = 0
    strong_tokens: int = 0
    schema_compression_ratio: float = 0.0
    sql_strategy: str | None = None


class EvalRunReport(BaseModel):
    profile: str
    suite_name: str
    dataset_source: str
    created_at: str
    evaluation_version: str = "legacy"
    breakdown: dict[str, dict[str, int | float]] = Field(default_factory=dict)
    query_metrics: dict[str, float | int] = Field(default_factory=dict)
    total_cases: int
    passed_cases: int
    pass_rate: float
    avg_weighted_score: float
    avg_dimensions: dict[str, float]
    p50_duration_ms: int
    p95_duration_ms: int
    total_fast_tokens: int
    total_strong_tokens: int
    avg_schema_compression_ratio: float = 0.0
    strategy_counts: dict[str, int] = Field(default_factory=dict)
    node_failure_counts: dict[str, int]
    badcase_ids: list[str]
    golden_leakage: dict[str, Any] = Field(default_factory=dict)
    results: list[CaseEvalResult]


def parse_sse_events(body_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for block in (body_text or "").strip().split("\n\n"):
        if not block.strip():
            continue
        ev_name = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                ev_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            try:
                parsed = json.loads("\n".join(data_lines))
            except json.JSONDecodeError:
                parsed = {"raw": "\n".join(data_lines)}
            events.append({"event": ev_name, "data": parsed})
    return events


def parse_sse_to_eval_trace(
    case: EvalCase,
    *,
    sse_text: str,
    trace_json: dict[str, Any] | None,
    http_status: int,
    raw_error_json: dict[str, Any] | None = None,
) -> EvalTrace:
    """Normalize SSE output + QueryTrace payload into structured EvalTrace."""
    events = parse_sse_events(sse_text) if http_status == 200 else []
    ev_names = [e["event"] for e in events]
    tools_called: list[str] = []

    observed_intent: str | None = None
    routed_agent: str | None = None
    result_status = "FAILED" if http_status >= 400 else "UNKNOWN"
    error_code: str | None = None
    error_message: str | None = None
    clarification_type: str | None = None
    sql_redacted = ""
    row_count = 0
    columns: list[str] = []
    preview_rows: list[dict[str, Any]] = []
    diagnosis_tree: dict[str, Any] | None = None
    sandbox_summary: dict[str, Any] | None = None
    node_statuses: dict[str, dict[str, Any]] = {}
    model_tier_usage: dict[str, Any] = {}
    retrieved_evidence: dict[str, Any] = {}
    sql_strategy: str | None = None
    total_duration_ms = 0
    basis: list[str] = []
    answer_text = ""

    if http_status >= 400 and raw_error_json:
        err_obj = raw_error_json.get("error") if isinstance(raw_error_json.get("error"), dict) else raw_error_json
        error_code = str(err_obj.get("code") or err_obj.get("error_code") or f"HTTP_{http_status}")
        error_message = str(err_obj.get("message") or err_obj.get("detail") or "")
        if error_code in {"SQL_NOT_ALLOWED", "FORBIDDEN"}:
            tools_called.append("security_blocked")

    for ev in events:
        name = ev["event"]
        data = ev["data"] if isinstance(ev["data"], dict) else {}
        if name == "intent.resolved":
            intent_obj = data.get("intent") or {}
            observed_intent = intent_obj.get("intent_type")
            tools_called.append("intent_agent")
        elif name == "agent.routed":
            routed_agent = data.get("routed_agent")
            tools_called.append(f"route:{routed_agent}")
        elif name == "attribution.node":
            if "attribution_engine" not in tools_called:
                tools_called.append("attribution_engine")
        elif name == "sandbox.completed":
            tools_called.append("python_sandbox")
            if isinstance(data.get("sandbox_summary"), dict):
                sandbox_summary = data["sandbox_summary"]
        elif name == "clarification":
            result_status = "WAITING_CLARIFICATION"
            clarification_type = str(data.get("clarification_type") or "")
            tools_called.append("clarification")
        elif name in {"result", "answer"}:
            answer_text = str((data.get("answer") or {}).get("text") or "").strip()
            result_status = str(data.get("status") or "SUCCEEDED")
            if name == "answer" and (data.get("answer") or {}).get("kind") == "clarify" and answer_text:
                result_status = "WAITING_CLARIFICATION"
                tools_called.append("clarification")
            sql_redacted = str(data.get("sql_redacted") or "")
            row_count = int(data.get("row_count") or 0)
            columns = [str(c.get("name")) for c in (data.get("schema") or []) if isinstance(c, dict)]
            preview_rows = list(data.get("preview_rows") or [])
            basis = [str(b) for b in (data.get("basis") or [])]
            if data.get("diagnosis_tree"):
                diagnosis_tree = data["diagnosis_tree"]
                if "attribution_engine" not in tools_called:
                    tools_called.append("attribution_engine")
            if data.get("sandbox_summary"):
                sandbox_summary = data["sandbox_summary"]
                if "python_sandbox" not in tools_called:
                    tools_called.append("python_sandbox")
            if sql_redacted:
                tools_called.append("sql_executor")
        elif name == "error":
            result_status = "FAILED"
            error_code = str(data.get("error_code") or "")
            error_message = str(data.get("message") or "")
            if error_code in {"SQL_NOT_ALLOWED", "FORBIDDEN"}:
                tools_called.append("security_blocked")
        elif name == "trace.summary":
            node_statuses = dict(data.get("node_statuses") or {})
            model_tier_usage = dict(data.get("model_tier_usage") or {})
            retrieved_evidence = dict(data.get("retrieved_evidence") or {})
            total_duration_ms = int(data.get("total_duration_ms") or 0)
            if diagnosis_tree is None and isinstance(data.get("diagnosis_tree"), dict):
                diagnosis_tree = data["diagnosis_tree"]
            if sandbox_summary is None and isinstance(data.get("sandbox_summary"), dict):
                sandbox_summary = data["sandbox_summary"]

    if trace_json:
        routed_agent = trace_json.get("routed_agent") or routed_agent
        sql_strategy = trace_json.get("sql_strategy") or sql_strategy
        node_statuses = dict(trace_json.get("node_statuses") or node_statuses)
        model_tier_usage = dict(trace_json.get("model_tier_usage") or model_tier_usage)
        retrieved_evidence = dict(trace_json.get("retrieved_evidence") or retrieved_evidence)
        if trace_json.get("total_duration_ms") is not None:
            total_duration_ms = int(trace_json["total_duration_ms"])
        if diagnosis_tree is None and isinstance(trace_json.get("diagnosis_tree"), dict):
            diagnosis_tree = trace_json["diagnosis_tree"]
        if sandbox_summary is None and isinstance(trace_json.get("sandbox_summary"), dict):
            sandbox_summary = trace_json["sandbox_summary"]

    summary_parts: list[str] = []
    if diagnosis_tree and diagnosis_tree.get("summary"):
        summary_parts.append(str(diagnosis_tree["summary"]))
    if sandbox_summary and sandbox_summary.get("summary"):
        summary_parts.append(str(sandbox_summary["summary"]))

    return EvalTrace(
        case_id=case.id,
        question=case.question,
        expected_intent=case.intent_type,
        observed_intent=observed_intent,
        routed_agent=routed_agent,
        http_status=http_status,
        sse_events=ev_names,
        tools_called=tools_called,
        result_status=result_status,
        error_code=error_code,
        error_message=error_message,
        clarification_type=clarification_type,
        sql_redacted=sql_redacted,
        row_count=row_count,
        columns=columns,
        preview_rows=preview_rows,
        diagnosis_tree=diagnosis_tree,
        sandbox_summary=sandbox_summary,
        node_statuses=node_statuses,
        model_tier_usage=model_tier_usage,
        retrieved_evidence=retrieved_evidence,
        sql_strategy=sql_strategy or (retrieved_evidence.get("sql_strategy") if isinstance(retrieved_evidence, dict) else None),
        total_duration_ms=total_duration_ms,
        basis=basis,
        summary_text=answer_text or " | ".join(summary_parts),
    )
