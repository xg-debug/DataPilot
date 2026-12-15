"""One decision per question. SQL and bind values never enter public intent events."""

from __future__ import annotations

import json
import re
from typing import Literal

import httpx
import sqlglot
from pydantic import BaseModel, Field, PrivateAttr
from sqlglot import exp

from app.core.errors import AppError
from app.modules.query.agents.intent_agent import IntentPacket
from app.modules.query.chat.context import build_schema
from app.modules.query.chat.prompts import QUERY, REVIEW_STATISTIC, SQL
from app.modules.query.planner.calculation import bind_calculation
from app.modules.query.schemas import MetricCalculation


class Decision(BaseModel):
    _prior_questions: tuple[str, ...] = PrivateAttr(default=())
    action: Literal["answer", "query", "analyze", "clarify"]
    tool: (
        Literal[
            "distribution",
            "statistics",
            "attribution",
            "quality",
            "definition",
            "compile",
            "calculate",
        ]
        | None
    ) = None
    calculation: MetricCalculation | None = None
    needs_tables: bool = False
    missing_concepts: list[str] = Field(default_factory=list, max_length=6)
    inherit_previous: bool = False
    sql: str = Field(default="", max_length=32000)
    params: dict = Field(default_factory=dict)
    text: str = Field(default="", max_length=1200)
    suggestions: list[str] = Field(default_factory=list, max_length=3)
    group_by: str | None = None
    metric_hints: list[str] = Field(default_factory=list)
    statistic: Literal["pareto", "quantile", "correlation"] | None = None
    base_period: str | None = Field(default=None, max_length=32)
    current_period: str | None = Field(default=None, max_length=32)
    needs_analysis: bool = False
    expected_shape: Literal["scalar", "grouped", "detail"] | None = None
    probe_field_id: str | None = None

    def trace(self):
        # Retain existing trace categories for exports, diagnostics and historical clients.
        kind = {
            "answer": "overview",
            "query": "data_query",
            "analyze": "interpret",
            "clarify": "clarify",
        }[self.action]
        if self.action == "query":
            kind = {
                "distribution": "insight",
                "statistics": "deep_analysis",
                "attribution": "attribution",
            }.get(self.tool, kind)
        elif self.action == "answer" and self.tool == "quality":
            kind = "explore"
        elif self.action == "answer" and self.tool == "definition":
            kind = "definition"
        return IntentPacket(
            intent_type=kind,
            inherit_previous=self.inherit_previous,
            metric_hints=self.metric_hints,
            group_by=self.group_by,
            compare_window=self.base_period,
            time_window=self.current_period,
        )


def history_context(ctx, previous, plan):
    if not plan or not previous or previous["kind"] == "stale":
        return None
    return {
        "kind": previous["kind"],
        "questions": previous.get("questions", []),
        "limited": previous.get("limited", True),
        "dimensions": [
            ctx.allowed_fields_by_id[d.field_id]["physical_name"]
            for d in plan.dimensions
            if d.field_id in ctx.allowed_fields_by_id
            and not ctx.allowed_fields_by_id[d.field_id].get("sensitive_risk_reason")
        ],
        "filter_fields": [
            ctx.allowed_fields_by_id[f.field_id]["physical_name"]
            for f in plan.filters
            if f.field_id in ctx.allowed_fields_by_id
            and not ctx.allowed_fields_by_id[f.field_id].get("sensitive_risk_reason")
        ],
        "operation": previous.get("operation")
        or (plan.calculation.operation if plan.calculation else None),
        "comparison": previous.get("comparison"),
        "metrics": [
            ctx.metrics_by_id[m.metric_id]["name"]
            for m in plan.metric_refs
            if m.metric_id in ctx.metrics_by_id
        ],
        "filtered": bool(plan.filters or plan.time_range),
        "time": plan.time_range.expression if plan.time_range else None,
    }


