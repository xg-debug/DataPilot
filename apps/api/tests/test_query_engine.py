from __future__ import annotations

import json
import re
import uuid
from datetime import date, timedelta
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import AppError, ErrorCode
from app.main import app
from app.modules.datasets.models import (
    Dataset,
    DatasetVersionRef,
)
from app.modules.identity.mailer import InMemoryMailSender
from app.modules.query.execution.sql_guard import validate_sql_candidate
from app.modules.query.generators.s1_direct import get_llm_client
from app.modules.query.models import QueryAttempt, QueryExecution, QuerySession
from app.modules.query.planner.service import build_planner_context


def _register_and_login(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    email: str,
    password: str = "StrongPass123",
) -> Dict[str, str]:
    reg = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password},
    )
    assert reg.status_code == 202
    match = re.search(r"验证码(?:为)?[：:]\s*(\d{6})", mail_sender.sent[-1].text_body)
    assert match is not None
    code = match.group(1)
    act = client.post("/api/v1/auth/verify-email", json={"email": email, "code": code})
    assert act.status_code == 200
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


def _create_sales_csv_dataset(
    client: TestClient,
    headers: Dict[str, str],
    *,
    num_extra_rows: int = 0,
) -> tuple[str, Dict[str, str], str]:
    today_iso = date.today().isoformat()
    yesterday_iso = (date.today() - timedelta(days=1)).isoformat()
    lines = [
        "channel,region,amount,paid_at,created_at,phone",
        f"App,华东,100,{today_iso} 10:00:00,{today_iso} 09:50:00,13800000001",
        f"App,华南,200,{yesterday_iso} 11:00:00,{yesterday_iso} 10:50:00,13800000002",
        f"Web,华东,150,{today_iso} 12:00:00,{today_iso} 11:50:00,13800000003",
    ]
    for idx in range(num_extra_rows):
        lines.append(
            f"MiniProg,华北,{10 + idx},{today_iso} 13:00:00,{today_iso} 12:50:00,1380000{idx:04d}"
        )
    csv_bytes = ("\n".join(lines) + "\n").encode("utf-8")

    confirm = client.post(
        "/api/v1/datasets/import",
        headers=headers,
        data={"name": f"订单表_{uuid.uuid4().hex[:6]}", "encoding": "UTF-8"},
        files={"file": ("orders.csv", csv_bytes, "text/csv")},
    )
    assert confirm.status_code == 201
    ds_json = confirm.json()
    dataset_id = ds_json["id"]

    tbl = ds_json["tables"][0]
    table_id = tbl["id"]
    field_map = {f["physical_name"]: f["id"] for f in tbl["fields"]}

    # Mark phone as forbidden and others active with Chinese display names
    display_map = {
        "channel": "渠道",
        "region": "地区",
        "amount": "金额",
        "paid_at": "支付时间",
        "created_at": "创建时间",
        "phone": "手机号",
    }
    for phys, fid in field_map.items():
        patch_res = client.patch(
            f"/api/v1/datasets/{dataset_id}/fields/{fid}",
            headers=headers,
            json={
                "display_name": display_map[phys],
                "is_query_allowed": phys != "phone",
                "status": "ACTIVE",
            },
        )
        assert patch_res.status_code == 200

    # Create one ACTIVE metric (充值金额) and one DRAFT metric (活跃利润)
    m1 = client.post(
        f"/api/v1/datasets/{dataset_id}/metrics",
        headers=headers,
        json={
            "name": "充值金额",
            "description": "总充值额",
            "table_id": table_id,
            "aggregation": "SUM",
            "field_id": field_map["amount"],
            "filters": [],
            "status": "ACTIVE",
        },
    )
    assert m1.status_code == 201

    m2 = client.post(
        f"/api/v1/datasets/{dataset_id}/metrics",
        headers=headers,
        json={
            "name": "活跃利润",
            "description": "待审核口径",
            "table_id": table_id,
            "aggregation": "SUM",
            "field_id": field_map["amount"],
            "filters": [],
            "status": "DRAFT",
        },
    )
    assert m2.status_code == 201
    schema_name = tbl.get("physical_schema")
    qualified_table = (
        f'"{schema_name}"."{tbl["physical_name"]}"'
        if schema_name not in (None, "", "main")
        else tbl["physical_name"]
    )
    return dataset_id, field_map, qualified_table


