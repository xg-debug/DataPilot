from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import uuid
from collections.abc import Sequence
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx

ROOT_DIR = Path(__file__).resolve().parents[2]
API_DIR = ROOT_DIR / "apps" / "api"
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from scripts.eval.ablation import (
    ABLATION_PROFILES,
    CANONICAL_PROFILE_ORDER,
    AblationProfileConfig,
    render_ablation_matrix_markdown,
    render_compare_markdown,
)
from scripts.eval.failure_attribution import (
    archive_badcases,
    check_golden_leakage,
    locate_first_failed_node,
    summarize_node_failures,
)
from scripts.eval.scorers import evaluate_case
from scripts.eval.trace_models import (
    CaseEvalResult,
    EvalCase,
    EvalRunReport,
    EvalSuite,
    EvalTrace,
    parse_sse_events,
    parse_sse_to_eval_trace,
)

DEFAULT_SUITE_PATH = ROOT_DIR / "scripts" / "eval" / "golden_uci_online_retail.json"
DEFAULT_CONFIG_PATH = ROOT_DIR / "scripts" / "eval" / "metrics_config.json"
DEFAULT_OUT_DIR = ROOT_DIR / "scripts" / "eval" / "reports"


def _select_balanced_cases(cases: Sequence[EvalCase], limit: int | None) -> list[EvalCase]:
    if not limit or limit >= len(cases):
        return list(cases)
    by_intent: dict[str, list[EvalCase]] = {}
    for c in cases:
        by_intent.setdefault(c.intent_type, []).append(c)
    selected: list[EvalCase] = []
    idx = 0
    order = ["data_query", "attribution", "deep_analysis", "clarification", "security_boundary"]
    while len(selected) < limit:
        added = False
        for it in order:
            bucket = by_intent.get(it, [])
            if idx < len(bucket) and len(selected) < limit:
                selected.append(bucket[idx])
                added = True
        if not added:
            break
        idx += 1
    return selected


