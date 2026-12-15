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


def test_answer_routing_history_and_evidence(client, mail_sender, monkeypatch):
    from app.modules.query.answers import summarize

    headers = _register_and_login(client, mail_sender, "answers@example.com")
    ds, fields, _ = _create_sales_csv_dataset(client, headers)
    sid = client.post("/api/v1/sessions", headers=headers, json={"dataset_id": ds}).json()["id"]
    intro_response = {"action": "answer", "text": "交易数据"}
    choices = iter([intro_response, {"action": "answer", "tool": "quality"},
                    {"action": "answer", "tool": "definition"},
                    {"action": "answer", "text": "可以比较渠道结构。", "suggestions": ["按渠道统计充值金额"]},
                    {"action": "query", "tool": "compile"}, intro_response])

    class Model:
        def complete_json(self, *, user_prompt, **kwargs):
            assert "手机号" not in user_prompt and "活跃利润" not in user_prompt
            if "trusted_schema" in user_prompt:
                return {"parsed": next(choices)}
            return {"parsed": {}}

    monkeypatch.setitem(app.dependency_overrides, get_llm_client, Model)

    def no_retrieval(*args, **kwargs):
        pytest.fail("Unexpected hybrid search")

    monkeypatch.setattr("app.modules.query.streaming.service.hybrid_retrieve", no_retrieval)

    def ask(q, rid=None):
        resp = client.post("/api/v1/query/stream", headers=headers, json={
            "session_id": sid, "dataset_id": ds, "question": q,
            "client_request_id": rid or uuid.uuid4().hex,
        })
        assert resp.status_code == 200, resp.text
        return next(e["data"] for e in _parse_sse_events(resp.text)
                    if e["event"] in {"answer", "result"})

    q = "这些数据是哪个方面的？"
    rid = uuid.uuid4().hex
    intro = ask(q, rid)
    assert intro == ask(q, rid)
    assert "result_id" not in intro and intro["answer"]["kind"] == "overview"
    assert "交易" in intro["answer"]["text"] and "手机号" not in str(intro)
    feedback = client.post(f"/api/v1/query/{intro['turn_id']}/feedback", headers=headers,
                           json={"feedback_type": "accurate"})
    assert feedback.status_code == 201 and feedback.json()["execution_id"] is None
    assert "缺失" in ask("检查数据质量")["answer"]["text"]
    assert ask("渠道是什么意思？")["answer"]["kind"] == "definition"
    assert ask("可以做什么分析？")["answer"]["suggestions"]
    result = ask("按渠道统计充值金额")
    assert "App" in result["answer"]["text"] and "300" in result["answer"]["text"]
    assert "66.7%" in result["answer"]["text"]
    ask(q)
    class Suggestions:
        def complete_json(self, *, user_prompt, **kwargs):
            assert "App" not in user_prompt and "手机号" not in user_prompt
            if "trusted_schema" in user_prompt:
                assert json.loads(user_prompt)["context"]["previous"]["questions"] == ["按渠道统计充值金额"]
                assert json.loads(user_prompt)["context"]["previous"]["metrics"] == ["充值金额"]
                return {"parsed": {"action": "analyze"}}
            assert json.loads(user_prompt)["evidence"][0]["largest_share_in_result"] == 0.6667
            return {"parsed": {"check": "不同地区是否也呈现类似的渠道差异？"}}

    monkeypatch.setitem(app.dependency_overrides, get_llm_client, Suggestions)
    interpretation = ask("刚才的结果说明了什么？")["answer"]
    assert interpretation["source_turn_id"] == result["turn_id"]
    assert "不同地区" in interpretation["text"]
    history = f"/api/v1/sessions/{sid}"
    turns = client.get(history, headers=headers).json()["turns"]
    assert turns[0]["answer"] == intro["answer"] and turns[0]["result"] is None
    client.patch(f"/api/v1/datasets/{ds}/fields/{fields['channel']}", headers=headers,
                 json={"is_query_allowed": False})
    assert client.get(history, headers=headers).json()["turns"][0]["answer"]["kind"] == "stale"
    assert "离群" in summarize([{"x": n} for n in [1, 2, 3, 4, 100]],
                            [{"name": "x", "type": "number"}], False)