def test_s0_direct_sse_stream_result_and_cross_user_isolation(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    db_session: Session,
) -> None:
    headers_a = _register_and_login(client, mail_sender, "q_user_a@example.com")
    headers_b = _register_and_login(client, mail_sender, "q_user_b@example.com")
    dataset_id, _, _ = _create_sales_csv_dataset(client, headers_a)

    sess_resp = client.post(
        "/api/v1/sessions",
        headers=headers_a,
        json={"dataset_id": dataset_id, "title": "渠道充值分析"},
    )
    assert sess_resp.status_code == 201
    session_id = sess_resp.json()["id"]

    req_id = f"req_{uuid.uuid4().hex}"
    stream_resp = client.post(
        "/api/v1/query/stream",
        headers=headers_a,
        json={
            "session_id": session_id,
            "dataset_id": dataset_id,
            "question": "按渠道统计充值金额",
            "client_request_id": req_id,
        },
    )
    assert stream_resp.status_code == 200
    assert "text/event-stream" in stream_resp.headers["content-type"]

    # Ensure internal strategy tags never leak to user SSE output
    for forbidden_tag in ('"S0"', '"S1"', '"S2"', '"S3"', '"strategy"'):
        assert forbidden_tag not in stream_resp.text

    events = _parse_sse_events(stream_resp.text)
    event_names = [e["event"] for e in events]
    assert "stage" in event_names
    assert "result" in event_names

    result_ev = next(e["data"] for e in events if e["event"] == "result")
    assert result_ev["status"] == "SUCCEEDED"
    assert result_ev["row_count"] == 2
    totals_by_channel = {r["渠道"]: r["充值金额"] for r in result_ev["preview_rows"]}
    assert totals_by_channel["App"] == 300
    assert totals_by_channel["Web"] == 150

    result_id = result_ev["result_id"]
    turn_id = result_ev["turn_id"]

    # Version leases released after query finishes (P-08 / AC-56)
    active_leases = db_session.scalar(
        select(func.count(DatasetVersionRef.id)).where(DatasetVersionRef.released_at.is_(None))
    )
    assert active_leases == 0

    # Read-only result detail, rows pagination & read-only SQL (P-04 / AC-49)
    res_detail = client.get(f"/api/v1/results/{result_id}", headers=headers_a)
    assert res_detail.status_code == 200
    res_rows = client.get(f"/api/v1/results/{result_id}/rows?offset=0&limit=1", headers=headers_a)
    assert res_rows.status_code == 200
    assert len(res_rows.json()["rows"]) == 1
    assert res_rows.json()["total_rows"] == 2

    res_sql = client.get(f"/api/v1/results/{result_id}/sql", headers=headers_a)
    assert res_sql.status_code == 200
    assert res_sql.json()["read_only"] is True
    assert "SELECT" in res_sql.json()["sql_redacted"].upper()
    assert "strategy" not in res_sql.json()

    # Export creates authorized CSV download job in MinIO / storage
    exp_resp = client.post(
        f"/api/v1/results/{result_id}/export",
        headers=headers_a,
        json={"format": "CSV", "scope": "FULL_RESULT", "source_mode": "EXCEL_VERSION"},
    )
    assert exp_resp.status_code == 201
    assert exp_resp.json()["status"] == "SUCCEEDED"
    assert exp_resp.json()["format"] == "CSV"
    assert exp_resp.json()["is_complete_coverage"] is True

    # Cross-user isolation (AC-02)
    assert client.get(f"/api/v1/sessions/{session_id}", headers=headers_b).status_code == 404
    assert client.get(f"/api/v1/results/{result_id}", headers=headers_b).status_code == 404
    assert client.get(f"/api/v1/results/{result_id}/rows", headers=headers_b).status_code == 404
    assert client.get(f"/api/v1/results/{result_id}/sql", headers=headers_b).status_code == 404
    assert client.post(f"/api/v1/query/{turn_id}/cancel", headers=headers_b).status_code == 404