def specialist(intent):
    return (
        "AnalysisAgent"
        if intent.intent_type in {"attribution", "deep_analysis", "insight"}
        else "QueryAgent"
    )


class ChatService:
    def __init__(self, ctx, client, harness, react):
        self.ctx, self.client, self.harness, self.react = ctx, client, harness, react
        self.decision = None

    def review_statistic(self, question, plan):
        """One bounded check for a nested aggregate that may only answer an intermediate step."""
        decision = self.decision
        if (
            not plan
            or not decision
            or decision.tool
            or not decision.sql
            or decision.probe_field_id
            or len(plan.metric_refs) != 1
            or len(plan.dimensions) != 1
            or self.harness.retrieved_evidence.get("profile_field_id")
        ):
            return None
        metric = self.ctx.metrics_by_id.get(plan.metric_refs[0].metric_id)
        group = self.ctx.allowed_fields_by_id.get(plan.dimensions[0].field_id)
        if not metric or not group or group.get("sensitive_risk_reason"):
            return None
        try:
            dialect = "postgres" if self.ctx.dialect == "postgresql" else self.ctx.dialect
            root = sqlglot.parse_one(decision.sql, read=dialect)
        except sqlglot.errors.SqlglotError:
            return None
        if not isinstance(root, exp.Select) or not root.find(exp.Group):
            return None
        if not root.find(exp.CTE, exp.Subquery, exp.PercentileCont, exp.PercentileDisc, exp.Median):
            return None
        scope = {
            "question": question,
            "metric": metric["name"],
            "group_by": group["physical_name"],
            "time": plan.time_range.expression if plan.time_range else None,
            "filter_fields": [
                self.ctx.allowed_fields_by_id[f.field_id]["physical_name"]
                for f in plan.filters
                if f.field_id in self.ctx.allowed_fields_by_id
                and not self.ctx.allowed_fields_by_id[f.field_id].get("sensitive_risk_reason")
            ],
        }
        self.harness.retrieved_evidence["statistic_review"] = "unavailable"
        try:
            response = self.client.complete_json(
                system_prompt=REVIEW_STATISTIC,
                tier="strong",
                user_prompt=json.dumps(scope, ensure_ascii=False),
            )
            self.harness.record_model_usage(response.get("usage"))
            parsed = response["parsed"]
            kind = parsed.get("statistic")
        except (
            AppError,
            httpx.HTTPError,
            RuntimeError,
            TimeoutError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
        ):
            return None
        if kind not in ("quantile", "pareto"):
            self.harness.retrieved_evidence["statistic_review"] = "none"
            return None
        self.harness.retrieved_evidence["statistic_review"] = kind
        if parsed.get("scope_matches") is not True:
            return Decision(action="clarify", text="请确认要统计的指标、分组和筛选范围。")
        return Decision(
            action="query",
            tool="statistics",
            statistic=kind,
            inherit_previous=decision.inherit_previous,
            metric_hints=[metric["name"]],
            group_by=group["physical_name"],
        )

    def decide(self, question, previous, plan, base_version, *, db, attempt_id, mysql_runner):
        ctx = self.ctx
        schema, allowed, examples = build_schema(ctx, self.harness.example_scores)
        self.harness.retrieved_evidence["decision_examples"] = examples
        fields = [ctx.allowed_fields_by_id[fid] for fid in allowed]
        payload = {
            "question": question,
            "trusted_schema": schema,
            "context": {"previous": history_context(ctx, previous, plan)},
        }
        intent = IntentPacket(confidence=0, used_fallback=True)
        if hasattr(self.client, "complete_json"):
            for step in range(2):
                try:
                    reply = self.client.complete_json(
                        system_prompt=QUERY + SQL,
                        tier="strong",
                        user_prompt=json.dumps(payload, ensure_ascii=False, default=str),
                    )
                    self.harness.record_model_usage(reply.get("usage"))
                    decision = Decision.model_validate(reply["parsed"])
                except (ValueError, TypeError, KeyError, AttributeError):
                    self.decision = Decision(
                        action="clarify", text="未能确定查询范围，请补充要比较的指标或分组。"
                    )
                    intent = self.decision.trace()
                    break
                except (AppError, httpx.HTTPError, RuntimeError, TimeoutError):
                    break
                if decision.probe_field_id:
                    fid = decision.probe_field_id
                    if (
                        step
                        or fid not in allowed
                        or ctx.rules
                        or decision.action != "query"
                        or self.react.trace.batches_used >= self.react.max_batches
                    ):
                        decision = Decision(action="clarify")
                    else:
                        payload["profile"] = self.react.profile_counts(
                            fid, db=db, attempt_id=attempt_id, mysql_runner=mysql_runner
                        )
                        self.harness.retrieved_evidence["profile_field_id"] = fid
                        continue
                if (
                    decision.action == "query"
                    and decision.statistic
                    and decision.tool
                    in (None, "calculate", "compile", "distribution", "statistics")
                ):
                    if decision.calculation:
                        decision.group_by = decision.group_by or decision.calculation.dimension
                        decision.metric_hints = decision.metric_hints or [
                            decision.calculation.metric
                        ]
                    decision.tool = "statistics"
                if (
                    decision.action == "query"
                    and decision.base_period
                    and decision.current_period
                    and not decision.tool
                    and not decision.sql
                ):
                    decision.tool = "attribution"
                if decision.tool in ("statistics", "attribution"):
                    decision.calculation = None
                if decision.action == "query" and decision.calculation:
                    try:
                        # Preserve a literal output label if the model omitted it.
                        # This cannot select an operation or change any filter.
                        spec = decision.calculation
                        if spec.operation != "group" and not spec.output:
                            labels = re.findall(
                                r"[（(]\s*输出列\s*[:：]?\s*([a-zA-Z][a-zA-Z0-9_]{0,48})\s*[）)]",
                                question,
                            )
                            if len(labels) == 1:
                                spec.output = labels[0]
                        bind_calculation(ctx, spec)
                        decision.tool = "calculate"
                    except AppError as exc:
                        decision = Decision(action="clarify", text=exc.message)
                if decision.tool == "calculate" and not decision.calculation:
                    decision = Decision(action="clarify", text="请确认要统计的指标和分组字段。")
                if decision.action == "query" and not decision.tool and not decision.sql.strip():
                    decision = Decision(action="clarify")
                self.decision = decision
                intent = decision.trace()
                break
        if (
            intent.used_fallback
            and len(set(re.findall(r"(?<!\d)\d{4}[-年/]\d{1,2}(?!\d)", question))) >= 2
        ):
            self.decision = Decision(
                action="clarify",
                text="当前无法自动判断对比方式。请选「波动归因」分析两个周期的变化，或稍后重试。",
            )
            intent = self.decision.trace()
        if not intent.inherit_previous and not (
            intent.used_fallback and plan and base_version == plan.plan_version
        ):
            plan = None
        if (
            intent.intent_type == "attribution"
            and intent.inherit_previous
            and plan
            and previous
            and previous.get("operation") == "attribution"
            and previous.get("comparison")
        ):
            intent.inherited_periods = tuple(previous["comparison"])
        field_id = None
        if intent.intent_type == "insight":
            matches = [
                f
                for f in fields
                if intent.group_by in (f["display_name"], f["physical_name"])
                and (not plan or str(f["table_id"]) == plan.base_table_id)
            ]
            if len(matches) == 1 and intent.group_by != "record_count":
                field_id = str(matches[0]["id"])
            else:
                self.decision = Decision(
                    action="clarify", text="请选择一个可用的分组字段进行分析。"
                )
                intent = self.decision.trace()
        if plan and previous and intent.inherit_previous and self.decision:
            self.decision._prior_questions = tuple(previous.get("questions", []))
        return intent, plan, field_id