def test_trade_overview_metadata_only(client, mail_sender, monkeypatch):
    headers = _register_and_login(client, mail_sender, "trade-overview@example.com")
    class Model:
        def complete_json(self, *, user_prompt, **kwargs):
            if "trusted_schema" in user_prompt:
                return {"parsed": {"action": "answer", "text": "推测是母婴商品交易数据，包含类目编码。"}}
            raise TimeoutError

    monkeypatch.setitem(app.dependency_overrides, get_llm_client, Model)
    ds = client.post(
        "/api/v1/datasets/import", headers=headers,
        data={"name": "(sample)sam_tianchi_mum_baby_trade_history", "encoding": "UTF-8"},
        files={"file": ("trade.csv", b"user_id,auction_id,cat_id,cat1,property\n1,2,3,4,privatevalue", "text/csv")},
    ).json()["id"]
    sid = client.post("/api/v1/sessions", headers=headers, json={"dataset_id": ds}).json()["id"]
    resp = client.post("/api/v1/query/stream", headers=headers, json={
        "dataset_id": ds, "session_id": sid, "question": "这些数据是哪个方面的？",
        "client_request_id": uuid.uuid4().hex,
    })
    assert "母婴商品交易" in resp.text and "类目编码" in resp.text
    assert "privatevalue" not in resp.text and "event: result" not in resp.text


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

def test_model_selected_exploration(client, mail_sender, monkeypatch):
    headers = _register_and_login(client, mail_sender, "modelinsight@example.com")
    ds, _, _ = _create_sales_csv_dataset(client, headers, num_extra_rows=220)
    sid = client.post("/api/v1/sessions", headers=headers, json={"dataset_id": ds}).json()["id"]
    choices = iter(["渠道", "手机号", "地区"])

    class Model:
        def complete_json(self, *, user_prompt, tier, **kwargs):
            payload = json.loads(user_prompt)
            assert "手机号" not in user_prompt and "MiniProg" not in user_prompt
            if "trusted_schema" in payload:
                return {"parsed": {"action": "query", "tool": "distribution", "group_by": next(choices)}}
            if payload["dimensions"] == ["渠道"] and not payload["additional"]:
                return {"parsed": {"next_group": "地区"}}
            if payload["dimensions"] == ["渠道"]:
                assert payload["additional"][0]["groups"] == 3
                assert "地区" not in payload["available_groups"]
            assert payload["evidence"][0]["groups"] <= 3
            return {"parsed": {"interpretation": "记录集中在少数分组，不能据此判断销售额。"}}

    monkeypatch.setitem(app.dependency_overrides, get_llm_client, Model)

    def ask(q):
        resp = client.post("/api/v1/query/stream", headers=headers, json={
            "session_id": sid, "dataset_id": ds, "question": q,
            "client_request_id": uuid.uuid4().hex,
        })
        assert resp.status_code == 200, resp.text
        return next(e["data"] for e in _parse_sse_events(resp.text) if e["event"] in {"answer", "result"})

    result = ask("从里面的数据可以看出什么？")
    assert result["answer"]["kind"] == "insight"
    assert result["row_count"] == 3
    assert "223 条" in result["answer"]["text"] and "MiniProg" in result["answer"]["text"]
    assert "记录集中" in result["answer"]["text"] and "按 地区" in result["answer"]["text"]
    invalid = ask("这些数据是哪个方面的？")
    assert invalid["answer"]["kind"] == "clarify" and "result_id" not in invalid
    assert ask("这些数据是哪个方面的？")["answer"]["dimensions"] == ["地区"]


def test_compact_date_and_discrete_counts():
    from app.modules.query.answers import summarize
    from app.modules.query.execution.result_processor import infer_column_schema

    rows = [{"day": 20150203, "buy_mount": n} for n in [1] * 174 + [2] * 25 + [16]]
    schema = infer_column_schema(["day", "buy_mount"], rows)
    assert schema[0]["type"] == "date"
    text = summarize(rows, schema, True)
    assert "离群" not in text and "day最高" not in text
    assert infer_column_schema(["day"], [{"day": 20150230}])[0]["type"] == "number"


