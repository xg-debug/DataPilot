from __future__ import annotations

import io
import json
import re
import uuid
from datetime import date, timedelta
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError, ErrorCode
from app.main import app
from app.modules.datasets.models import Dataset
from app.modules.identity.mailer import InMemoryMailSender
from app.modules.query.evidence.few_shot import retrieve_few_shot_examples
from app.modules.query.evidence.react_tools import BoundedReActAgent
from app.modules.query.execution.sql_guard import validate_sql_candidate
from app.modules.query.generators.s0_compiler import S0Compiler
from app.modules.query.generators.s1_direct import get_llm_client
from app.modules.query.generators.s3_divide_conquer import validate_subtask_dag
from app.modules.query.models import QueryAttempt, QueryExecution
from app.modules.query.planner.service import build_planner_context
from app.modules.query.routing.router import choose_strategy
from app.modules.query.schemas import (
    MetricRef,
    ResolvedQueryPlan,
    SubtaskDAG,
    SubtaskNode,
)
from app.modules.semantics.models import SqlExample


def _register_and_login(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    email: str,
    password: str = "StrongPass123",
) -> Dict[str, str]:
    reg = client.post("/api/v1/auth/register", json={"email": email, "password": password})
    assert reg.status_code == 202
    match = re.search(r"验证码(?:为)?[：:]\s*(\d{6})", mail_sender.sent[-1].text_body)
    assert match is not None
    code = match.group(1)
    ver = client.post("/api/v1/auth/verify-email", json={"email": email, "code": code})
    assert ver.status_code == 200
    login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200
    client.cookies.clear()
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def _parse_sse_events(body_text: str) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    for block in body_text.strip().split("\n\n"):
        if not block.strip():
            continue
        ev_name = "message"
        data_lines: List[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                ev_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            events.append({"event": ev_name, "data": json.loads("\n".join(data_lines))})
    return events


def _qualify_tbl(tbl_dict: Dict[str, Any]) -> str:
    schema_name = tbl_dict.get("physical_schema")
    if schema_name not in (None, "", "main"):
        return f'"{schema_name}"."{tbl_dict["physical_name"]}"'
    return str(tbl_dict["physical_name"])


def _import_multisheet_sales_dataset(
    client: TestClient,
    headers: Dict[str, str],
    *,
    create_relation: bool = True,
    cardinality: str = "N:1",
) -> Dict[str, Any]:
    today_iso = date.today().isoformat()
    yesterday_iso = (date.today() - timedelta(days=1)).isoformat()

    wb = Workbook()
    ws_orders = wb.active
    ws_orders.title = "Orders"
    ws_orders.append(["order_id", "channel_id", "region", "amount", "paid_at", "customer_phone"])
    ws_orders.append([1, 10, "华东", 100, f"{today_iso} 10:00:00", "13800000001"])
    ws_orders.append([2, 10, "华南", 200, f"{yesterday_iso} 11:00:00", "13800000002"])
    ws_orders.append([3, 20, "华东", 150, f"{today_iso} 12:00:00", "13800000003"])

    ws_channels = wb.create_sheet("Channels")
    ws_channels.append(["channel_id", "channel_name", "tier"])
    ws_channels.append([10, "App", "Core"])
    ws_channels.append([20, "Web", "Standard"])

    buf = io.BytesIO()
    wb.save(buf)
    wb.close()

    resp = client.post(
        "/api/v1/datasets/import",
        headers=headers,
        data={"name": f"多表销售分析_{uuid.uuid4().hex[:6]}"},
        files={"file": ("sales_multi.xlsx", buf.getvalue(), "application/octet-stream")},
    )
    assert resp.status_code == 201
    ds = resp.json()
    ds_id = ds["id"]
    orders_tbl = next(t for t in ds["tables"] if t["logical_name"] == "orders")
    channels_tbl = next(t for t in ds["tables"] if t["logical_name"] == "channels")

    orders_fields = {f["physical_name"]: f["id"] for f in orders_tbl["fields"]}
    channels_fields = {f["physical_name"]: f["id"] for f in channels_tbl["fields"]}

    for phys, label in (
        ("order_id", "订单ID"),
        ("channel_id", "渠道ID"),
        ("region", "地区"),
        ("amount", "金额"),
        ("paid_at", "支付时间"),
        ("customer_phone", "手机号"),
    ):
        p = client.patch(
            f"/api/v1/datasets/{ds_id}/fields/{orders_fields[phys]}",
            headers=headers,
            json={
                "display_name": label,
                "is_query_allowed": phys != "customer_phone",
                "status": "ACTIVE",
            },
        )
        assert p.status_code == 200

    for phys, label in (
        ("channel_id", "渠道主键"),
        ("channel_name", "渠道"),
        ("tier", "渠道等级"),
    ):
        p = client.patch(
            f"/api/v1/datasets/{ds_id}/fields/{channels_fields[phys]}",
            headers=headers,
            json={"display_name": label, "is_query_allowed": True, "status": "ACTIVE"},
        )
        assert p.status_code == 200

    metric_resp = client.post(
        f"/api/v1/datasets/{ds_id}/metrics",
        headers=headers,
        json={
            "name": "充值金额",
            "table_id": orders_tbl["id"],
            "aggregation": "SUM",
            "field_id": orders_fields["amount"],
            "default_time_field_id": orders_fields["paid_at"],
            "status": "ACTIVE",
        },
    )
    assert metric_resp.status_code == 201
    metric_id = metric_resp.json()["id"]

    rel_id = None
    if create_relation:
        rel_resp = client.post(
            f"/api/v1/datasets/{ds_id}/relations",
            headers=headers,
            json={
                "left_table_id": orders_tbl["id"],
                "right_table_id": channels_tbl["id"],
                "join_keys": [
                    {
                        "left_field_id": orders_fields["channel_id"],
                        "right_field_id": channels_fields["channel_id"],
                    }
                ],
                "cardinality": cardinality,
                "status": "ACTIVE",
            },
        )
        assert rel_resp.status_code == 201
        rel_id = rel_resp.json()["id"]

    return {
        "dataset_id": ds_id,
        "orders_tbl": orders_tbl,
        "channels_tbl": channels_tbl,
        "orders_fields": orders_fields,
        "channels_fields": channels_fields,
        "metric_id": metric_id,
        "relation_id": rel_id,
    }


def test_s2_plan_first_join_window_fanout_and_unapproved_join_guard_p4_01(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    db_session: Session,
) -> None:
    headers = _register_and_login(client, mail_sender, "p4_s2@example.com")
    meta = _import_multisheet_sales_dataset(client, headers, create_relation=True, cardinality="N:1")
    ds_id = meta["dataset_id"]
    q_orders = _qualify_tbl(meta["orders_tbl"])
    q_channels = _qualify_tbl(meta["channels_tbl"])

    sess_id = client.post(
        "/api/v1/sessions",
        headers=headers,
        json={"dataset_id": ds_id, "title": "S2关联与窗口排名"},
    ).json()["id"]

    # 1. Window + JOIN query uses the shared SQL path & persists construction_plan artifact
    captured_prompts: List[Dict[str, Any]] = []

    class _S2WindowLLM:
        def generate_sql_candidate(self, *, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
            captured_prompts.append(json.loads(user_prompt))
            return {
                "construction_plan": {
                    "summary": "JOIN 渠道维表并使用窗口函数计算渠道充值排名",
                    "join_path": [meta["orders_tbl"]["physical_name"], meta["channels_tbl"]["physical_name"]],
                    "uses_cte": True,
                    "uses_window": True,
                    "output_grain": "channel_name",
                    "steps": [
                        {
                            "step_id": "s1",
                            "kind": "join",
                            "description": "关联订单表与渠道表",
                            "target_tables": ["orders", "channels"],
                        },
                        {
                            "step_id": "s2",
                            "kind": "aggregate",
                            "description": "按渠道汇总金额",
                        },
                        {
                            "step_id": "s3",
                            "kind": "window",
                            "description": "计算金额降序排名",
                        },
                    ],
                },
                "sql": (
                    f"WITH ch_agg AS ("
                    f"  SELECT c.channel_name AS ch, SUM(o.amount) AS total_amt "
                    f"  FROM {q_orders} o "
                    f"  JOIN {q_channels} c ON o.channel_id = c.channel_id "
                    f"  GROUP BY c.channel_name"
                    f") "
                    f"SELECT ch, total_amt, RANK() OVER (ORDER BY total_amt DESC) AS rnk "
                    f"FROM ch_agg ORDER BY total_amt DESC"
                ),
                "params": {},
            }

    app.dependency_overrides[get_llm_client] = lambda: _S2WindowLLM()

    resp = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": sess_id,
            "dataset_id": ds_id,
            "question": "按渠道统计充值金额窗口排名",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert resp.status_code == 200
    for leaked in ('"S2"', '"S1"', '"S0"', '"S3"', '"strategy"', '"construction_plan"'):
        assert leaked not in resp.text

    ev = next(e["data"] for e in _parse_sse_events(resp.text) if e["event"] == "result")
    assert ev["status"] == "SUCCEEDED"
    assert ev["row_count"] == 2
    assert ev["preview_rows"][0]["ch"] == "App"
    assert ev["preview_rows"][0]["total_amt"] == 300
    assert ev["preview_rows"][0]["rnk"] == 1

    # Verify internal audit recorded SQL and construction_plan
    exec_row = db_session.scalar(
        select(QueryExecution).where(QueryExecution.attempt_id == uuid.UUID(ev["attempt_id"]))
    )
    assert exec_row is not None
    assert exec_row.strategy == "S1"
    assert exec_row.strategy_artifact_json is not None
    assert exec_row.strategy_artifact_json["construction_plan"]["uses_window"] is True

    # 2. Verify S0Compiler rejects 1:N fanout risk on SUM metric & router escalates to S2
    meta_fanout = _import_multisheet_sales_dataset(
        client, headers, create_relation=True, cardinality="1:N"
    )
    ds_fanout = db_session.scalar(
        select(Dataset).where(Dataset.id == uuid.UUID(meta_fanout["dataset_id"]))
    )
    assert ds_fanout is not None
    fanout_ctx = build_planner_context(db_session, ds_fanout, db_session.get_bind().dialect.name)
    fanout_plan = ResolvedQueryPlan(
        plan_version=1,
        dataset_id=meta_fanout["dataset_id"],
        execution_domain_id="domain_excel",
        query_type="aggregation",
        base_table_id=meta_fanout["orders_tbl"]["id"],
        metric_refs=[MetricRef(metric_id=meta_fanout["metric_id"], alias="充值金额")],
        join_relation_ids=[meta_fanout["relation_id"]],
        schema_revision=1,
        semantic_revision=1,
    )
    assert S0Compiler.supports(fanout_plan, fanout_ctx) is False
    assert choose_strategy(fanout_plan, s0_supported=False, question="按渠道统计", context=fanout_ctx) == "S2"

    # 3. Verify SqlGuard blocks unapproved cross-table JOIN (403 SQL_NOT_ALLOWED) & RecoveryPolicy hard-stops
    meta_no_rel = _import_multisheet_sales_dataset(client, headers, create_relation=False)
    ds_no_rel = db_session.scalar(
        select(Dataset).where(Dataset.id == uuid.UUID(meta_no_rel["dataset_id"]))
    )
    assert ds_no_rel is not None
    no_rel_ctx = build_planner_context(db_session, ds_no_rel, db_session.get_bind().dialect.name)
    q_o2 = _qualify_tbl(meta_no_rel["orders_tbl"])
    q_c2 = _qualify_tbl(meta_no_rel["channels_tbl"])

    with pytest.raises(AppError) as join_exc:
        validate_sql_candidate(
            f"SELECT o.amount, c.channel_name FROM {q_o2} o JOIN {q_c2} c ON o.channel_id = c.channel_id",
            {},
            no_rel_ctx,
        )
    assert join_exc.value.code == ErrorCode.SQL_NOT_ALLOWED
    assert join_exc.value.status_code == 403


def test_s3_divide_and_conquer_dag_and_cte_synthesis_p4_02(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    db_session: Session,
) -> None:
    # Unit-verify SubtaskDAG acyclic validator rejects cycles and missing dependencies
    valid_dag = SubtaskDAG(
        summary="两期对比",
        final_grain="region",
        nodes=[
            SubtaskNode(subtask_id="t1", description="本期", depends_on=[], cte_name="cur_period"),
            SubtaskNode(subtask_id="t2", description="对比", depends_on=["t1"], cte_name="final_cmp"),
        ],
    )
    assert validate_subtask_dag(valid_dag) == ["t1", "t2"]

    cyclic_dag = SubtaskDAG(
        summary="循环依赖",
        nodes=[
            SubtaskNode(subtask_id="t1", description="A", depends_on=["t2"]),
            SubtaskNode(subtask_id="t2", description="B", depends_on=["t1"]),
        ],
    )
    with pytest.raises(AppError) as cyc_exc:
        validate_subtask_dag(cyclic_dag)
    assert cyc_exc.value.code == ErrorCode.SQL_GENERATION_FAILED

    # End-to-end legacy DAG response through SSE
    headers = _register_and_login(client, mail_sender, "p4_s3@example.com")
    meta = _import_multisheet_sales_dataset(client, headers)
    ds_id = meta["dataset_id"]
    q_orders = _qualify_tbl(meta["orders_tbl"])
    sess_id = client.post(
        "/api/v1/sessions",
        headers=headers,
        json={"dataset_id": ds_id, "title": "S3分治对比"},
    ).json()["id"]

    class _S3DagLLM:
        def generate_sql_candidate(self, *, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
            return {
                "subtask_dag": {
                    "summary": "拆解地区汇总与整体均值对比子任务并合成单条 CTE SQL",
                    "final_grain": "region",
                    "combination_strategy": "cte_pipeline",
                    "nodes": [
                        {
                            "subtask_id": "t1",
                            "description": "按地区汇总充值金额",
                            "depends_on": [],
                            "output_grain": "region",
                            "cte_name": "reg_amt",
                        },
                        {
                            "subtask_id": "t2",
                            "description": "计算整体平均充值金额并输出对比",
                            "depends_on": ["t1"],
                            "output_grain": "region",
                        },
                    ],
                },
                "sql": (
                    f"WITH reg_amt AS ("
                    f"  SELECT region, SUM(amount) AS region_total FROM {q_orders} GROUP BY region"
                    f") "
                    f"SELECT region, region_total FROM reg_amt ORDER BY region_total DESC"
                ),
                "params": {},
            }

    app.dependency_overrides[get_llm_client] = lambda: _S3DagLLM()
    resp = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": sess_id,
            "dataset_id": ds_id,
            "question": "各地区充值金额环比对比分析",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert resp.status_code == 200
    assert '"S3"' not in resp.text
    assert '"subtask_dag"' not in resp.text

    ev = next(e["data"] for e in _parse_sse_events(resp.text) if e["event"] == "result")
    assert ev["status"] == "SUCCEEDED"
    assert ev["row_count"] == 2

    exec_row = db_session.scalar(
        select(QueryExecution).where(QueryExecution.attempt_id == uuid.UUID(ev["attempt_id"]))
    )
    assert exec_row is not None
    assert exec_row.strategy == "S1"
    assert exec_row.strategy_artifact_json is not None
    assert len(exec_row.strategy_artifact_json["subtask_dag"]["nodes"]) == 2


def test_few_shot_curation_gate_bounded_react_and_recovery_policy_p4_03(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    mysql_query_runner,
    db_session: Session,
) -> None:
    headers = _register_and_login(client, mail_sender, "p4_react@example.com")
    meta = _import_multisheet_sales_dataset(client, headers)
    ds_id = meta["dataset_id"]
    q_orders = _qualify_tbl(meta["orders_tbl"])

    ds = db_session.scalar(select(Dataset).where(Dataset.id == uuid.UUID(ds_id)))
    assert ds is not None
    dialect_str = db_session.get_bind().dialect.name
    sql_ex_dialect = "mysql" if dialect_str == "mysql" else "postgresql"

    # Insert 1 ACTIVE confirmed, 1 DRAFT, 1 NEEDS_REVALIDATION, and 1 ACTIVE unconfirmed example
    ex_good = SqlExample(
        dataset_id=ds.id,
        question="按地区统计充值金额占比",
        sql_text=f"SELECT region, SUM(amount) AS total FROM {q_orders} GROUP BY region",
        dialect=sql_ex_dialect,
        status="ACTIVE",
        human_confirmed=True,
    )
    ex_draft = SqlExample(
        dataset_id=ds.id,
        question="按地区统计充值金额草稿",
        sql_text="SELECT bad_draft FROM orders",
        dialect=sql_ex_dialect,
        status="DRAFT",
        human_confirmed=False,
    )
    ex_reval = SqlExample(
        dataset_id=ds.id,
        question="受影响示例",
        sql_text="SELECT stale FROM orders",
        dialect=sql_ex_dialect,
        status="NEEDS_REVALIDATION",
        human_confirmed=True,
    )
    ex_unconfirmed = SqlExample(
        dataset_id=ds.id,
        question="已处理未确认错题",
        sql_text="SELECT wrong FROM orders",
        dialect=sql_ex_dialect,
        status="ACTIVE",
        human_confirmed=False,
    )
    db_session.add_all([ex_good, ex_draft, ex_reval, ex_unconfirmed])
    db_session.commit()

    # AC-36 / AC-55: Few-shot retrieves ONLY ACTIVE + human_confirmed=True
    examples = retrieve_few_shot_examples(
        db_session, dataset_id=ds.id, dialect=dialect_str, question="按地区统计充值金额占比"
    )
    assert len(examples) == 1
    assert examples[0]["id"] == str(ex_good.id)

    # Direct BoundedReActAgent governance & batch cap checks
    ctx = build_planner_context(db_session, ds, dialect_str)
    agent = BoundedReActAgent(ctx, max_batches=2)

    # Forbidden column blocked in get_column_profile (403 SQL_NOT_ALLOWED)
    with pytest.raises(AppError) as fb_exc:
        agent.get_column_profile(
            meta["orders_tbl"]["id"],
            "customer_phone",
            db=db_session,
            attempt_id=uuid.uuid4(),
            mysql_runner=mysql_query_runner,
        )
    assert fb_exc.value.status_code == 403
    assert fb_exc.value.code == ErrorCode.SQL_NOT_ALLOWED

    # Batch 1 & Batch 2 allowed; Batch 3 hits max_react_tool_batches cap (429 RESOURCE_LIMIT_EXCEEDED)
    b1 = agent.collect_evidence_batch(
        [
            {"tool": "get_table_schema", "table": meta["orders_tbl"]["id"]},
            {
                "tool": "get_column_profile",
                "table": meta["orders_tbl"]["id"],
                "column": "region",
            },
        ],
        db=db_session,
        attempt_id=uuid.uuid4(),
        mysql_runner=mysql_query_runner,
    )
    assert "customer_phone" not in {c["physical_name"] for c in b1[0]["result"]["columns"]}
    assert set(b1[1]["result"]["sample_values"]) == {"华东", "华南"}

    agent.collect_evidence_batch(
        [{"tool": "get_relation_info", "table": meta["orders_tbl"]["id"]}],
        db=db_session,
        attempt_id=uuid.uuid4(),
        mysql_runner=mysql_query_runner,
    )
    with pytest.raises(AppError) as cap_exc:
        agent.collect_evidence_batch(
            [{"tool": "get_metric_definition", "metric": "*"}],
            db=db_session,
            attempt_id=uuid.uuid4(),
            mysql_runner=mysql_query_runner,
        )
    assert cap_exc.value.code == ErrorCode.RESOURCE_LIMIT_EXCEEDED

    # RecoveryPolicy + ReAct integration in stream: broken column once -> ReAct collects evidence -> repaired SQL succeeds
    sess_id = client.post(
        "/api/v1/sessions",
        headers=headers,
        json={"dataset_id": ds_id, "title": "ReAct修复与治理硬拦截"},
    ).json()["id"]

    class _ReActRecoverLLM:
        def __init__(self) -> None:
            self.calls: List[Dict[str, Any]] = []

        def generate_sql_candidate(self, *, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
            payload = json.loads(user_prompt)
            self.calls.append(payload)
            if len(self.calls) == 1:
                return {"sql": f"SELECT wrong_col FROM {q_orders}", "params": {}}
            return {"sql": f"SELECT region, SUM(amount) AS amt FROM {q_orders} GROUP BY region", "params": {}}

    recover_llm = _ReActRecoverLLM()
    app.dependency_overrides[get_llm_client] = lambda: recover_llm
    ok_resp = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": sess_id,
            "dataset_id": ds_id,
            "question": "计算各地区充值金额占比",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert ok_resp.status_code == 200
    ok_ev = next(e["data"] for e in _parse_sse_events(ok_resp.text) if e["event"] == "result")
    assert ok_ev["status"] == "SUCCEEDED"
    assert len(recover_llm.calls) == 2
    assert len(recover_llm.calls[0]["few_shot_examples"]) == 1
    assert recover_llm.calls[0]["few_shot_examples"][0]["id"] == str(ex_good.id)
    assert len(recover_llm.calls[1].get("evidence_notes", [])) >= 1

    # Hard stop without retries when LLM tries to access forbidden column (403 SQL_NOT_ALLOWED)
    class _ForbiddenSqlLLM:
        def __init__(self) -> None:
            self.calls = 0

        def generate_sql_candidate(self, *, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
            self.calls += 1
            return {"sql": f"SELECT customer_phone FROM {q_orders}", "params": {}}

    forbid_llm = _ForbiddenSqlLLM()
    app.dependency_overrides[get_llm_client] = lambda: forbid_llm
    bad_resp = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": sess_id,
            "dataset_id": ds_id,
            "question": "分析各渠道客户特征占比",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert bad_resp.status_code == 200
    bad_ev = next(e["data"] for e in _parse_sse_events(bad_resp.text) if e["event"] == "error")
    assert bad_ev["error_code"] == ErrorCode.SQL_NOT_ALLOWED
    assert forbid_llm.calls == 1  # Zero retry bypass on 403 governance violation


def test_ac19_value_followup_plan_patch_and_ac20_history_p4_04(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    db_session: Session,
) -> None:
    headers = _register_and_login(client, mail_sender, "p4_patch@example.com")
    meta = _import_multisheet_sales_dataset(client, headers)
    ds_id = meta["dataset_id"]

    sess_id = client.post(
        "/api/v1/sessions",
        headers=headers,
        json={"dataset_id": ds_id, "title": "多轮PlanPatch与AC19"},
    ).json()["id"]

    # Turn 1 (AC-19 baseline): "最近30天按地区统计充值金额" (metric has default_time_field_id=paid_at)
    q1 = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": sess_id,
            "dataset_id": ds_id,
            "question": "最近30天按地区统计充值金额",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert q1.status_code == 200
    r1 = next(e["data"] for e in _parse_sse_events(q1.text) if e["event"] == "result")
    assert r1["status"] == "SUCCEEDED"
    assert {row["地区"]: row["充值金额"] for row in r1["preview_rows"]} == {"华东": 250, "华南": 200}

    # Turn 2 (AC-19 value-only follow-up): "只看华东" (without specifying field name '地区'!)
    q2 = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": sess_id,
            "dataset_id": ds_id,
            "question": "只看华东",
            "base_plan_version": r1["plan_version"],
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert q2.status_code == 200
    r2 = next(e["data"] for e in _parse_sse_events(q2.text) if e["event"] == "result")
    assert r2["status"] == "SUCCEEDED"
    assert r2["plan_version"] == r1["plan_version"] + 1
    assert {row["地区"]: row["充值金额"] for row in r2["preview_rows"]} == {"华东": 250}

    # Turn 3: Explicit PlanPatch updates ONLY time_range + removes region filter -> restores 华南
    q3 = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": sess_id,
            "dataset_id": ds_id,
            "question": "修改时间范围为今天并取消地区筛选",
            "base_plan_version": r2["plan_version"],
            "client_request_id": f"req_{uuid.uuid4().hex}",
            "plan_patch": {
                "base_plan_version": r2["plan_version"],
                "operations": [
                    {"op": "replace_time_range", "value": {"expression": "today"}},
                    {"op": "remove_filter", "target_id": meta["orders_fields"]["region"]},
                ],
            },
        },
    )
    assert q3.status_code == 200
    r3 = next(e["data"] for e in _parse_sse_events(q3.text) if e["event"] == "result")
    assert r3["status"] == "SUCCEEDED"
    assert r3["plan_version"] == r2["plan_version"] + 1
    # Only today's orders remain (order 1 & 3, both 华东 = 250)
    assert {row["地区"]: row["充值金额"] for row in r3["preview_rows"]} == {"华东": 250}

    # Optimistic lock: stale PlanPatch base_plan_version returns 409 CONFLICT
    stale = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": sess_id,
            "dataset_id": ds_id,
            "question": "旧版本并发修改",
            "client_request_id": f"req_{uuid.uuid4().hex}",
            "plan_patch": {
                "base_plan_version": 1,
                "operations": [{"op": "replace_limit", "value": 5}],
            },
        },
    )
    assert stale.status_code == 409

    # Governance: PlanPatch targeting forbidden field returns 403 SQL_NOT_ALLOWED
    forbid_patch = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": sess_id,
            "dataset_id": ds_id,
            "question": "新增手机号维度",
            "client_request_id": f"req_{uuid.uuid4().hex}",
            "plan_patch": {
                "base_plan_version": r3["plan_version"],
                "operations": [{"op": "add_dimension", "target_id": meta["orders_fields"]["customer_phone"]}],
            },
        },
    )
    assert forbid_patch.status_code == 403
    assert forbid_patch.json()["error"]["code"] == ErrorCode.SQL_NOT_ALLOWED

    # AC-20: Old results & immutable QueryPlanVersion snapshots preserved independently
    old_res1 = client.get(f"/api/v1/results/{r1['result_id']}", headers=headers)
    assert old_res1.status_code == 200
    assert {row["地区"]: row["充值金额"] for row in old_res1.json()["preview_rows"]} == {
        "华东": 250,
        "华南": 200,
    }

    plans_t1 = client.get(
        f"/api/v1/sessions/{sess_id}/turns/{r1['turn_id']}/plans",
        headers=headers,
    )
    assert plans_t1.status_code == 200
    assert len(plans_t1.json()["items"]) == 1
    assert plans_t1.json()["items"][0]["plan"]["time_range"]["expression"] == "last_30_days"

    # Make sure no leaked RUNNING attempts remain
    running = db_session.scalars(
        select(QueryAttempt).where(QueryAttempt.status == "RUNNING")
    ).all()
    assert running == []
