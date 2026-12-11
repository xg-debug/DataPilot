from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Dict, List, Literal, Optional, Sequence

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.errors import AppError

logger = logging.getLogger(__name__)

_ATTRIBUTION_HINTS = (
    "为什么",
    "为何",
    "下降",
    "下跌",
    "暴跌",
    "骤降",
    "增长原因",
    "上涨原因",
    "波动",
    "归因",
    "主因",
    "拆解",
)
_DEEP_ANALYSIS_HINTS = (
    "帕累托",
    "累计占比",
    "分位数",
    "中位数",
    "相关性",
    "透视",
    "箱线图",
    "分布",
)
_CLARIFY_HINTS = ("怎么算", "口径是什么", "字段含义")


class IntentPacket(BaseModel):
    """Structured entry-layer intent contract (D-14 / AC-59)."""

    model_config = ConfigDict(extra="forbid")

    intent_type: Literal[
        "data_query", "attribution", "deep_analysis", "clarify", "unsupported"
    ] = "data_query"
    secondary_intents: List[str] = Field(default_factory=list)
    confidence: float = Field(default=0.85, ge=0.0, le=1.0)
    metric_hints: List[str] = Field(default_factory=list)
    dimension_hints: List[str] = Field(default_factory=list)
    time_window: Optional[str] = None
    compare_window: Optional[str] = None
    used_fallback: bool = False


class IntentAgent:
    """Fast-tier intent classifier with deterministic rule fallback when LLM is unavailable."""

    @classmethod
    def classify(
        cls,
        question: str,
        *,
        llm_client: Any = None,
        metric_names: Sequence[str] = (),
        dimension_names: Sequence[str] = (),
    ) -> tuple[IntentPacket, Optional[Dict[str, Any]]]:
        started = time.perf_counter()
        if llm_client is not None and hasattr(llm_client, "complete_json"):
            system_prompt = (
                "You are DataPilot's entry intent classifier. "
                "Output ONLY valid JSON matching schema: "
                "{\"intent_type\":\"data_query|attribution|deep_analysis|clarify|unsupported\","
                "\"secondary_intents\":[],\"confidence\":0.9,\"metric_hints\":[],"
                "\"dimension_hints\":[],\"time_window\":null,\"compare_window\":null}.\n"
                "Classification rules:\n"
                "- attribution: asking WHY a metric increased, decreased, or fluctuated between periods, "
                "or requesting root-cause/driver decomposition (e.g. 为什么/原因/增长原因/归因/主因/拆解/波动/下降/上涨).\n"
                "- deep_analysis: requesting Pareto 80/20 (帕累托/二八/集中度), quantiles/percentiles/median "
                "(分位数/中位数), correlation (相关性), distribution (分布), or pivot analysis.\n"
                "- clarify: asking how a metric is defined or calculated (怎么算/口径是什么/字段含义).\n"
                "- data_query: standard metric aggregation, ranking, trend, or detail lookup.\n"
                "- unsupported: non-analytical or out-of-scope requests."
            )
            user_prompt = json.dumps(
                {
                    "question": question,
                    "known_metrics": list(metric_names)[:20],
                    "known_dimensions": list(dimension_names)[:30],
                },
                ensure_ascii=False,
            )
            try:
                res = llm_client.complete_json(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    tier="fast",
                )
                raw_parsed = dict(res.get("parsed") or {})
                allowed_keys = set(IntentPacket.model_fields.keys())
                parsed = {k: v for k, v in raw_parsed.items() if k in allowed_keys}
                raw_intent = str(parsed.get("intent_type") or "data_query").strip().lower()
                if raw_intent == "clarification":
                    raw_intent = "clarify"
                parsed["intent_type"] = raw_intent
                parsed["used_fallback"] = False
                packet = IntentPacket.model_validate(parsed)
                usage = res.get("usage")
                if isinstance(usage, dict):
                    return packet, usage
                return packet, {
                    "tier": "fast",
                    "model": "mock-fast",
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "duration_ms": int((time.perf_counter() - started) * 1000),
                }
            except (
                AppError,
                httpx.HTTPError,
                RuntimeError,
                TimeoutError,
                json.JSONDecodeError,
                ValueError,
                TypeError,
                KeyError,
                ValidationError,
            ) as exc:
                logger.warning("IntentAgent LLM failed, falling back to rules: %s", exc)

        return (
            cls.classify_with_rules(
                question, metric_names=metric_names, dimension_names=dimension_names
            ),
            None,
        )

    @staticmethod
    def classify_with_rules(
        question: str,
        *,
        metric_names: Sequence[str] = (),
        dimension_names: Sequence[str] = (),
    ) -> IntentPacket:
        q = (question or "").strip()
        q_low = q.lower()

        intent_type: Literal["data_query", "attribution", "deep_analysis", "clarify", "unsupported"]
        secondary: List[str] = []
        if any(tok in q_low for tok in _ATTRIBUTION_HINTS):
            intent_type = "attribution"
            if any(tok in q_low for tok in _DEEP_ANALYSIS_HINTS):
                secondary.append("deep_analysis")
        elif any(tok in q_low for tok in _DEEP_ANALYSIS_HINTS):
            intent_type = "deep_analysis"
        elif any(tok in q_low for tok in _CLARIFY_HINTS):
            intent_type = "clarify"
        else:
            intent_type = "data_query"

        time_window: Optional[str] = None
        compare_window: Optional[str] = None
        if "昨天" in q_low and "前天" in q_low:
            time_window = "yesterday"
            compare_window = "day_before_yesterday"
        elif "本月" in q_low and "上月" in q_low:
            time_window = "this_month"
            compare_window = "last_month"
        elif "环比" in q_low:
            compare_window = "previous_period"
        elif "同比" in q_low:
            compare_window = "year_over_year"

        if time_window is None:
            for kw, norm in (
                ("最近7天", "last_7_days"),
                ("近7天", "last_7_days"),
                ("最近30天", "last_30_days"),
                ("近30天", "last_30_days"),
                ("昨天", "yesterday"),
                ("今天", "today"),
                ("本月", "this_month"),
                ("上月", "last_month"),
            ):
                if kw in q_low:
                    time_window = norm
                    break

        metric_hints = [m for m in metric_names if m and m.lower() in q_low]
        dimension_hints = [d for d in dimension_names if d and d.lower() in q_low]

        # Extract quoted/common KPI phrases when dataset has none configured yet
        if not metric_hints and re.search(r"gmv|销售额|营收|订单量|转化率|客单价", q_low):
            m = re.search(r"gmv|销售额|营收|订单量|转化率|客单价", q_low)
            if m:
                metric_hints.append(m.group(0).upper() if m.group(0) == "gmv" else m.group(0))

        return IntentPacket(
            intent_type=intent_type,
            secondary_intents=secondary,
            confidence=0.78 if intent_type != "data_query" else 0.82,
            metric_hints=metric_hints,
            dimension_hints=dimension_hints,
            time_window=time_window,
            compare_window=compare_window,
            used_fallback=True,
        )