def test_chat_probe_then_repair_wrong_grain(client, mail_sender, monkeypatch):
    headers = _register_and_login(client, mail_sender, "chatprobe@example.com")
    ds, fields, table = _create_sales_csv_dataset(client, headers)
    sid = client.post("/api/v1/sessions", headers=headers, json={"dataset_id": ds}).json()["id"]
    calls = []

    class Model:
        def complete_json(self, *, user_prompt, **kwargs):
            data = json.loads(user_prompt)
            assert "手机号" not in user_prompt and "App" not in user_prompt
            calls.append("decision")
            if "profile" not in data:
                return {"parsed": {"action": "query", "probe_field_id": fields["channel"]}}
            assert data["profile"] == {"field_id": fields["channel"], "non_null": 3, "distinct": 2}
            # Executable, but omits the requested grouping.
            return {"parsed": {"action": "query", "expected_shape": "grouped",
                               "sql": f"SELECT SUM(amount) FROM {table}"}}

        def generate_sql_candidate(self, *, user_prompt, **kwargs):
            calls.append("repair")
            data = json.loads(user_prompt)
            assert "分组" in data["repair_instruction"]["error_feedback"]
            assert data["evidence_notes"][0]["tool"] == "get_table_schema"
            assert "手机号" not in user_prompt
            return {"sql": f"SELECT channel, SUM(amount) AS total FROM {table} GROUP BY channel"}

    monkeypatch.setitem(app.dependency_overrides, get_llm_client, Model)
    resp = client.post("/api/v1/query/stream", headers=headers, json={
        "session_id": sid, "dataset_id": ds, "question": "按渠道统计充值金额",
        "client_request_id": uuid.uuid4().hex,
    })
    assert resp.status_code == 200, resp.text
    events = _parse_sse_events(resp.text)
    result = next(e["data"] for e in events if e["event"] == "result")
    assert {r["channel"]: r["total"] for r in result["preview_rows"]} == {"App": 300, "Web": 150}
    assert calls == ["decision", "decision", "repair"]
    trace = next(e["data"] for e in events if e["event"] == "trace.summary")
    assert trace["retrieved_evidence"]["repair_batches"] == 2
    assert "SELECT" not in json.dumps(trace["intent"])

    class Forbidden:
        def complete_json(self, **kwargs):
            return {"parsed": {"action": "query", "probe_field_id": fields["phone"]}}

    monkeypatch.setitem(app.dependency_overrides, get_llm_client, Forbidden)
    denied = client.post("/api/v1/query/stream", headers=headers, json={
        "session_id": sid, "dataset_id": ds, "question": "继续分析",
        "client_request_id": uuid.uuid4().hex,
    })
    assert "event: answer" in denied.text and "event: result" not in denied.text
    assert fields["phone"] not in denied.text


def test_chat_sql_contracts():
    from types import SimpleNamespace

    from app.modules.query.execution.sql_guard import validate_sql_candidate

    fields = {key: {"physical_name": name, "table_id": tid} for key, name, tid in (
        ("a", "category_id", "1"), ("b", "id", "2"), ("c", "amount", "1"), ("d", "state", "1"),
    )}
    ctx = SimpleNamespace(
        tables_by_id={tid: SimpleNamespace(id=tid, physical_name=name, physical_schema="main")
                      for tid, name in [("1", "sales"), ("2", "categories")]},
        allowed_fields_by_id=fields, forbidden_fields=[],
        allowed_fields_by_table={tid: [f for f in fields.values() if f["table_id"] == tid] for tid in ["1","2"]},
        metrics_by_id={},
        relations_by_id={"r": {"left_table_id":"1","right_table_id":"2",
                                "join_keys":[{"left_field_id":"a","right_field_id":"b"}]}},
        rules=[{"table_id":"1","filter_spec":[{"field_id":"d","op":"eq","value":"paid"}]}],
    )
    sql = "SELECT SUM(s.amount) FROM sales s JOIN categories c ON s.category_id=c.id WHERE s.state=:state"
    for dialect in ("sqlite","mysql","postgresql"):
        ctx.dialect = dialect
        validate_sql_candidate(sql, {"state":"paid"}, ctx, model_query=True)
        for broken in (sql.replace("s.category_id", "s.amount"), sql.split(" WHERE")[0],
                       sql.replace("sales s","other.sales s"), sql.replace(":state",":missing"),
                       sql.replace(":state","'cancelled'")):
            with pytest.raises(AppError):
                validate_sql_candidate(broken, {"state":"paid"}, ctx, model_query=True)


