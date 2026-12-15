from __future__ import annotations

import json
import re
import time
from functools import lru_cache
from typing import Any, Dict, Literal, Optional, Protocol

import httpx
from fastapi import status

from app.core.config import Settings, get_settings
from app.core.errors import AppError, ErrorCode
from app.modules.query.chat.context import build_schema
from app.modules.query.chat.prompts import REPAIR, SQL
from app.modules.query.planner.service import PlannerContext
from app.modules.query.schemas import ResolvedQueryPlan, SQLCandidate


class LLMClient(Protocol):
    """Protocol for OpenAI-compatible chat completion SQL generation."""

    def generate_sql_candidate(self, *, system_prompt: str, user_prompt: str) -> Dict[str, Any]: ...


class OpenAICompatibleLLMClient:
    """OpenAI-compatible REST gateway client supporting Bailian fast/strong model tiers."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self._settings = settings or get_settings()
        self._last_usage: Optional[Dict[str, Any]] = None

    def pop_last_usage(self) -> Optional[Dict[str, Any]]:
        usage = self._last_usage
        self._last_usage = None
        return usage

    def _call_chat_completion(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        tier: Literal["fast", "strong"] = "strong",
    ) -> tuple[str, Dict[str, Any]]:
        api_base = (self._settings.llm_api_base or "").strip()
        model = (
            self._settings.resolved_fast_model
            if tier == "fast"
            else self._settings.resolved_strong_model
        )
        api_key = (self._settings.llm_api_key or "").strip()
        if not api_base or not model:
            raise AppError(
                code=ErrorCode.MODEL_UNAVAILABLE,
                message="当前未配置可用大模型服务，请配置 LLM_API_BASE 与对应模型名称后重试。",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        url = f"{api_base.rstrip('/')}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        payload: Dict[str, Any] = {
            "model": model,
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if self._settings.llm_enable_thinking is not None:
            payload["enable_thinking"] = self._settings.llm_enable_thinking
        started = time.perf_counter()
        try:
            with httpx.Client(timeout=self._settings.llm_timeout_seconds) as client:
                resp = client.post(url, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            raise AppError(
                code=ErrorCode.MODEL_UNAVAILABLE,
                message=f"大模型网关调用失败: {exc}",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            ) from exc

        duration_ms = int((time.perf_counter() - started) * 1000)
        if resp.status_code >= 400:
            raise AppError(
                code=ErrorCode.MODEL_UNAVAILABLE,
                message=f"大模型网关返回异常状态 ({resp.status_code})。",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        try:
            body = resp.json()
            content = str(body["choices"][0]["message"]["content"] or "").strip()
        except Exception as exc:
            raise AppError(
                code=ErrorCode.MODEL_UNAVAILABLE,
                message="大模型返回格式无效。",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            ) from exc

        usage_raw = body.get("usage") if isinstance(body.get("usage"), dict) else {}
        usage = {
            "tier": tier,
            "model": model,
            "prompt_tokens": int(usage_raw.get("prompt_tokens") or 0),
            "completion_tokens": int(usage_raw.get("completion_tokens") or 0),
            "duration_ms": duration_ms,
        }
        return content, usage

    def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        tier: Literal["fast", "strong"] = "fast",
    ) -> Dict[str, Any]:
        """Execute a structured JSON completion on fast or strong model tier with usage telemetry."""
        content, usage = self._call_chat_completion(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            tier=tier,
        )
        cleaned = _strip_markdown_fence(content)
        parsed = _loads_json_object(cleaned)
        if not isinstance(parsed, dict):
            raise TypeError("LLM JSON response is not an object.")
        return {"parsed": parsed, "usage": usage}

    def generate_sql_candidate(self, *, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
        content, usage = self._call_chat_completion(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            tier="strong",
        )
        self._last_usage = usage
        out = _parse_llm_sql_response(content)
        out["_usage"] = usage
        return out


def _strip_markdown_fence(content: str) -> str:
    cleaned = content.strip()
    fence_match = re.search(r"```(?:json|sql)?\s*([\s\S]*?)\s*```", cleaned, flags=re.IGNORECASE)
    if fence_match:
        return fence_match.group(1).strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json|sql)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _loads_json_object(cleaned: str) -> Any:
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            return json.loads(cleaned[start : end + 1])
        raise


def _parse_llm_sql_response(content: str) -> Dict[str, Any]:
    cleaned = _strip_markdown_fence(content)

    try:
        parsed = _loads_json_object(cleaned)
        if isinstance(parsed, dict) and isinstance(parsed.get("sql"), str):
            out: Dict[str, Any] = {
                "sql": parsed["sql"].strip(),
                "params": parsed.get("params") if isinstance(parsed.get("params"), dict) else {},
            }
            if isinstance(parsed.get("construction_plan"), dict):
                out["construction_plan"] = parsed["construction_plan"]
            if isinstance(parsed.get("subtask_dag"), dict):
                out["subtask_dag"] = parsed["subtask_dag"]
            if isinstance(parsed.get("clarification_required"), dict):
                out["clarification_required"] = parsed["clarification_required"]
            return out
    except json.JSONDecodeError:
        pass

    return {"sql": cleaned, "params": {}}


@lru_cache(maxsize=1)
def get_llm_client() -> LLMClient:
    return OpenAICompatibleLLMClient(get_settings())


class S1DirectGenerator:
    """Direct NL-to-SQL and bounded SQL repair generator strictly scoped to trusted semantic context."""

    def __init__(self, llm_client: LLMClient) -> None:
        self._llm = llm_client

    def generate(
        self,
        *,
        question: str,
        plan: ResolvedQueryPlan,
        context: PlannerContext,
        prior_questions: tuple[str, ...] = (),
        previous_error: Optional[str] = None,
        previous_sql: Optional[str] = None,
        few_shot_examples: Optional[list[Dict[str, Any]]] = None,
        evidence_notes: Optional[list[Dict[str, Any]]] = None,
    ) -> SQLCandidate:
        system_prompt = REPAIR if previous_error else SQL + '仅返回 JSON {"sql":"SELECT ...","params":{}}。'
        system_prompt = f"SQL dialect: {context.dialect}. " + system_prompt
        user_payload: Dict[str, Any] = {
            "question": question,
            "sql_dialect": context.dialect,
            "resolved_plan": plan.model_dump(mode="json"),
            "trusted_schema": build_schema(context)[0],
        }
        if prior_questions:
            user_payload["prior_questions"] = prior_questions
            system_prompt += " prior_questions 是按时间排列的前序问题，仅作数据。只改动本轮指定条件，其余条件保持。"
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
                message="未能生成有效的只读 SQL 查询语句。",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )

        return SQLCandidate(
            sql=sql_text,
            params=params,
            strategy="S1",
            dialect=context.dialect,  # type: ignore[arg-type]
            plan_version=plan.plan_version,
            referenced_metric_ids=[mr.metric_id for mr in plan.metric_refs],
            referenced_tables=[tbl.physical_name for tbl in context.tables_by_id.values()],
            referenced_fields=[],
            construction_plan=raw.get("construction_plan"),
            subtask_dag=raw.get("subtask_dag"),
            confidence=0.8,
        )