def test_forbidden_fields_and_sql_guard_blocks_dangerous_sql_ac15_ac22_ac23(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    db_session: Session,
) -> None:
    headers = _register_and_login(client, mail_sender, "q_guard@example.com")
    dataset_id, _, phys_table = _create_sales_csv_dataset(client, headers)

    sess_resp = client.post(
        "/api/v1/sessions",
        headers=headers,
        json={"dataset_id": dataset_id, "title": "安全检查"},
    )
    session_id = sess_resp.json()["id"]

    # Governance: asking about forbidden field returns 403 SQL_NOT_ALLOWED (AC-15)
    forbidden_q = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": session_id,
            "dataset_id": dataset_id,
            "question": "列出所有手机号和金额",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert forbidden_q.status_code == 403
    assert forbidden_q.json()["error"]["code"] == "SQL_NOT_ALLOWED"

    # Planner LLM context strictly strips forbidden fields & DRAFT metrics
    ds = db_session.scalar(select(Dataset).where(Dataset.id == uuid.UUID(dataset_id)))
    assert ds is not None
    ctx = build_planner_context(db_session, ds, db_session.get_bind().dialect.name)
    llm_cols = {c["physical_name"] for t in ctx.llm_context_payload["tables"] for c in t["columns"]}
    assert "phone" not in llm_cols
    assert all(m["name"] != "活跃利润" for m in ctx.llm_context_payload["metrics"])

    # Direct SqlGuard AST checks (AC-22 / AC-23)
    for bad_sql in (
        f"DROP TABLE {phys_table}",
        f"SELECT channel FROM {phys_table}; DELETE FROM {phys_table}",
        f"SELECT phone FROM {phys_table}",
        f"SELECT * FROM {phys_table}",  # blocked because table contains forbidden 'phone'
        "SELECT id, email FROM app_user",
        f"SELECT pg_sleep(5), channel FROM {phys_table}",
    ):
        with pytest.raises(AppError) as exc_info:
            validate_sql_candidate(bad_sql, {}, ctx)
        assert exc_info.value.code == ErrorCode.SQL_NOT_ALLOWED

    # Valid read-only SELECT auto-enforces LIMIT when omitted
    guarded = validate_sql_candidate(f"SELECT channel, amount FROM {phys_table}", {}, ctx)
    assert "LIMIT" in guarded.safe_sql.upper()


def test_unconfigured_llm_returns_503_model_unavailable_ac39(
    client: TestClient,
    mail_sender: InMemoryMailSender,
) -> None:
    headers = _register_and_login(client, mail_sender, "q_nomodel@example.com")
    dataset_id, _, _ = _create_sales_csv_dataset(client, headers)
    session_id = client.post(
        "/api/v1/sessions",
        headers=headers,
        json={"dataset_id": dataset_id, "title": "无模型测试"},
    ).json()["id"]

    # Freeform analytical question routes to S1; without LLM_API_BASE returns 503 MODEL_UNAVAILABLE
    resp = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": session_id,
            "dataset_id": dataset_id,
            "question": "计算各渠道充值金额占比及同比变化",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "MODEL_UNAVAILABLE"