def test_calculation_answer_and_evidence(client, mail_sender, monkeypatch):
    headers = _register_and_login(client, mail_sender, "sharecalc@example.com")
    ds, _, _ = _create_sales_csv_dataset(client, headers)
    sid = client.post("/api/v1/sessions", headers=headers, json={"dataset_id": ds}).json()["id"]

    class Model:
        def complete_json(self, **kwargs):
            return {"parsed": {"action": "query", "tool": "calculate", "calculation": {
                "operation": "share", "metric": "充值金额", "dimension": "channel", "focus": "App"
            }}}

    monkeypatch.setitem(app.dependency_overrides, get_llm_client, Model)
    resp = client.post("/api/v1/query/stream", headers=headers, json={
        "session_id": sid, "dataset_id": ds, "question": "查看渠道为 App 的充值金额占比（输出列 portion）",
        "client_request_id": uuid.uuid4().hex,
    })
    events = _parse_sse_events(resp.text)
    result = next(e["data"] for e in events if e["event"] == "result")
    answer = result["answer"]
    assert "portion" in result["preview_rows"][0]
    assert "66.67%" in answer["text"] and "300" in answer["text"]
    facts = {f["label"]: f["value"] for f in answer["evidence"]["facts"]}
    assert facts["计算后查看"] == "App" and "全部组" in facts["计算方式"]
    assert facts["分组"] == "渠道" and not answer["evidence"]["truncated"]


def test_live_steps_auto_statistics_and_followups(client, mail_sender, monkeypatch):
    headers = _register_and_login(client, mail_sender, "streamsteps@example.com")
    ds, _, table = _create_sales_csv_dataset(client, headers)
    sid = client.post("/api/v1/sessions", headers=headers, json={"dataset_id": ds}).json()["id"]
    calls = []

    class Model:
        def complete_json(self, *, user_prompt, **kwargs):
            data = json.loads(user_prompt)
            calls.append(data)
            if "trusted_schema" not in data:
                assert data["metric"] == "充值金额" and data["group_by"] == "channel"
                assert "手机号" not in user_prompt and "SELECT" not in user_prompt
                return {"parsed": {"statistic": "quantile", "scope_matches": True}}
            question = data["question"]
            if question == "介绍一下":
                return {"parsed": {"action": "answer", "text": "这是按渠道和地区记录的充值数据。可分析充值金额。"}}
            if question == "按渠道统计充值金额的中位数":
                return {"parsed": {"action": "query", "sql":
                    f"SELECT channel, total FROM (SELECT channel, SUM(amount) AS total FROM {table} GROUP BY channel) t"}}
            if question == "只看地区为华东":
                assert data["context"]["previous"]["operation"] == "quantile"
                return {"parsed": {"action": "query", "tool": "statistics", "statistic": "quantile",
                                   "inherit_previous": True}}
            if question == "改看集中度":
                prior = data["context"]["previous"]
                assert prior["filter_fields"] == ["region"] and prior["dimensions"] == ["channel"]
                return {"parsed": {"action": "query", "statistic": "pareto", "inherit_previous": True}}
            if question == "口径冲突":
                return {"parsed": {"action": "query", "tool": "statistics", "statistic": "quantile",
                                   "metric_hints": ["未生效指标"], "group_by": "channel"}}
            return {"parsed": {"action": "query", "statistic": "quantile",
                               "group_by": "channel", "metric_hints": ["充值金额"]}}

    monkeypatch.setitem(app.dependency_overrides, get_llm_client, Model)

    def ask(q, fails=False):
        res = client.post("/api/v1/query/stream", headers=headers, json={
            "session_id": sid, "dataset_id": ds, "question": q, "live_updates": True,
            "client_request_id": uuid.uuid4().hex,
        })
        assert res.status_code == 200 and res.headers["x-accel-buffering"] == "no"
        events = _parse_sse_events(res.text)
        assert events[0]["event"] == "stage"
        chunks = [e["data"]["text"] for e in events if e["event"] == "answer.delta"]
        if fails:
            assert events[-1]["event"] == "error" and not chunks
            return
        final = next(e["data"] for e in events if e["event"] in {"answer", "result"})
        assert "".join(chunks) == final["answer"]["text"]
        assert all("SELECT" not in text for text in chunks)
        return final

    assert ask("介绍一下")["answer"]["kind"] == "overview"
    assert "225" in ask("按渠道统计充值金额的中位数")["answer"]["text"]
    assert "125" in ask("只看地区为华东")["answer"]["text"]
    assert "60.0%" in ask("改看集中度")["answer"]["text"]
    ask("口径冲突", fails=True)
    assert "225" in ask("重新统计所有渠道")["answer"]["text"]
    assert len(calls) == 7