def _percentile(sorted_vals: list[int], p: float) -> int:
    if not sorted_vals:
        return 0
    pos = (len(sorted_vals) - 1) * p
    lo = int(pos)
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = pos - lo
    return round(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def _seed_dataset_for_profile(
    *,
    client: Any,
    headers: dict[str, str],
    dataset_file: Path,
    suite: EvalSuite,
    profile_cfg: AblationProfileConfig,
) -> tuple[str, dict[str, Any]]:
    import_data: dict[str, Any] = {"name": suite.semantic_seed.get("dataset_name") or suite.suite_name}
    if isinstance(suite.semantic_seed.get("column_types"), dict):
        import_data["column_types"] = json.dumps(suite.semantic_seed["column_types"])
    with dataset_file.open("rb") as fh:
        imp_resp = client.post(
            "/api/v1/datasets/import",
            headers=headers,
            data=import_data,
            files={"file": (dataset_file.name, fh.read(), "application/octet-stream")},
        )
    if imp_resp.status_code != 201:
        raise RuntimeError(f"Failed importing dataset {dataset_file}: {imp_resp.status_code} {imp_resp.text}")
    ds = imp_resp.json()
    dataset_id = ds["id"]

    tables = ds.get("tables") or []
    tables_by_name = {t["display_name"]: t for t in tables}
    forbidden_names = set(suite.semantic_seed.get("forbidden_fields") or [])
    fields_by_table_and_name: dict[str, dict[str, dict[str, Any]]] = {}

    for tbl in tables:
        fmap: dict[str, dict[str, Any]] = {}
        for fld in tbl.get("fields") or []:
            pname = fld["physical_name"]
            fmap[pname] = fld
            patch_body = {"status": "ACTIVE"}
            if pname in forbidden_names:
                patch_body["is_query_allowed"] = False
            r = client.patch(
                f"/api/v1/datasets/{dataset_id}/fields/{fld['id']}",
                headers=headers,
                json=patch_body,
            )
            if r.status_code != 200:
                raise RuntimeError(f"Failed updating field {pname}: {r.text}")
        fields_by_table_and_name[tbl["display_name"]] = fmap

    primary_tbl_name = suite.semantic_seed.get("primary_table") or (tables[0]["display_name"] if tables else "")
    primary_tbl = tables_by_name.get(primary_tbl_name) or tables[0]
    pf = fields_by_table_and_name[primary_tbl["display_name"]]

    # Seed metrics based on profile:
    # - Baseline registers SIMPLE GMV without decomposition and without mandatory order_status rule,
    #   exposing real caliber/rule omissions and attribution blind spots.
    # - Semantics/Hybrid/Full progressively unlock confirmed metrics, mandatory rules, and MULTIPLICATIVE decomposition.
    def _create_metric(payload: dict[str, Any]) -> None:
        r = client.post(f"/api/v1/datasets/{dataset_id}/metrics", headers=headers, json=payload)
        if r.status_code not in (200, 201):
            raise RuntimeError(f"Failed creating metric {payload.get('name')}: {r.status_code} {r.text}")

    time_field_name = suite.semantic_seed.get("time_field")
    time_fid = pf[time_field_name]["id"] if time_field_name and time_field_name in pf else None

    if not profile_cfg.enable_confirmed_metrics:
        # Baseline minimal metric without semantic rules or decomposition
        if "gmv" in pf:
            _create_metric(
                {
                    "name": "GMV",
                    "table_id": primary_tbl["id"],
                    "aggregation": "SUM",
                    "field_id": pf["gmv"]["id"],
                    "default_time_field_id": time_fid,
                    "status": "ACTIVE",
                }
            )
    else:
        attr_cfg = suite.semantic_seed.get("attribution_metric") or {}
        explicit_primary = any(
            m.get("table") == primary_tbl_name and m.get("field") == "gmv"
            and m.get("name") == "GMV" and m.get("aggregation", "SUM") == "SUM"
            for m in suite.semantic_seed.get("metrics") or []
        )
        if "gmv" in pf and (attr_cfg or not explicit_primary):
            gmv_payload: dict[str, Any] = {
                "name": attr_cfg.get("name") or "GMV",
                "table_id": primary_tbl["id"],
                "aggregation": "SUM",
                "field_id": pf["gmv"]["id"],
                "default_time_field_id": time_fid,
                "status": "ACTIVE",
            }
            if profile_cfg.enable_attribution_decomposition and attr_cfg:
                factors_payload: list[dict[str, Any]] = []
                for fspec in attr_cfg.get("factors") or []:
                    if fspec.get("kind") == "column" and fspec.get("column") in pf:
                        factors_payload.append(
                            {
                                "name": fspec["name"],
                                "label": fspec["label"],
                                "kind": "column",
                                "column_field_id": pf[fspec["column"]]["id"],
                            }
                        )
                    elif (
                        fspec.get("kind") == "ratio"
                        and fspec.get("numerator") in pf
                        and fspec.get("denominator") in pf
                    ):
                        factors_payload.append(
                            {
                                "name": fspec["name"],
                                "label": fspec["label"],
                                "kind": "ratio",
                                "numerator_field_id": pf[fspec["numerator"]]["id"],
                                "denominator_field_id": pf[fspec["denominator"]]["id"],
                            }
                        )
                dims_payload = [
                    {
                        "field_id": pf[dspec["field"]]["id"],
                        "label": dspec["label"],
                        "perspective": dspec.get("perspective", "business"),
                    }
                    for dspec in (attr_cfg.get("dimensions") or [])
                    if dspec.get("field") in pf
                ]
                if len(factors_payload) >= 2:
                    gmv_payload["formula_type"] = "MULTIPLICATIVE"
                    gmv_payload["decomposition"] = {
                        "total_field_id": pf["gmv"]["id"],
                        "factors": factors_payload,
                    }
                    gmv_payload["attribution_dimensions"] = dims_payload
            _create_metric(gmv_payload)

        if isinstance(suite.semantic_seed.get("metrics"), list):
            for mspec in suite.semantic_seed["metrics"]:
                t_name = mspec.get("table")
                f_name = mspec.get("field")
                if t_name not in tables_by_name:
                    continue
                t_obj = tables_by_name[t_name]
                t_fields = fields_by_table_and_name[t_name]
                agg = mspec.get("aggregation", "SUM")
                fid = t_fields[f_name]["id"] if f_name and f_name in t_fields else None
                if agg != "COUNT" and fid is None:
                    continue
                tf_name = mspec.get("time_field") or time_field_name
                tf_id = t_fields[tf_name]["id"] if tf_name and tf_name in t_fields else None
                _create_metric(
                    {
                        "name": mspec["name"],
                        "description": mspec.get("description") or "",
                        "table_id": t_obj["id"],
                        "aggregation": agg,
                        "field_id": fid,
                        "default_time_field_id": tf_id,
                        "status": "ACTIVE",
                    }
                )
        else:
            # Secondary confirmed metrics for order_count / total_quantity / buyer_count
            extra_metrics = (
                ("订单数", "order_count", "SUM"),
                ("总件数", "total_quantity", "SUM"),
                ("买家数", "buyer_count", "SUM"),
            )
            for m_name, col_name, agg in extra_metrics:
                if col_name in pf:
                    _create_metric(
                        {
                            "name": m_name,
                            "table_id": primary_tbl["id"],
                            "aggregation": agg,
                            "field_id": pf[col_name]["id"],
                            "default_time_field_id": time_fid,
                            "status": "ACTIVE",
                        }
                    )

        if isinstance(suite.semantic_seed.get("relations"), list):
            for rel_cfg in suite.semantic_seed["relations"]:
                lt_name = rel_cfg.get("left_table")
                rt_name = rel_cfg.get("right_table")
                if lt_name not in tables_by_name or rt_name not in tables_by_name:
                    continue
                lt_fields = fields_by_table_and_name[lt_name]
                rt_fields = fields_by_table_and_name[rt_name]
                jkeys = []
                for kp in rel_cfg.get("join_keys") or []:
                    lf = kp.get("left_field")
                    rf = kp.get("right_field")
                    if lf in lt_fields and rf in rt_fields:
                        jkeys.append({"left_field_id": lt_fields[lf]["id"], "right_field_id": rt_fields[rf]["id"]})
                if not jkeys:
                    continue
                rel_resp = client.post(
                    f"/api/v1/datasets/{dataset_id}/relations",
                    headers=headers,
                    json={
                        "left_table_id": tables_by_name[lt_name]["id"],
                        "right_table_id": tables_by_name[rt_name]["id"],
                        "join_keys": jkeys,
                        "cardinality": rel_cfg.get("cardinality", "N:1"),
                        "source": "MANUAL",
                        "status": "ACTIVE",
                    },
                )
                if rel_resp.status_code not in (200, 201):
                    raise RuntimeError(f"Failed creating relation {lt_name}->{rt_name}: {rel_resp.status_code} {rel_resp.text}")

    if profile_cfg.enable_semantic_rules:
        if isinstance(suite.semantic_seed.get("rules"), list):
            for rule_cfg in suite.semantic_seed["rules"]:
                t_name = rule_cfg.get("table")
                f_name = rule_cfg.get("field")
                if t_name not in tables_by_name or f_name not in fields_by_table_and_name.get(t_name, {}):
                    continue
                t_obj = tables_by_name[t_name]
                t_fields = fields_by_table_and_name[t_name]
                rule_resp = client.post(
                    f"/api/v1/datasets/{dataset_id}/rules",
                    headers=headers,
                    json={
                        "name": rule_cfg["name"],
                        "table_id": t_obj["id"],
                        "filter_spec": [
                            {
                                "field_id": t_fields[f_name]["id"],
                                "op": rule_cfg.get("op", "eq"),
                                "value": rule_cfg.get("value"),
                            }
                        ],
                        "status": "ACTIVE",
                    },
                )
                if rule_resp.status_code not in (200, 201):
                    raise RuntimeError(f"Failed creating rule {rule_cfg['name']}: {rule_resp.status_code} {rule_resp.text}")
        else:
            rule_cfg = suite.semantic_seed.get("mandatory_rule")
            if isinstance(rule_cfg, dict) and rule_cfg.get("field") in pf:
                rule_resp = client.post(
                    f"/api/v1/datasets/{dataset_id}/rules",
                    headers=headers,
                    json={
                        "name": rule_cfg["name"],
                        "table_id": primary_tbl["id"],
                        "filter_spec": [
                            {
                                "field_id": pf[rule_cfg["field"]]["id"],
                                "op": rule_cfg.get("op", "eq"),
                                "value": rule_cfg.get("value"),
                            }
                        ],
                        "status": "ACTIVE",
                    },
                )
                if rule_resp.status_code not in (200, 201):
                    raise RuntimeError(f"Failed creating rule: {rule_resp.status_code} {rule_resp.text}")

    return dataset_id, ds


def with_prerequisites(suite: EvalSuite, selected: Sequence[EvalCase]) -> list[EvalCase]:
    """Follow-ups run in order and never silently start an empty session."""
    by_id = {c.id: c for c in suite.cases}
    if len(by_id) != len(suite.cases):
        raise ValueError("Duplicate case IDs")
    ordered = {}
    consumed = set()
    for case in selected:
        chain = []
        while case.id not in ordered:
            if case.id in chain:
                raise ValueError("Cyclic follow-up dependency")
            chain.append(case.id)
            if not case.previous_case_id:
                break
            if case.previous_case_id in consumed or case.previous_case_id not in by_id:
                raise ValueError("Follow-up requires a unique, existing previous turn")
            consumed.add(case.previous_case_id)
            case = by_id[case.previous_case_id]
        for key in reversed(chain):
            ordered[key] = by_id[key]
    return list(ordered.values())


def case_session(client, base, headers, dataset_id, case, sessions):
    if case.previous_case_id:
        sid = sessions[case.previous_case_id]
    else:
        response = client.post(f"{base}/api/v1/sessions", headers=headers,
                               json={"dataset_id": dataset_id, "title": case.id})
        response.raise_for_status()
        sid = response.json()["id"]
    sessions[case.id] = sid
    if not case.previous_case_id:
        return sid, None
    history = client.get(f"{base}/api/v1/sessions/{sid}", headers=headers)
    history.raise_for_status()
    turns = history.json()["turns"]
    return sid, turns[-1].get("plan_version") if turns else None


def record_outcome(case, trace, result, results):
    if case.previous_case_id:
        parent = next(r for r in results if r.case_id == case.previous_case_id)
        result.checks["previous_turn"] = parent.passed
        result.passed = all(result.checks.values())
    result.first_failed_node, result.failure_reason = locate_first_failed_node(case, trace, result)
    results.append(result)


def _execute_inprocess_profile(
    *,
    suite: EvalSuite,
    cases: list[EvalCase],
    dataset_file: Path,
    metrics_config: dict[str, Any],
    profile_cfg: AblationProfileConfig,
    live_llm: bool,
    llm_judge: bool,
    badcases_dir: Path,
    local_embeddings: bool = False,
    observations: Path | None = None,
    analysis_mode: str = "auto",
) -> EvalRunReport:
    from app.core.database import Base, create_db_engine, get_db
    from app.core.rate_limit import InMemoryRateLimiter, get_rate_limiter
    from app.core.storage import InMemoryObjectStorage, get_object_storage
    from app.main import app
    from app.modules.analysis import models as _analysis_models  # noqa: F401
    from app.modules.datasets import models as _dataset_models
    from app.modules.feedback import models as _feedback_models  # noqa: F401
    from app.modules.identity.mailer import InMemoryMailSender, get_mail_sender
    from app.modules.query import models as _query_models  # noqa: F401
    from app.modules.query.agents.analysis_agent import AnalysisAgent
    from app.modules.query.chat import service as chat
    from app.modules.query.concurrency import (
        QueryConcurrencyManager,
        get_concurrency_manager,
    )
    from app.modules.query.generators.s1_direct import get_llm_client
    from app.modules.semantics import models as _semantic_models
    from app.modules.workers.events import InMemoryTaskEventBus, get_task_event_bus
    from fastapi.testclient import TestClient
    from sqlalchemy import event, select
    from sqlalchemy.orm import sessionmaker

    with tempfile.TemporaryDirectory(prefix=f"datapilot_eval_{profile_cfg.name}_") as tmp_dir:
        db_path = Path(tmp_dir) / "eval.db"
        engine = create_db_engine(f"sqlite:///{db_path.as_posix()}")

        @event.listens_for(engine, "connect")
        def _sqlite_fk(dbapi_conn, _rec) -> None:
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

        Base.metadata.create_all(bind=engine)
        testing_local = sessionmaker(bind=engine, autoflush=False, autocommit=False)
        mail_sender = InMemoryMailSender()
        rate_limiter = InMemoryRateLimiter()
        storage = InMemoryObjectStorage()
        event_bus = InMemoryTaskEventBus()
        concurrency = QueryConcurrencyManager()

        def _override_db():
            db = testing_local()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = _override_db
        app.dependency_overrides[get_mail_sender] = lambda: mail_sender
        app.dependency_overrides[get_rate_limiter] = lambda: rate_limiter
        app.dependency_overrides[get_object_storage] = lambda: storage
        app.dependency_overrides[get_task_event_bus] = lambda: event_bus
        app.dependency_overrides[get_concurrency_manager] = lambda: concurrency

        traces_by_id: dict[str, EvalTrace] = {}
        cases_by_id: dict[str, EvalCase] = {c.id: c for c in cases}
        results: list[CaseEvalResult] = []

        orig_route = chat.specialist
        orig_deep_analysis = AnalysisAgent.run_deep_analysis

        class _NoopLLMClient:
            def complete_json(self, **_kwargs: Any) -> dict[str, Any]:
                raise RuntimeError("Offline eval mode: live LLM disabled")

            def generate_sql_candidate(self, **_kwargs: Any) -> Any:
                from app.core.errors import AppError, ErrorCode

                raise AppError(
                    code=ErrorCode.MODEL_UNAVAILABLE,
                    message="离线评估未启用大模型生成。",
                    status_code=503,
                )

        try:
            if not live_llm:
                app.dependency_overrides[get_llm_client] = lambda: _NoopLLMClient()
            with ExitStack() as stack:
                if local_embeddings or not live_llm:
                    from app.modules.query.retrieval.embeddings import (
                        LocalHashEmbeddingClient,
                    )
                    stack.enter_context(patch("app.modules.query.retrieval.hybrid_search.get_embedding_client",
                                              return_value=LocalHashEmbeddingClient(dimensions=128)))

                if not profile_cfg.enable_attribution_decomposition:
                    # Force baseline/semantics/hybrid-only profiles not to enter attribution sub-tree engine
                    def _no_attr_route(intent: Any, *, has_declarative_metric: bool = False) -> str:
                        if intent.intent_type == "deep_analysis" and profile_cfg.enable_sandbox:
                            return "AnalysisAgent"
                        return "QueryAgent"

                    stack.enter_context(patch.object(chat, "specialist", side_effect=_no_attr_route))

                if not profile_cfg.enable_sandbox:
                    # Skip Python sandbox secondary transformation when sandbox is disabled in ablation profile
                    def _noop_sandbox(*, statistic: str | None = None, question: str, columns: list[str], rows: list[dict[str, Any]], harness: Any) -> dict[str, Any]:
                        return {"columns": columns, "rows": rows, "chart_recommendation": None}

                    stack.enter_context(
                        patch.object(AnalysisAgent, "run_deep_analysis", side_effect=_noop_sandbox)
                    )
                    if not profile_cfg.enable_attribution_decomposition:
                        stack.enter_context(
                            patch.object(
                                chat,
                                "specialist",
                                side_effect=lambda intent, *, has_declarative_metric=False: "QueryAgent",
                            )
                        )

                if not profile_cfg.enable_hybrid_retrieval:
                    # Return full unfiltered context when hybrid retrieval pruning is toggled off
                    def _full_context_retrieve(
                        db_sess: Any,
                        *,
                        dataset_id: Any,
                        owner_id: Any = None,
                        question: str = "",
                        dialect: str = "sqlite",
                        **kwargs: Any,
                    ) -> dict[str, Any]:
                        all_tids = [
                            str(tid)
                            for tid in db_sess.scalars(
                                select(_dataset_models.DatasetTable.id).where(
                                    _dataset_models.DatasetTable.dataset_id == dataset_id,
                                    _dataset_models.DatasetTable.is_active.is_(True),
                                )
                            ).all()
                        ]
                        return {
                            "selected_table_ids": all_tids,
                            "total_tables": len(all_tids),
                            "selected_tables_count": len(all_tids),
                            "schema_compression_ratio": 0.0,
                            "matched_metric_ids": [],
                            "matched_term_ids": [],
                            "matched_rule_ids": [],
                            "few_shot_examples": [],
                            "embedding_degraded": True,
                        }

                    stack.enter_context(
                        patch("app.modules.query.streaming.service.hybrid_retrieve", side_effect=_full_context_retrieve)
                    )

                with TestClient(app) as client:
                    # Register evaluator user
                    email = f"eval_{profile_cfg.name}@datapilot.local"
                    reg = client.post("/api/v1/auth/register", json={"email": email, "password": "EvalPassword123"})
                    if reg.status_code != 202:
                        raise RuntimeError(f"Register failed: {reg.text}")
                    match = re.search(r"验证码(?:为)?[：:]\s*(\d{6})", mail_sender.sent[-1].text_body)
                    assert match is not None
                    ver = client.post("/api/v1/auth/verify-email", json={"email": email, "code": match.group(1)})
                    assert ver.status_code == 200
                    login = client.post("/api/v1/auth/login", json={"email": email, "password": "EvalPassword123"})
                    assert login.status_code == 200
                    client.cookies.clear()
                    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

                    dataset_id, _ = _seed_dataset_for_profile(
                        client=client,
                        headers=headers,
                        dataset_file=dataset_file,
                        suite=suite,
                        profile_cfg=profile_cfg,
                    )

                    judge_client = get_llm_client() if (live_llm and llm_judge) else None

                    sessions = {}
                    for case in cases:
                        sess_id, version = case_session(client, "", headers, dataset_id, case, sessions)

                        resp = client.post(
                            "/api/v1/query/stream",
                            headers=headers,
                            json={
                                "session_id": sess_id,
                                "dataset_id": dataset_id,
                                "question": case.question,
                                "base_plan_version": version,
                                "analysis_mode": analysis_mode,
                                "client_request_id": f"{profile_cfg.name}-{case.id}-{uuid.uuid4().hex[:6]}",
                            },
                        )

                        trace_json: dict[str, Any] | None = None
                        raw_err: dict[str, Any] | None = None
                        if resp.status_code == 200:
                            evs = parse_sse_events(resp.text)
                            turn_id = None
                            for ev in evs:
                                if isinstance(ev.get("data"), dict) and ev["data"].get("turn_id"):
                                    turn_id = ev["data"]["turn_id"]
                                    break
                            if turn_id:
                                tr = client.get(f"/api/v1/query/turns/{turn_id}/trace", headers=headers)
                                if tr.status_code == 200:
                                    trace_json = tr.json()
                        else:
                            try:
                                raw_err = resp.json()
                            except ValueError:
                                raw_err = {"message": resp.text}

                        eval_trace = parse_sse_to_eval_trace(
                            case,
                            sse_text=resp.text if resp.status_code == 200 else "",
                            trace_json=trace_json,
                            http_status=resp.status_code,
                            raw_error_json=raw_err,
                        )
                        if observations:
                            observations.mkdir(parents=True, exist_ok=True)
                            path = observations / f"case-{len(results)+1}.json"
                            path.write_text(eval_trace.model_dump_json(indent=2), encoding="utf-8")
                        res = evaluate_case(case, eval_trace, metrics_config, judge_llm=judge_client)
                        record_outcome(case, eval_trace, res, results)
                        traces_by_id[case.id] = eval_trace

                    # Golden <-> Few-shot isolation check
                    with testing_local() as db:
                        few_shot_questions = [
                            row.question
                            for row in db.scalars(select(_semantic_models.SqlExample)).all()
                        ]
                    leakage_report = check_golden_leakage(suite, few_shot_questions)
        finally:
            chat.specialist = orig_route  # type: ignore[method-assign]
            AnalysisAgent.run_deep_analysis = orig_deep_analysis  # type: ignore[method-assign]
            app.dependency_overrides.clear()
            engine.dispose()

    badcase_ids = archive_badcases(
        results=results,
        traces_by_id=traces_by_id,
        cases_by_id=cases_by_id,
        badcases_dir=badcases_dir,
    )
    return _build_report(
        profile=profile_cfg.name if analysis_mode == "auto" else f"{profile_cfg.name}_manual_{analysis_mode}",
        suite=suite,
        results=results,
        badcase_ids=badcase_ids,
        leakage_report=leakage_report,
    )


def _execute_live_server(
    *,
    base_url: str,
    token: str,
    dataset_id: str,
    suite: EvalSuite,
    cases: list[EvalCase],
    metrics_config: dict[str, Any],
    profile_name: str,
    badcases_dir: Path,
) -> EvalRunReport:
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    traces_by_id: dict[str, EvalTrace] = {}
    cases_by_id: dict[str, EvalCase] = {c.id: c for c in cases}
    results: list[CaseEvalResult] = []
    base = base_url.rstrip("/")

    with httpx.Client(timeout=60.0) as http:
        sessions = {}
        for case in cases:
            sess_id, version = case_session(http, base, headers, dataset_id, case, sessions)

            resp = http.post(
                f"{base}/api/v1/query/stream",
                headers=headers,
                json={
                    "session_id": sess_id,
                    "dataset_id": dataset_id,
                    "question": case.question,
                    "base_plan_version": version,
                    "client_request_id": f"live-{case.id}-{uuid.uuid4().hex[:6]}",
                },
            )
            trace_json = None
            raw_err = None
            if resp.status_code == 200:
                evs = parse_sse_events(resp.text)
                turn_id = next((e["data"].get("turn_id") for e in evs if isinstance(e.get("data"), dict) and e["data"].get("turn_id")), None)
                if turn_id:
                    tr = http.get(f"{base}/api/v1/query/turns/{turn_id}/trace", headers=headers)
                    if tr.status_code == 200:
                        trace_json = tr.json()
            else:
                try:
                    raw_err = resp.json()
                except ValueError:
                    raw_err = {"message": resp.text}

            eval_trace = parse_sse_to_eval_trace(
                case,
                sse_text=resp.text if resp.status_code == 200 else "",
                trace_json=trace_json,
                http_status=resp.status_code,
                raw_error_json=raw_err,
            )
            res = evaluate_case(case, eval_trace, metrics_config)
            record_outcome(case, eval_trace, res, results)
            traces_by_id[case.id] = eval_trace

        ex_resp = http.get(f"{base}/api/v1/datasets/{dataset_id}/sql-examples", headers=headers)
        few_shot_questions = (
            [str(item.get("question") or "") for item in (ex_resp.json().get("items") or [])]
            if ex_resp.status_code == 200
            else []
        )
        leakage_report = check_golden_leakage(suite, few_shot_questions)

    badcase_ids = archive_badcases(
        results=results,
        traces_by_id=traces_by_id,
        cases_by_id=cases_by_id,
        badcases_dir=badcases_dir,
    )
    return _build_report(
        profile=profile_name,
        suite=suite,
        results=results,
        badcase_ids=badcase_ids,
        leakage_report=leakage_report,
    )


def _build_report(
    *,
    profile: str,
    suite: EvalSuite,
    results: list[CaseEvalResult],
    badcase_ids: list[str],
    leakage_report: dict[str, Any],
) -> EvalRunReport:
    n = len(results)
    passed_cnt = sum(1 for r in results if r.passed)
    avg_score = round(sum(r.weighted_score for r in results) / n, 2) if n else 0.0
    avg_dims: dict[str, float] = {}
    for d in ("D1", "D2", "D3", "D4", "D5", "D6"):
        vals = [getattr(r.scores, d) for r in results if r.weights_used.get(d, 0.0) > 0.0]
        avg_dims[d] = round(sum(vals) / len(vals), 2) if vals else 0.0
    durations = sorted(r.total_duration_ms for r in results)
    comp_vals = [r.schema_compression_ratio for r in results if r.sql_strategy is not None or r.schema_compression_ratio > 0]
    strategy_counts: dict[str, int] = {}
    for r in results:
        if r.sql_strategy:
            strategy_counts[r.sql_strategy] = strategy_counts.get(r.sql_strategy, 0) + 1
    breakdown = {}
    for key in sorted({k for r in results for k in [r.intent_type, *r.tags]}):
        group = [r for r in results if key == r.intent_type or key in r.tags]
        hits = sum(r.passed for r in group)
        breakdown[key] = {"passed": hits, "total": len(group), "pass_pct": round(100 * hits / len(group), 2)}
    queries = [r for r in results if r.intent_type == "data_query"]
    repaired = [r for r in queries if r.repairs]
    query_metrics = {}
    if queries:
        valid = [r for r in queries if r.checks["result"] and r.checks.get("previous_turn", True)]
        first = sum(not r.repairs for r in valid)
        recovered = sum(bool(r.repairs) for r in valid)
        query_metrics = {
            "query_count": len(queries),
            "clarified_queries": sum(r.result_status == "WAITING_CLARIFICATION" for r in queries),
            "failed_queries": sum(r.result_status == "FAILED" for r in queries),
            "incorrect_results": sum(r.result_status == "SUCCEEDED" and not r.checks["result"] for r in queries),
            "text_consistency_pct": round(100 * sum(r.checks["conclusion"] and r.checks["grounded"] for r in queries) / len(queries), 2),
            "answer_pass_pct": round(100 * sum(r.passed for r in queries) / len(queries), 2),
            "first_pass_pct": round(100 * first / len(queries), 2),
            "final_pass_pct": round(100 * (first + recovered) / len(queries), 2),
            "repaired_queries": len(repaired), "recovered_queries": recovered,
            "avg_model_calls": round(sum(r.model_calls for r in queries) / len(queries), 2),
        }
    return EvalRunReport(
        evaluation_version="outcomes-v2", breakdown=breakdown, query_metrics=query_metrics,
        profile=profile,
        suite_name=suite.suite_name,
        dataset_source=suite.dataset_source,
        created_at=datetime.now(UTC).isoformat(),
        total_cases=n,
        passed_cases=passed_cnt,
        pass_rate=round((passed_cnt / n) * 100.0, 2) if n else 0.0,
        avg_weighted_score=avg_score,
        avg_dimensions=avg_dims,
        p50_duration_ms=_percentile(durations, 0.50),
        p95_duration_ms=_percentile(durations, 0.95),
        total_fast_tokens=sum(r.fast_tokens for r in results),
        total_strong_tokens=sum(r.strong_tokens for r in results),
        avg_schema_compression_ratio=round(sum(comp_vals) / len(comp_vals), 4) if comp_vals else 0.0,
        strategy_counts=strategy_counts,
        node_failure_counts=summarize_node_failures(results),
        badcase_ids=badcase_ids,
        golden_leakage=leakage_report,
        results=results,
    )


def summary(rep):
    metrics = rep.query_metrics
    items = [f"[{rep.profile}] 通过 {rep.passed_cases}/{rep.total_cases} ({rep.pass_rate}%)"]
    for key, label in [("first_pass_pct", "首次结果"), ("final_pass_pct", "最终结果"),
                       ("answer_pass_pct", "完整回答"), ("text_consistency_pct", "文字一致")]:
        if key in metrics:
            items.append(f"{label} {metrics[key]}%")
    for key, group in rep.breakdown.items():
        if key != "data_query":
            items.append(f"{key} {group['passed']}/{group['total']}")
    items.append(f"P50 {rep.p50_duration_ms}ms")
    return " · ".join(items)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DataPilot outcome evaluation and ablations")
    parser.add_argument("--suite", type=Path, default=DEFAULT_SUITE_PATH, help="Golden suite JSON path")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="Optional diagnostic weights JSON")
    parser.add_argument("--dataset-file", type=Path, default=None, help="Real Excel/CSV dataset file override")
    parser.add_argument("--profile", choices=list(ABLATION_PROFILES.keys()), default="full_v15")
    parser.add_argument("--run-ablations", action="store_true", help="Run all 4 ablation profiles and output report")
    parser.add_argument("--compare", nargs=2, metavar=("OLD_JSON", "NEW_JSON"), help="Compare two evaluation reports")
    parser.add_argument("--markdown-out", type=Path, default=None, help="Markdown output path for --compare")
    parser.add_argument("--base-url", type=str, default=None, help="Live DataPilot API URL")
    parser.add_argument("--token", type=str, default=None, help="Bearer JWT for live server evaluation")
    parser.add_argument("--dataset-id", type=str, default=None, help="Existing Dataset ID for live server mode")
    parser.add_argument("--live-llm", action="store_true", help="Enable live LLM calls (default offline safe mode)")
    parser.add_argument("--llm-judge", action="store_true", help="Use strong LLM tier as D4 judge when --live-llm is set")
    parser.add_argument("--case-id", action="append", help="Choose a case by id, repeat for additional cases")
    parser.add_argument("--local-embeddings", action="store_true", help="Use local retrieval in the in-process evaluation")
    parser.add_argument("--observations", type=Path, help="Save in-process traces including result previews locally")
    parser.add_argument("--limit", type=int, default=None, help="Run a balanced subset of N cases")
    parser.add_argument("--out", type=Path, default=None, help="Single report JSON output path")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="Output directory for ablation suite")
    parser.add_argument("--analysis-mode", choices=["auto", "attribution", "pareto", "quantile"], default="auto",
                        help="Explicit user selection for offline component verification only")
    args = parser.parse_args(argv)
    if args.analysis_mode != "auto" and (args.live_llm or args.base_url or args.run_ablations or not args.case_id):
        parser.error("Explicit analysis requires offline --case-id runs")

    if args.compare:
        old_rep = EvalRunReport.model_validate_json(Path(args.compare[0]).read_text(encoding="utf-8"))
        new_rep = EvalRunReport.model_validate_json(Path(args.compare[1]).read_text(encoding="utf-8"))
        md = render_compare_markdown(old_rep, new_rep)
        if args.markdown_out:
            args.markdown_out.parent.mkdir(parents=True, exist_ok=True)
            args.markdown_out.write_text(md, encoding="utf-8")
        print(md)
        return 0

    suite = EvalSuite.model_validate_json(args.suite.read_text(encoding="utf-8"))
    metrics_config = json.loads(args.config.read_text(encoding="utf-8"))
    selected = set(args.case_id or [])
    if selected - {case.id for case in suite.cases}:
        parser.error("Unknown case id")
    chosen = [c for c in suite.cases if not args.case_id or c.id in selected]
    cases = with_prerequisites(suite, _select_balanced_cases(chosen, args.limit))
    dataset_file = args.dataset_file or (ROOT_DIR / suite.dataset_file)

    if args.base_url:
        if not (args.token and args.dataset_id):
            raise SystemExit("--base-url mode requires --token and --dataset-id")
        rep = _execute_live_server(
            base_url=args.base_url,
            token=args.token,
            dataset_id=args.dataset_id,
            suite=suite,
            cases=cases,
            metrics_config=metrics_config,
            profile_name=args.profile,
            badcases_dir=args.out_dir / "badcases" / args.profile,
        )
        out_path = args.out or (args.out_dir / f"{args.profile}.json")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rep.model_dump_json(indent=2), encoding="utf-8")
        print(summary(rep))
        return 0

    if not dataset_file.exists():
        raise SystemExit(
            f"Dataset file not found: {dataset_file}. "
            "Run scripts/eval/prepare_real_dataset.py after downloading UCI Online Retail, "
            "or pass --dataset-file <your_real_file.xlsx>."
        )

    os.environ.setdefault("SECRET_KEY", "eval-harness-local-key-not-used-in-prod")
    if args.run_ablations:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        reports: list[EvalRunReport] = []
        for pname in CANONICAL_PROFILE_ORDER:
            rep = _execute_inprocess_profile(
                suite=suite,
                cases=cases,
                dataset_file=dataset_file,
                metrics_config=metrics_config,
                profile_cfg=ABLATION_PROFILES[pname],
                live_llm=args.live_llm,
                llm_judge=args.llm_judge,
                badcases_dir=args.out_dir / "badcases" / pname,
                local_embeddings=args.local_embeddings,
            )
            (args.out_dir / f"{pname}.json").write_text(rep.model_dump_json(indent=2), encoding="utf-8")
            reports.append(rep)
            print(summary(rep))
        matrix_md = render_ablation_matrix_markdown(reports)
        compare_md = render_compare_markdown(reports[0], reports[-1])
        (args.out_dir / "ablation_comparison.md").write_text(matrix_md + "\n" + compare_md, encoding="utf-8")
        return 0

    rep = _execute_inprocess_profile(
        suite=suite,
        cases=cases,
        dataset_file=dataset_file,
        metrics_config=metrics_config,
        profile_cfg=ABLATION_PROFILES[args.profile],
        live_llm=args.live_llm,
        llm_judge=args.llm_judge,
        local_embeddings=args.local_embeddings,
        observations=args.observations,
        analysis_mode=args.analysis_mode,
        badcases_dir=args.out_dir / "badcases" / args.profile,
    )
    out_path = args.out or (args.out_dir / f"{rep.profile}.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(rep.model_dump_json(indent=2), encoding="utf-8")
    print(summary(rep))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