def test_s1_repair_loop_bounded_to_max_2_ac24(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    db_session: Session,
) -> None:
    headers = _register_and_login(client, mail_sender, "q_repair@example.com")
    dataset_id, _, phys_table = _create_sales_csv_dataset(client, headers)
    session_id = client.post(
        "/api/v1/sessions",
        headers=headers,
        json={"dataset_id": dataset_id, "title": "SQL修复测试"},
    ).json()["id"]

    class _AlwaysBrokenLLM:
        def __init__(self) -> None:
            self.calls = 0

        def generate_sql_candidate(self, *, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
            self.calls += 1
            return {"sql": f"SELECT non_existent_col FROM {phys_table}", "params": {}}

    broken_llm = _AlwaysBrokenLLM()
    app.dependency_overrides[get_llm_client] = lambda: broken_llm

    resp = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": session_id,
            "dataset_id": dataset_id,
            "question": "计算各渠道充值金额占比",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert resp.status_code == 200
    events = _parse_sse_events(resp.text)
    err_ev = next(e["data"] for e in events if e["event"] == "error")
    assert err_ev["status"] == "FAILED"
    assert broken_llm.calls == 3  # 1 initial + 2 bounded repairs (MAX_SQL_REPAIRS=2)

    exec_count = db_session.scalar(
        select(func.count(QueryExecution.id)).where(
            QueryExecution.attempt_id == uuid.UUID(err_ev["attempt_id"])
        )
    )
    assert exec_count == 3

    # Also verify recovery when repair succeeds on round 1
    class _RecoverOnSecondLLM:
        def __init__(self) -> None:
            self.calls = 0

        def generate_sql_candidate(self, *, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
            self.calls += 1
            if self.calls == 1:
                return {"sql": f"SELECT bad_col FROM {phys_table}", "params": {}}
            return {
                "sql": f"SELECT channel, SUM(amount) AS total FROM {phys_table} GROUP BY channel",
                "params": {},
            }

    recover_llm = _RecoverOnSecondLLM()
    app.dependency_overrides[get_llm_client] = lambda: recover_llm
    resp2 = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": session_id,
            "dataset_id": dataset_id,
            "question": "计算各渠道充值金额占比",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert resp2.status_code == 200
    events2 = _parse_sse_events(resp2.text)
    res2 = next(e["data"] for e in events2 if e["event"] == "result")
    assert res2["status"] == "SUCCEEDED"
    assert recover_llm.calls == 2


def test_clarification_ambiguous_time_temporary_metric_and_followup_ac14_ac18_ac20(
    client: TestClient,
    mail_sender: InMemoryMailSender,
) -> None:
    headers = _register_and_login(client, mail_sender, "q_clarify@example.com")
    dataset_id, field_map, _ = _create_sales_csv_dataset(client, headers)
    session_id = client.post(
        "/api/v1/sessions",
        headers=headers,
        json={"dataset_id": dataset_id, "title": "追问澄清会话"},
    ).json()["id"]

    # 1. Ambiguous time clarification (table has paid_at and created_at) -> AC-18
    q1 = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": session_id,
            "dataset_id": dataset_id,
            "question": "最近7天按渠道统计充值金额",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert q1.status_code == 200
    ev1 = _parse_sse_events(q1.text)
    clar_ev = next(e["data"] for e in ev1 if e["event"] == "clarification")
    assert clar_ev["clarification_type"] == "AMBIGUOUS_TIME"
    turn_id = clar_ev["turn_id"]
    clar_id = clar_ev["clarification_id"]

    # Clarify selecting paid_at -> resumes & completes
    c1 = client.post(
        f"/api/v1/query/{turn_id}/clarify",
        headers=headers,
        json={
            "clarification_id": clar_id,
            "answer": "支付时间",
            "selection": {"time_field_id": field_map["paid_at"]},
            "base_plan_version": 1,
            "idempotency_key": f"clar_{uuid.uuid4().hex}",
        },
    )
    assert c1.status_code == 200
    res1 = next(e["data"] for e in _parse_sse_events(c1.text) if e["event"] == "result")
    assert res1["status"] == "SUCCEEDED"
    assert res1["row_count"] == 2

    # 2. Follow-up question inherits metric (充值金额) & adds filter (地区为华东) -> AC-20
    q2 = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": session_id,
            "dataset_id": dataset_id,
            "question": "只看地区为华东",
            "base_plan_version": res1["plan_version"],
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert q2.status_code == 200
    res2 = next(e["data"] for e in _parse_sse_events(q2.text) if e["event"] == "result")
    assert res2["status"] == "SUCCEEDED"
    assert res2["plan_version"] == res1["plan_version"] + 1
    by_ch = {r["渠道"]: r["充值金额"] for r in res2["preview_rows"]}
    assert by_ch == {"App": 100, "Web": 150}

    # 3. Unconfirmed DRAFT metric (活跃利润) triggers clarification; confirm temporary metric -> AC-14
    q3 = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": session_id,
            "dataset_id": dataset_id,
            "question": "按渠道统计活跃利润",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    clar3 = next(e["data"] for e in _parse_sse_events(q3.text) if e["event"] == "clarification")
    assert clar3["clarification_type"] == "UNCONFIGURED_METRIC"

    c3 = client.post(
        f"/api/v1/query/{clar3['turn_id']}/clarify",
        headers=headers,
        json={
            "clarification_id": clar3["clarification_id"],
            "answer": "使用临时统计口径继续查询",
            "selection": clar3["options"][0]["payload"],
            "base_plan_version": 1,
            "idempotency_key": f"clar_{uuid.uuid4().hex}",
        },
    )
    res3 = next(e["data"] for e in _parse_sse_events(c3.text) if e["event"] == "result")
    assert res3["status"] == "SUCCEEDED"
    assert res3["is_temporary_metric"] is True


def test_zero_row_succeeded_and_large_result_object_storage_pagination_ac25(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    monkeypatch,
) -> None:
    headers = _register_and_login(client, mail_sender, "q_rows@example.com")
    dataset_id, _, _ = _create_sales_csv_dataset(client, headers, num_extra_rows=10)
    session_id = client.post(
        "/api/v1/sessions",
        headers=headers,
        json={"dataset_id": dataset_id, "title": "零行与大结果测试"},
    ).json()["id"]

    # Zero-row filter still returns SUCCEEDED (AC-25)
    zero_resp = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": session_id,
            "dataset_id": dataset_id,
            "question": "按地区统计渠道为不存在渠道 的充值金额",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert zero_resp.status_code == 200
    zero_res = next(e["data"] for e in _parse_sse_events(zero_resp.text) if e["event"] == "result")
    assert zero_res["status"] == "SUCCEEDED"
    assert zero_res["row_count"] == 0
    assert zero_res["preview_rows"] == []

    # Shrink preview limit temporarily to force large-result spill into ObjectStorage (MinIO / InMemory)
    settings = get_settings()
    monkeypatch.setattr(settings, "result_initial_rows", 3)
    big_resp = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": session_id,
            "dataset_id": dataset_id,
            "question": "查看全部订单前20条",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert big_resp.status_code == 200
    big_res = next(e["data"] for e in _parse_sse_events(big_resp.text) if e["event"] == "result")
    assert big_res["row_count"] == 13
    assert len(big_res["preview_rows"]) == 3

    page2 = client.get(
        f"/api/v1/results/{big_res['result_id']}/rows?offset=5&limit=5",
        headers=headers,
    )
    assert page2.status_code == 200
    assert page2.json()["total_rows"] == 13
    assert len(page2.json()["rows"]) == 5


def test_concurrency_409_same_session_429_user_quota_and_cancel_ac21_ac47_ac48(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    db_session: Session,
) -> None:
    headers = _register_and_login(client, mail_sender, "q_conc@example.com")
    dataset_id, _, _ = _create_sales_csv_dataset(client, headers)

    s1_id = client.post(
        "/api/v1/sessions", headers=headers, json={"dataset_id": dataset_id, "title": "S1"}
    ).json()["id"]
    s2_id = client.post(
        "/api/v1/sessions", headers=headers, json={"dataset_id": dataset_id, "title": "S2"}
    ).json()["id"]
    s3_id = client.post(
        "/api/v1/sessions", headers=headers, json={"dataset_id": dataset_id, "title": "S3"}
    ).json()["id"]

    sess1 = db_session.scalar(select(QuerySession).where(QuerySession.id == uuid.UUID(s1_id)))
    assert sess1 is not None

    # Inject active RUNNING turn+attempt in S1 to test atomic 409 conflict deterministically
    from app.modules.query.models import QueryTurn

    t1 = QueryTurn(
        session_id=uuid.UUID(s1_id),
        owner_id=sess1.owner_id,
        dataset_id=uuid.UUID(dataset_id),
        question="执行中的查询",
        status="RUNNING",
    )
    db_session.add(t1)
    db_session.flush()
    a1 = QueryAttempt(
        turn_id=t1.id,
        session_id=uuid.UUID(s1_id),
        owner_id=sess1.owner_id,
        attempt_no=1,
        status="RUNNING",
    )
    db_session.add(a1)
    db_session.commit()

    # Same-session submission -> 409 SESSION_QUERY_IN_PROGRESS (AC-48)
    conflict_resp = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": s1_id,
            "dataset_id": dataset_id,
            "question": "按渠道统计充值金额",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert conflict_resp.status_code == 409
    assert conflict_resp.json()["error"]["code"] == "SESSION_QUERY_IN_PROGRESS"

    # Second concurrent active attempt in S2 -> total 2 active == MAX_ACTIVE_QUERY_PER_USER
    t2 = QueryTurn(
        session_id=uuid.UUID(s2_id),
        owner_id=sess1.owner_id,
        dataset_id=uuid.UUID(dataset_id),
        question="执行中的第二个查询",
        status="RUNNING",
    )
    db_session.add(t2)
    db_session.flush()
    a2 = QueryAttempt(
        turn_id=t2.id,
        session_id=uuid.UUID(s2_id),
        owner_id=sess1.owner_id,
        attempt_no=1,
        status="RUNNING",
    )
    db_session.add(a2)
    db_session.commit()

    # Third session S3 exceeds MAX_ACTIVE_QUERY_PER_USER=2 -> 429 RESOURCE_LIMIT_EXCEEDED (AC-47)
    limit_resp = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": s3_id,
            "dataset_id": dataset_id,
            "question": "按渠道统计充值金额",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert limit_resp.status_code == 429
    assert limit_resp.json()["error"]["code"] == "RESOURCE_LIMIT_EXCEEDED"

    # Cancel t1 -> frees slot and marks CANCELLED (AC-21)
    cancel_resp = client.post(f"/api/v1/query/{t1.id}/cancel", headers=headers)
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "CANCELLED"

    # Now S3 succeeds
    ok_resp = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": s3_id,
            "dataset_id": dataset_id,
            "question": "按渠道统计充值金额",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert ok_resp.status_code == 200
    assert next(e["data"] for e in _parse_sse_events(ok_resp.text) if e["event"] == "result")["status"] == "SUCCEEDED"


def test_mysql_readonly_query_execution_with_mock_runner(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    mysql_inspector,
    mysql_query_runner,
    db_session: Session,
) -> None:
    headers = _register_and_login(client, mail_sender, "q_mysql@example.com")
    from app.modules.datasets.mysql_inspector import IntrospectedColumn, IntrospectedTable

    mysql_inspector.register_database(
        "sales",
        [
            IntrospectedTable(
                schema_name="sales",
                physical_name="orders",
                object_type="TABLE",
                row_estimate=1000,
                columns=[
                    IntrospectedColumn("channel", "varchar(32)", False),
                    IntrospectedColumn("amount", "decimal(10,2)", False),
                ],
            )
        ],
    )
    ds_create = client.post(
        "/api/v1/datasources",
        headers=headers,
        json={
            "name": "只读业务库",
            "host": "93.184.216.34",
            "port": 3306,
            "database": "sales",
            "username": "ro_user",
            "password": "ro_password",
        },
    )
    assert ds_create.status_code == 201
    datasource_id = ds_create.json()["id"]

    dataset_resp = client.post(
        "/api/v1/datasets",
        headers=headers,
        json={
            "name": "MySQL订单库",
            "kind": "MYSQL",
            "datasource_id": datasource_id,
            "selected_tables": ["orders"],
        },
    )
    assert dataset_resp.status_code == 201
    dataset_id = dataset_resp.json()["id"]

    detail = client.get(f"/api/v1/datasets/{dataset_id}", headers=headers).json()
    tbl = detail["tables"][0]
    field_map = {f["physical_name"]: f["id"] for f in tbl["fields"]}
    for phys, label in (("channel", "渠道"), ("amount", "金额")):
        p = client.patch(
            f"/api/v1/datasets/{dataset_id}/fields/{field_map[phys]}",
            headers=headers,
            json={"display_name": label, "status": "ACTIVE"},
        )
        assert p.status_code == 200
    client.post(
        f"/api/v1/datasets/{dataset_id}/metrics",
        headers=headers,
        json={
            "name": "充值金额",
            "table_id": tbl["id"],
            "aggregation": "SUM",
            "field_id": field_map["amount"],
            "status": "ACTIVE",
        },
    )

    sess_id = client.post(
        "/api/v1/sessions",
        headers=headers,
        json={"dataset_id": dataset_id, "title": "MySQL分析"},
    ).json()["id"]

    mysql_query_runner.next_columns = ["渠道", "充值金额"]
    mysql_query_runner.next_rows = [{"渠道": "App", "充值金额": 999}]

    q = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": sess_id,
            "dataset_id": dataset_id,
            "question": "按渠道统计充值金额",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert q.status_code == 200
    res = next(e["data"] for e in _parse_sse_events(q.text) if e["event"] == "result")
    assert res["status"] == "SUCCEEDED"
    assert res["preview_rows"] == [{"渠道": "App", "充值金额": 999}]
    assert len(mysql_query_runner.calls) == 1
    assert "SELECT" in mysql_query_runner.calls[0]["sql_text"].upper()