def test_live_stage_precedes_model_and_cancellation_releases_session(
    client, mail_sender, concurrency_manager, monkeypatch
):
    from starlette.responses import StreamingResponse

    headers = _register_and_login(client, mail_sender, "early-stage@example.com")
    ds, _, _ = _create_sales_csv_dataset(client, headers)
    sid = client.post("/api/v1/sessions", headers=headers, json={"dataset_id": ds}).json()["id"]
    sent = []
    stream_response = StreamingResponse.stream_response

    async def record_send(self, send):
        async def capture(message):
            await send(message)
            if message.get("body", b"").startswith(b"event: stage"):
                sent.append(_parse_sse_events(message["body"].decode())[0]["data"]["turn_id"])
        await stream_response(self, capture)

    class Model:
        def complete_json(self, **kwargs):
            if sent:
                concurrency_manager.mark_cancelled(uuid.UUID(sent[-1]))
            return {"parsed": {"action": "answer", "text": "不应发送这条回答"}}

    monkeypatch.setattr(StreamingResponse, "stream_response", record_send)
    monkeypatch.setitem(app.dependency_overrides, get_llm_client, Model)
    for _ in range(2):
        resp = client.post("/api/v1/query/stream", headers=headers, json={
            "session_id": sid, "dataset_id": ds, "question": "介绍数据",
            "live_updates": True, "client_request_id": uuid.uuid4().hex,
        })
        assert resp.status_code == 200
        events = _parse_sse_events(resp.text)
        assert events[-1]["event"] == "cancelled" and "不应发送" not in resp.text
    assert len(set(sent)) == 2


def test_scope_clarification_action(client, mail_sender, monkeypatch):
    headers = _register_and_login(client, mail_sender, "tablescope@example.com")
    ds, _, _ = _create_sales_csv_dataset(client, headers)
    sid = client.post("/api/v1/sessions", headers=headers, json={"dataset_id": ds}).json()["id"]
    table = client.get(f"/api/v1/datasets/{ds}", headers=headers).json()["tables"][0]

    class Model:
        def complete_json(self, *, user_prompt, **kwargs):
            schema = json.loads(user_prompt)["trusted_schema"]
            assert [t["id"] for t in schema["tables"]] == [table["id"]]
            return {"parsed": {"action": "clarify", "needs_tables": True, "missing_concepts": ["用户等级", "tier"], "text": "请补充用户表。"}}

    monkeypatch.setitem(app.dependency_overrides, get_llm_client, Model)
    response = client.post("/api/v1/query/stream", headers=headers, json={
        "session_id": sid, "dataset_id": ds, "question": "按用户等级统计",
        "client_request_id": uuid.uuid4().hex, "live_updates": True, "table_ids": [table["id"]],
    })
    events = _parse_sse_events(response.text)
    assert next(e["data"] for e in events if e["event"] == "answer")["answer"]["needs_tables"]
    history = client.get(f"/api/v1/sessions/{sid}", headers=headers).json()
    assert history["turns"][-1]["answer"]["needs_tables"]
    assert history["turns"][-1]["answer"]["missing_concepts"] == ["用户等级", "tier"]


def test_freeform_answer_focuses_unique_aliased_group():
    from types import SimpleNamespace

    from app.modules.query.answers import result_answer

    rows = [{"customer_level": k, "gmv": v} for k, v in [("VIP", 50), ("CORE", 25), ("STANDARD", 10)]]
    data = {"preview_rows": rows, "row_count": 3, "schema": [
        {"name": "customer_level", "type": "text"}, {"name": "gmv", "type": "number"},
    ]}

    def ask(question, limit=200):
        return result_answer(
            SimpleNamespace(schema_revision=1, semantic_revision=1),
            SimpleNamespace(plan=SimpleNamespace(dimensions=[])), data, limit, False, question=question,
        )["text"]

    assert ask("CORE 客户贡献了多少？") == "CORE 的gmv为 25。"
    assert "最高" in ask("比较 CORE 和 VIP")
    assert "可能不完整" in ask("CORE", 3)
    rows[0]["customer_level"] = "CORE"
    assert "最高" in ask("CORE")
