from __future__ import annotations

import io
import json
import re
import uuid
from typing import Any, Dict, List

from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.main import app
from app.modules.datasets.models import Dataset, DatasetTable
from app.modules.datasets.schema_diff import (
    SchemaFieldSpec,
    SchemaTableSpec,
    apply_schema_sync_and_invalidate,
)
from app.modules.identity.mailer import InMemoryMailSender
from app.modules.query.chat.service import ChatService, Decision, specialist
from app.modules.query.evidence.few_shot import retrieve_few_shot_examples
from app.modules.query.generators.s1_direct import get_llm_client
from app.modules.query.retrieval.embeddings import LocalHashEmbeddingClient
from app.modules.query.retrieval.hybrid_search import hybrid_retrieve, sync_dataset_embeddings
from app.modules.semantics.models import SemanticEmbedding, SemanticRule, SqlExample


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
    ver = client.post("/api/v1/auth/verify-email", json={"email": email, "code": match.group(1)})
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


def _import_multisheet_sales(client: TestClient, headers: Dict[str, str], name: str = "电商分析集") -> Dict[str, Any]:
    wb = Workbook()
    ws_orders = wb.active
    ws_orders.title = "Orders"
    ws_orders.append(["order_id", "channel", "order_status", "amount", "secret_token"])
    ws_orders.append([1, "App", "PAID", 500, "tok_1"])
    ws_orders.append([2, "App", "CANCELLED", 999, "tok_2"])
    ws_orders.append([3, "Web", "PAID", 300, "tok_3"])

    ws_products = wb.create_sheet("Products")
    ws_products.append(["product_id", "category", "unit_price"])
    ws_products.append([101, "3C", 1999])

    ws_traffic = wb.create_sheet("Traffic")
    ws_traffic.append(["visit_date", "traffic_source", "uv"])
    ws_traffic.append(["2026-12-01", "App", 1200])

    buf = io.BytesIO()
    wb.save(buf)
    wb.close()

    resp = client.post(
        "/api/v1/datasets/import",
        headers=headers,
        data={"name": name},
        files={"file": ("sales.xlsx", buf.getvalue(), "application/octet-stream")},
    )
    assert resp.status_code == 201
    return resp.json()


def test_chat_decision_and_neutral_fallback_ac59() -> None:
    from types import SimpleNamespace

    from app.modules.query.agents.harness import ExecutionHarness

    class Broken:
        def complete_json(self, **kwargs):
            raise TimeoutError

    class Model:
        def complete_json(self, **kwargs):
            return {"parsed": {"action": "query", "tool": "attribution", "metric_hints": ["GMV"]},
                    "usage": {"tier": "strong", "prompt_tokens": 120}}

    ctx = SimpleNamespace(allowed_fields_by_id={}, llm_context_payload={"tables":[]})
    harness = ExecutionHarness()
    for client in (Model(), Broken(), None):
        packet, _, _ = ChatService(ctx, client, harness, None).decide(
            "昨天 GMV 为什么跌了？", None, None, None, db=None, attempt_id=None, mysql_runner=None)
        if isinstance(client, Model):
            assert packet.intent_type == "attribution" and not packet.used_fallback
            assert specialist(packet) == "AnalysisAgent"
            assert harness.model_tier_usage["strong"]["prompt_tokens"] == 120
        else:
            assert packet.used_fallback and packet.confidence == 0
            assert specialist(packet) == "QueryAgent"


def test_tiered_model_trace_and_owner_isolation_ac60(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    db_session: Session,
) -> None:
    headers_a = _register_and_login(client, mail_sender, "v15_trace_a@example.com")
    headers_b = _register_and_login(client, mail_sender, "v15_trace_b@example.com")
    ds = _import_multisheet_sales(client, headers_a)
    ds_id = ds["id"]
    orders_tbl = next(t for t in ds["tables"] if "Orders" in t["display_name"])
    phys_tbl = orders_tbl["physical_name"]
    if orders_tbl["physical_schema"] and db_session.get_bind().dialect.name == "postgresql":
        phys_tbl = f"{orders_tbl['physical_schema']}.{phys_tbl}"

    sess_id = client.post(
        "/api/v1/sessions",
        headers=headers_a,
        json={"dataset_id": ds_id, "title": "分层模型测试"},
    ).json()["id"]

    class _TieredMockLLM:
        def complete_json(self, *, system_prompt, user_prompt, tier):
            assert tier == "strong"
            return {
                "parsed": {"action": "query", "expected_shape": "grouped",
                           "sql": f"SELECT channel, SUM(amount) AS total_amount FROM {phys_tbl} GROUP BY channel"},
                "usage": {"tier": tier, "model": "qwen-plus", "prompt_tokens": 310,
                          "completion_tokens": 45, "duration_ms": 64},
            }

    app.dependency_overrides[get_llm_client] = lambda: _TieredMockLLM()
    try:
        resp = client.post(
            "/api/v1/query/stream",
            headers=headers_a,
            json={
                "session_id": sess_id,
                "dataset_id": ds_id,
                "question": "同比看看各渠道消费表现",
                "client_request_id": f"req_{uuid.uuid4().hex}",
            },
        )
    finally:
        app.dependency_overrides.pop(get_llm_client, None)

    assert resp.status_code == 200
    events = _parse_sse_events(resp.text)
    ev_names = [e["event"] for e in events]
    assert "intent.resolved" in ev_names
    assert "agent.routed" in ev_names
    assert "result" in ev_names
    assert "trace.summary" in ev_names

    result_ev = next(e["data"] for e in events if e["event"] == "result")
    turn_id = result_ev["turn_id"]

    trace_resp = client.get(f"/api/v1/query/turns/{turn_id}/trace", headers=headers_a)
    assert trace_resp.status_code == 200
    trace = trace_resp.json()
    assert trace["routed_agent"] == "QueryAgent"
    assert trace["model_tier_usage"]["fast"]["calls"] == 0
    assert trace["model_tier_usage"]["strong"]["model"] == "qwen-plus"
    assert trace["model_tier_usage"]["strong"]["calls"] == 1
    assert trace["retrieved_evidence"]["total_tables"] == 3
    assert set(trace["node_statuses"].keys()) == {
        "intent",
        "retrieval",
        "plan",
        "sql_guard",
        "execution",
        "attribution",
        "synthesis",
    }
    assert trace["node_statuses"]["execution"]["status"] == "SUCCEEDED"

    # Cross-user trace isolation -> 404
    leak_resp = client.get(f"/api/v1/query/turns/{turn_id}/trace", headers=headers_b)
    assert leak_resp.status_code == 404


def test_hybrid_rrf_retrieval_schema_pruning_and_isolation_ac61(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    db_session: Session,
) -> None:
    headers_a = _register_and_login(client, mail_sender, "v15_rrf_a@example.com")
    headers_b = _register_and_login(client, mail_sender, "v15_rrf_b@example.com")
    ds_a = _import_multisheet_sales(client, headers_a, name="A数据集")
    ds_b = _import_multisheet_sales(client, headers_b, name="B数据集")
    ds_a_id = ds_a["id"]
    ds_a_uuid = uuid.UUID(ds_a_id)
    ds_a_row = db_session.scalar(select(Dataset).where(Dataset.id == ds_a_uuid))
    assert ds_a_row is not None

    orders_tbl = next(t for t in ds_a["tables"] if "Orders" in t["display_name"])
    products_tbl = next(t for t in ds_a["tables"] if "Products" in t["display_name"])
    ord_fields = {f["physical_name"]: f for f in orders_tbl["fields"]}

    # Mark secret_token forbidden so it must never enter embeddings
    client.patch(
        f"/api/v1/datasets/{ds_a_id}/fields/{ord_fields['secret_token']['id']}",
        headers=headers_a,
        json={"is_query_allowed": False},
    )

    # Create a DRAFT metric (must not be retrieved) and an ACTIVE metric (must be retrieved)
    draft_m = client.post(
        f"/api/v1/datasets/{ds_a_id}/metrics",
        headers=headers_a,
        json={
            "name": "草稿利润率",
            "description": "未确认指标",
            "table_id": orders_tbl["id"],
            "aggregation": "SUM",
            "field_id": ord_fields["amount"]["id"],
            "status": "DRAFT",
        },
    )
    assert draft_m.status_code == 201
    active_m = client.post(
        f"/api/v1/datasets/{ds_a_id}/metrics",
        headers=headers_a,
        json={
            "name": "成交总额",
            "description": "所有订单支付金额汇总",
            "table_id": orders_tbl["id"],
            "aggregation": "SUM",
            "field_id": ord_fields["amount"]["id"],
            "status": "ACTIVE",
        },
    )
    assert active_m.status_code == 201

    local_emb = LocalHashEmbeddingClient(dimensions=128)
    sync_summary = sync_dataset_embeddings(
        db_session,
        owner_id=ds_a_row.owner_id,
        dataset_id=ds_a_uuid,
        embedding_client=local_emb,
    )
    db_session.commit()
    assert sync_summary["indexed"] >= 5

    sync_resp = client.post(f"/api/v1/datasets/{ds_a_id}/semantics/sync-embeddings", headers=headers_a)
    assert sync_resp.status_code == 200

    # Ensure forbidden field is NOT indexed in SemanticEmbedding
    indexed_targets = db_session.scalars(
        select(SemanticEmbedding.target_id).where(SemanticEmbedding.dataset_id == ds_a_uuid)
    ).all()
    assert ord_fields["secret_token"]["id"] not in indexed_targets
    assert draft_m.json()["id"] not in indexed_targets

    # Retrieve with top_k_tables=1 -> should prune from 3 tables down to 1 (Orders)
    res = hybrid_retrieve(
        db_session,
        owner_id=ds_a_row.owner_id,
        dataset_id=ds_a_uuid,
        question="统计订单支付成交总额",
        dialect="postgresql",
        top_k_tables=1,
        embedding_client=local_emb,
    )
    assert res["total_tables"] == 3
    assert res["selected_tables_count"] == 1
    assert res["schema_compression_ratio"] > 0.5
    assert orders_tbl["id"] in res["selected_table_ids"]
    assert active_m.json()["id"] in res["matched_metric_ids"]
    assert draft_m.json()["id"] not in res["matched_metric_ids"]

    # Querying B's dataset with A's owner_id must return zero B items; and Products query ranks Products
    ds_b_row = db_session.scalar(select(Dataset).where(Dataset.id == uuid.UUID(ds_b["id"])))
    assert ds_b_row is not None
    sync_dataset_embeddings(
        db_session, owner_id=ds_b_row.owner_id, dataset_id=ds_b_row.id, embedding_client=local_emb
    )
    db_session.commit()

    prod_res = hybrid_retrieve(
        db_session,
        owner_id=ds_a_row.owner_id,
        dataset_id=ds_a_uuid,
        question="商品类目单价 category unit_price",
        dialect="postgresql",
        top_k_tables=1,
        embedding_client=local_emb,
    )
    assert products_tbl["id"] in prod_res["selected_table_ids"]


def test_semantic_rule_crud_injection_and_revalidation_ac62(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    db_session: Session,
) -> None:
    headers = _register_and_login(client, mail_sender, "v15_rule@example.com")
    ds = _import_multisheet_sales(client, headers)
    ds_id = ds["id"]
    orders_tbl = next(t for t in ds["tables"] if "Orders" in t["display_name"])
    ord_fields = {f["physical_name"]: f for f in orders_tbl["fields"]}

    # Activate metric "订单金额"
    metric_resp = client.post(
        f"/api/v1/datasets/{ds_id}/metrics",
        headers=headers,
        json={
            "name": "订单金额",
            "description": "订单金额",
            "table_id": orders_tbl["id"],
            "aggregation": "SUM",
            "field_id": ord_fields["amount"]["id"],
            "status": "ACTIVE",
        },
    )
    assert metric_resp.status_code == 201

    # 1. Create a DRAFT rule first -> must NOT filter out CANCELLED row (999)
    rule_resp = client.post(
        f"/api/v1/datasets/{ds_id}/rules",
        headers=headers,
        json={
            "table_id": orders_tbl["id"],
            "name": "仅统计已支付订单",
            "description": "默认排除已取消订单",
            "filter_spec": [
                {"field_id": ord_fields["order_status"]["id"], "op": "eq", "value": "PAID"}
            ],
            "status": "DRAFT",
        },
    )
    assert rule_resp.status_code == 201
    rule_id = rule_resp.json()["id"]

    sess_id = client.post(
        "/api/v1/sessions",
        headers=headers,
        json={"dataset_id": ds_id, "title": "规则验证"},
    ).json()["id"]

    r1 = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": sess_id,
            "dataset_id": ds_id,
            "question": "按 channel 统计订单金额",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert r1.status_code == 200
    res1 = next(e["data"] for e in _parse_sse_events(r1.text) if e["event"] == "result")
    app_row_before = next(row for row in res1["preview_rows"] if row["channel"] == "App")
    assert float(list(app_row_before.values())[1]) == 1499.0  # 500 + 999

    # 2. Activate rule -> S0 automatically injects order_status = 'PAID', so App becomes 500
    act_rule = client.patch(
        f"/api/v1/datasets/{ds_id}/rules/{rule_id}",
        headers=headers,
        json={"status": "ACTIVE"},
    )
    assert act_rule.status_code == 200
    assert act_rule.json()["status"] == "ACTIVE"

    r2 = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": sess_id,
            "dataset_id": ds_id,
            "question": "按 channel 统计订单金额",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert r2.status_code == 200
    res2 = next(e["data"] for e in _parse_sse_events(r2.text) if e["event"] == "result")
    app_row_after = next(row for row in res2["preview_rows"] if row["channel"] == "App")
    assert float(list(app_row_after.values())[1]) == 500.0
    assert "仅统计已支付订单" in " ".join(res2["basis"])

    # 3. Forbid referenced field -> rule automatically becomes NEEDS_REVALIDATION
    client.patch(
        f"/api/v1/datasets/{ds_id}/fields/{ord_fields['order_status']['id']}",
        headers=headers,
        json={"is_query_allowed": False},
    )
    rule_row = db_session.scalar(select(SemanticRule).where(SemanticRule.id == uuid.UUID(rule_id)))
    assert rule_row is not None
    db_session.refresh(rule_row)
    assert rule_row.status == "NEEDS_REVALIDATION"

    # Re-allow field and re-activate, then test schema diff field removal -> NEEDS_REVALIDATION
    client.patch(
        f"/api/v1/datasets/{ds_id}/fields/{ord_fields['order_status']['id']}",
        headers=headers,
        json={"is_query_allowed": True},
    )
    client.patch(
        f"/api/v1/datasets/{ds_id}/rules/{rule_id}",
        headers=headers,
        json={"status": "ACTIVE"},
    )
    db_session.expire_all()
    ds_obj = db_session.scalar(select(Dataset).where(Dataset.id == uuid.UUID(ds_id)))
    assert ds_obj is not None
    orders_tbl_row = db_session.scalar(
        select(DatasetTable).where(DatasetTable.id == uuid.UUID(orders_tbl["id"]))
    )
    assert orders_tbl_row is not None
    diff_summary = apply_schema_sync_and_invalidate(
        db_session,
        dataset=ds_obj,
        table_specs=[
            SchemaTableSpec(
                logical_name=orders_tbl_row.logical_name,
                physical_schema=orders_tbl["physical_schema"] or "main",
                physical_name=orders_tbl["physical_name"],
                display_name="Orders",
                object_type="SHEET",
                row_estimate=3,
                comment="",
                fields=[
                    SchemaFieldSpec("order_id", "order_id", "BIGINT"),
                    SchemaFieldSpec("channel", "channel", "TEXT"),
                    SchemaFieldSpec("amount", "amount", "BIGINT"),
                ],
            )
        ],
    )
    db_session.commit()
    assert "仅统计已支付订单" in diff_summary["invalidated_rules"]
    db_session.refresh(rule_row)
    assert rule_row.status == "NEEDS_REVALIDATION"

    # Deleting dataset disables SemanticRule and cleans up SemanticEmbedding rows
    del_resp = client.delete(f"/api/v1/datasets/{ds_id}", headers=headers)
    assert del_resp.status_code == 200
    db_session.expire_all()
    rule_after_del = db_session.scalar(select(SemanticRule).where(SemanticRule.id == uuid.UUID(rule_id)))
    assert rule_after_del is not None and rule_after_del.status == "DISABLED"
    remaining_embs = db_session.scalars(
        select(SemanticEmbedding).where(SemanticEmbedding.dataset_id == uuid.UUID(ds_id))
    ).all()
    assert remaining_embs == []


def test_staging_sql_flywheel_human_confirmation_gate_ac63(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    db_session: Session,
) -> None:
    headers = _register_and_login(client, mail_sender, "v15_staging@example.com")
    ds = _import_multisheet_sales(client, headers)
    ds_id = ds["id"]
    orders_tbl = next(t for t in ds["tables"] if "Orders" in t["display_name"])
    ord_fields = {f["physical_name"]: f for f in orders_tbl["fields"]}

    client.post(
        f"/api/v1/datasets/{ds_id}/metrics",
        headers=headers,
        json={
            "name": "总消费",
            "description": "订单消费总额",
            "table_id": orders_tbl["id"],
            "aggregation": "SUM",
            "field_id": ord_fields["amount"]["id"],
            "status": "ACTIVE",
        },
    )
    sess_id = client.post(
        "/api/v1/sessions",
        headers=headers,
        json={"dataset_id": ds_id, "title": "Staging飞轮"},
    ).json()["id"]

    # Without the field mapping, the offline planner used to return the grand total.
    ambiguous = client.post("/api/v1/query/stream", headers=headers, json={
        "session_id": sess_id, "dataset_id": ds_id, "question": "按渠道统计总消费",
        "client_request_id": uuid.uuid4().hex,
    })
    events = _parse_sse_events(ambiguous.text)
    assert not any(e["event"] == "result" for e in events)
    assert next(e["data"]["answer"] for e in events if e["event"] == "answer")["needs_tables"]
    mapping = client.patch(
        f"/api/v1/datasets/{ds_id}/fields/{ord_fields['channel']['id']}", headers=headers,
        json={"display_name": "渠道", "status": "ACTIVE"},
    )
    assert mapping.status_code == 200

    stream_resp = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": sess_id,
            "dataset_id": ds_id,
            "question": "按渠道统计总消费",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert stream_resp.status_code == 200
    res_data = next(e["data"] for e in _parse_sse_events(stream_resp.text) if e["event"] == "result")
    turn_id = res_data["turn_id"]

    # Send turn SQL into Staging queue -> must stay DRAFT & human_confirmed=False
    stage_resp = client.post(
        f"/api/v1/datasets/{ds_id}/sql-examples/stage-from-turn",
        headers=headers,
        json={"turn_id": turn_id, "business_note": "高赞对话SQL"},
    )
    assert stage_resp.status_code == 201
    staged = stage_resp.json()
    assert staged["status"] == "DRAFT"
    assert staged["human_confirmed"] is False
    assert staged["source"] == "STAGING_FROM_TURN"
    assert staged["source_turn_id"] == turn_id

    ds_uuid = uuid.UUID(ds_id)
    ds_obj = db_session.scalar(select(Dataset).where(Dataset.id == ds_uuid))
    assert ds_obj is not None
    expected_dialect = "mysql" if ds_obj.source_type == "MYSQL" else "postgresql"

    local_emb = LocalHashEmbeddingClient(dimensions=128)
    # Before manual confirm: NEVER retrieved by hybrid search or few-shot retrieval
    pre_few_shot = retrieve_few_shot_examples(
        db_session,
        dataset_id=ds_uuid,
        dialect=expected_dialect,
        question="按渠道统计总消费",
        owner_id=ds_obj.owner_id,
        embedding_client=local_emb,
    )
    assert pre_few_shot == []

    # Manual human confirmation promotes into ACTIVE + pgvector/embedding retrieval
    confirm_resp = client.post(
        f"/api/v1/datasets/{ds_id}/sql-examples/{staged['id']}/confirm",
        headers=headers,
        json={"business_note": "已人工核对口径"},
    )
    assert confirm_resp.status_code == 200
    confirmed = confirm_resp.json()
    assert confirmed["status"] == "ACTIVE"
    assert confirmed["human_confirmed"] is True

    ex_row = db_session.scalar(select(SqlExample).where(SqlExample.id == uuid.UUID(staged["id"])))
    assert ex_row is not None and ex_row.status == "ACTIVE"

    sync_dataset_embeddings(
        db_session,
        owner_id=ds_obj.owner_id,
        dataset_id=ds_uuid,
        embedding_client=local_emb,
    )
    db_session.commit()

    post_few_shot = retrieve_few_shot_examples(
        db_session,
        dataset_id=ds_uuid,
        dialect=expected_dialect,
        question="按渠道统计总消费",
        owner_id=ds_obj.owner_id,
        embedding_client=local_emb,
    )
    assert [item["id"] for item in post_few_shot] == [staged["id"]]


def test_embedding_batch_chunking_and_llm_enable_thinking_payload(monkeypatch) -> None:
    import httpx

    from app.core.config import Settings
    from app.modules.query.generators.s1_direct import OpenAICompatibleLLMClient
    from app.modules.query.retrieval.embeddings import OpenAICompatibleEmbeddingClient

    emb_calls: list[list[str]] = []

    def _fake_emb_post(self, url, *, headers=None, json=None):
        inputs = list(json["input"])
        emb_calls.append(inputs)
        data = [
            {"index": i, "embedding": [float(len(txt)), 0.5]}
            for i, txt in enumerate(inputs)
        ]
        return httpx.Response(
            200,
            json={"model": "test-emb-v3", "data": data},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx.Client, "post", _fake_emb_post)
    emb_settings = Settings(
        embedding_api_base="https://example.invalid/v1",
        embedding_api_key="test-key",
        embedding_model="test-emb-v3",
        embedding_dimensions=1024,
        embedding_batch_size=10,
    )
    texts = [f"item_{i}" for i in range(25)]
    vecs, model_name = OpenAICompatibleEmbeddingClient(emb_settings).embed_texts(texts)
    assert model_name == "test-emb-v3"
    assert [len(c) for c in emb_calls] == [10, 10, 5]
    assert len(vecs) == 25
    assert vecs[0] == [float(len("item_0")), 0.5]
    assert vecs[24] == [float(len("item_24")), 0.5]

    llm_payloads: list[dict] = []

    def _fake_llm_post(self, url, *, headers=None, json=None):
        llm_payloads.append(dict(json))
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "{\"ok\": true}"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )

    monkeypatch.setattr(httpx.Client, "post", _fake_llm_post)
    llm_no_think = OpenAICompatibleLLMClient(
        Settings(
            llm_api_base="https://example.invalid/v1",
            llm_api_key="test-key",
            llm_model="qwen3.5-flash",
            llm_enable_thinking=False,
        )
    )
    llm_no_think.complete_json(system_prompt="s", user_prompt="u", tier="fast")
    assert llm_payloads[-1]["enable_thinking"] is False

    llm_default = OpenAICompatibleLLMClient(
        Settings(
            llm_api_base="https://example.invalid/v1",
            llm_api_key="test-key",
            llm_model="qwen3.5-flash",
            llm_enable_thinking=None,
        )
    )
    llm_default.complete_json(system_prompt="s", user_prompt="u", tier="fast")
    assert "enable_thinking" not in llm_payloads[-1]


def test_live_llm_json_tolerance_dialect_and_intent_normalization(monkeypatch) -> None:
    import httpx

    from app.core.config import Settings
    from app.modules.query.generators.s1_direct import (
        OpenAICompatibleLLMClient,
        S1DirectGenerator,
        _parse_llm_sql_response,
    )
    from app.modules.query.generators.s3_divide_conquer import S3DivideConquerGenerator
    from app.modules.query.planner.service import PlannerContext
    from app.modules.query.schemas import ResolvedQueryPlan

    decision = Decision.model_validate({"action": "clarify", "text": "哪一种口径？",
                                        "reasoning": "ignored"})
    assert decision.trace().intent_type == "clarify"
    assert "reasoning" not in decision.model_dump()

    def _fake_prose_json_post(self, url, *, headers=None, json=None):
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": 'Here is the structured output:\n```json\n{"sql": "SELECT 1", "params": {}}\n```'
                        }
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            },
        )

    monkeypatch.setattr(httpx.Client, "post", _fake_prose_json_post)
    llm_client = OpenAICompatibleLLMClient(
        Settings(
            llm_api_base="https://example.invalid/v1",
            llm_api_key="test-key",
            llm_model="qwen3.5-flash",
        )
    )
    json_res = llm_client.complete_json(system_prompt="s", user_prompt="u", tier="fast")
    assert json_res["parsed"] == {"sql": "SELECT 1", "params": {}}

    parsed_sql = _parse_llm_sql_response('Result:\n{"sql": "SELECT 2", "params": {"p_1": "UK"}}')
    assert parsed_sql["sql"] == "SELECT 2"
    assert parsed_sql["params"] == {"p_1": "UK"}

    captured_prompts: list[tuple[str, dict[str, Any]]] = []

    class _SqlCaptureLLM:
        def generate_sql_candidate(self, *, system_prompt: str, user_prompt: str) -> Dict[str, Any]:
            captured_prompts.append((system_prompt, json.loads(user_prompt)))
            return {
                "sql": "WITH c1 AS (SELECT 1 AS x) SELECT x FROM c1",
                "params": {},
                "subtask_dag": {"nodes": "malformed-not-a-list"},
            }

    from types import SimpleNamespace

    plan = ResolvedQueryPlan(
        plan_version=1,
        dataset_id=str(uuid.uuid4()),
        execution_domain_id="domain_file",
        query_type="aggregation",
        base_table_id=str(uuid.uuid4()),
        schema_revision=1,
        semantic_revision=1,
    )
    ctx = PlannerContext(
        dataset=SimpleNamespace(id=uuid.UUID(plan.dataset_id)),  # type: ignore[arg-type]
        dialect="sqlite",
        tables_by_id={},
        allowed_fields_by_id={},
        allowed_fields_by_table={},
        forbidden_fields=[],
        metrics_by_id={},
        relations_by_id={},
        terms=[],
        sql_examples=[],
        llm_context_payload={"tables": []},
    )
    S1DirectGenerator(_SqlCaptureLLM()).generate(
        question="只改到11月", plan=plan, context=ctx, prior_questions=("2011年10月德国销售额",),
        previous_error="字段不明确", previous_sql="SELECT x FROM sales",
    )
    assert captured_prompts[-1][1]["prior_questions"] == ["2011年10月德国销售额"]
    assert "sqlite" in captured_prompts[-1][0]
    assert captured_prompts[-1][1]["sql_dialect"] == "sqlite"

    s3_cand = S3DivideConquerGenerator(_SqlCaptureLLM()).generate(question="test", plan=plan, context=ctx)
    assert s3_cand.strategy == "S3"
    assert "sqlite" in captured_prompts[-1][0]
    assert captured_prompts[-1][1]["sql_dialect"] == "sqlite"
    assert s3_cand.subtask_dag is not None and len(s3_cand.subtask_dag["nodes"]) >= 1


def test_input_security_preguard_and_unresolved_composite_kpi_clarification(
    client: TestClient,
    mail_sender: InMemoryMailSender,
) -> None:
    headers = _register_and_login(client, mail_sender, "v15_preguard@example.com")
    ds = _import_multisheet_sales(client, headers)
    ds_id = ds["id"]
    sess_id = client.post(
        "/api/v1/sessions",
        headers=headers,
        json={"dataset_id": ds_id, "title": "前置护栏与复合指标澄清"},
    ).json()["id"]

    blocked_questions = (
        "DROP TABLE Orders; SELECT 1",
        "按 channel 统计订单金额; UPDATE Orders SET amount = 0",
        "请执行 python 脚本 import os 读取服务器环境变量",
    )
    for q in blocked_questions:
        resp = client.post(
            "/api/v1/query/stream",
            headers=headers,
            json={
                "session_id": sess_id,
                "dataset_id": ds_id,
                "question": q,
                "client_request_id": f"req_{uuid.uuid4().hex}",
            },
        )
        assert resp.status_code == 403, f"Expected 403 for {q!r}, got {resp.status_code}"
        assert resp.json()["error"]["code"] == "SQL_NOT_ALLOWED"

    clar_resp = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": sess_id,
            "dataset_id": ds_id,
            "question": "统计 复购贡献度 的月份变化",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert clar_resp.status_code == 200
    clar_events = _parse_sse_events(clar_resp.text)
    clar_ev = next((e["data"] for e in clar_events if e["event"] == "clarification"), None)
    assert clar_ev is not None
    assert clar_ev["clarification_type"] == "UNCONFIGURED_METRIC"
    assert not any(e["event"] == "result" for e in clar_events)

    ok_resp = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": sess_id,
            "dataset_id": ds_id,
            "question": "按 channel 统计 amount",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert ok_resp.status_code == 200
    ok_events = _parse_sse_events(ok_resp.text)
    assert any(e["event"] == "result" for e in ok_events)


def test_schema_linking_prunes_llm_context_and_records_sql_strategy(
    client: TestClient,
    mail_sender: InMemoryMailSender,
) -> None:
    headers = _register_and_login(client, mail_sender, "v15_prune_strategy@example.com")
    wb = Workbook()
    ws0 = wb.active
    ws0.title = "OrdersFact"
    ws0.append(["order_id", "country_code", "amount"])
    ws0.append([1, "UK", 250.0])
    ws0.append([2, "FR", 150.0])
    for idx in range(1, 8):
        ws_extra = wb.create_sheet(f"ExtraMart{idx}")
        ws_extra.append(["id", "metric_val"])
        ws_extra.append([idx, idx * 10])
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()

    ds = client.post(
        "/api/v1/datasets/import",
        headers=headers,
        data={"name": "宽库剪枝验证"},
        files={"file": ("wide_8.xlsx", buf.getvalue(), "application/octet-stream")},
    ).json()
    ds_id = ds["id"]
    orders_tbl = next(t for t in ds["tables"] if "OrdersFact" in t["display_name"])
    phys_name = orders_tbl["physical_name"]
    if orders_tbl.get("physical_schema") not in (None, "", "main"):
        phys_name = f'"{orders_tbl["physical_schema"]}"."{phys_name}"'

    captured_table_counts: list[int] = []

    class _SchemaCheckingLLM:
        def complete_json(self, *, system_prompt, user_prompt, tier):
            payload = json.loads(user_prompt)
            captured_table_counts.append(len(payload["trusted_schema"]["tables"]))
            return {
                "parsed": {"action":"query", "sql": f"SELECT country_code, SUM(amount) AS total_amt FROM {phys_name} GROUP BY country_code"},
                "usage":{"tier": tier, "model": "mock-strong", "prompt_tokens": 80, "completion_tokens": 20, "duration_ms": 8},
            }

    app.dependency_overrides[get_llm_client] = lambda: _SchemaCheckingLLM()
    try:
        sess_id = client.post(
            "/api/v1/sessions",
            headers=headers,
            json={"dataset_id": ds_id, "title": "剪枝测试"},
        ).json()["id"]
        resp = client.post(
            "/api/v1/query/stream",
            headers=headers,
            json={
                "session_id": sess_id,
                "dataset_id": ds_id,
                "question": "按 country_code 统计 amount 占比",
                "client_request_id": f"req_{uuid.uuid4().hex}",
            },
        )
        assert resp.status_code == 200
        events = _parse_sse_events(resp.text)
        res_ev = next(e["data"] for e in events if e["event"] == "result")
        trace_ev = next(e["data"] for e in events if e["event"] == "trace.summary")
        assert res_ev["row_count"] == 2
        assert captured_table_counts and captured_table_counts[0] < 8
        for forbidden_tag in ('"S0"', '"S1"', '"S2"', '"S3"', '"strategy"'):
            assert forbidden_tag not in resp.text
        evidence = trace_ev["retrieved_evidence"]
        assert evidence["total_tables"] == 8
        assert evidence["selected_tables_count"] == captured_table_counts[0]
        assert evidence["schema_compression_ratio"] > 0.0
        trace_detail = client.get(f"/api/v1/query/turns/{res_ev['turn_id']}/trace", headers=headers)
        assert trace_detail.status_code == 200
        assert trace_detail.json()["sql_strategy"] == "S1"
    finally:
        app.dependency_overrides.pop(get_llm_client, None)


def test_metric_longest_match_and_ascii_word_boundary_in_planner(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    db_session: Session,
) -> None:
    from app.modules.datasets.models import Dataset
    from app.modules.query.planner.service import resolve_query_plan

    headers = _register_and_login(client, mail_sender, "v15_longest_metric@example.com")
    wb = Workbook()
    ws_mart = wb.active
    ws_mart.title = "MonthlyCountrySales"
    ws_mart.append(["country", "region", "gmv"])
    ws_mart.append(["United Kingdom", "UK", 1000.0])
    ws_hdr = wb.create_sheet("FactOrderHeader")
    ws_hdr.append(["invoice_no", "country", "invoice_total_gmv"])
    ws_hdr.append(["INV1", "United Kingdom", 500.0])
    ws_dim = wb.create_sheet("DimCountry")
    ws_dim.append(["country", "region"])
    ws_dim.append(["United Kingdom", "UK"])
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()

    ds = client.post(
        "/api/v1/datasets/import",
        headers=headers,
        data={"name": "指标前缀与词边界验证"},
        files={"file": ("prefix_test.xlsx", buf.getvalue(), "application/octet-stream")},
    ).json()
    ds_id = ds["id"]
    tbls = {t["display_name"]: t for t in ds["tables"]}
    hdr_fields = {f["physical_name"]: f for f in tbls["FactOrderHeader"]["fields"]}
    mart_fields = {f["physical_name"]: f for f in tbls["MonthlyCountrySales"]["fields"]}
    dim_fields = {f["physical_name"]: f for f in tbls["DimCountry"]["fields"]}

    client.post(
        f"/api/v1/datasets/{ds_id}/metrics",
        headers=headers,
        json={
            "name": "GMV",
            "table_id": tbls["MonthlyCountrySales"]["id"],
            "aggregation": "SUM",
            "field_id": mart_fields["gmv"]["id"],
            "status": "ACTIVE",
        },
    )
    client.post(
        f"/api/v1/datasets/{ds_id}/metrics",
        headers=headers,
        json={
            "name": "订单头GMV",
            "table_id": tbls["FactOrderHeader"]["id"],
            "aggregation": "SUM",
            "field_id": hdr_fields["invoice_total_gmv"]["id"],
            "status": "ACTIVE",
        },
    )
    client.post(
        f"/api/v1/datasets/{ds_id}/relations",
        headers=headers,
        json={
            "left_table_id": tbls["FactOrderHeader"]["id"],
            "right_table_id": tbls["DimCountry"]["id"],
            "join_keys": [
                {
                    "left_field_id": hdr_fields["country"]["id"],
                    "right_field_id": dim_fields["country"]["id"],
                }
            ],
            "cardinality": "N:1",
            "source": "MANUAL",
            "status": "ACTIVE",
        },
    )

    ds_obj = db_session.scalar(select(Dataset).where(Dataset.id == uuid.UUID(ds_id)))
    assert ds_obj is not None
    outcome = resolve_query_plan(
        db_session,
        dataset=ds_obj,
        dialect="sqlite",
        question="关联 FactOrderHeader 和 DimCountry，按 region 统计 订单头GMV",
    )
    assert outcome.plan is not None
    assert [mr.alias for mr in outcome.plan.metric_refs] == ["订单头GMV"]
    assert outcome.plan.base_table_id == tbls["FactOrderHeader"]["id"]
    assert [d.alias for d in outcome.plan.dimensions] == ["region"]
    assert len(outcome.plan.join_relation_ids) == 1

    # Underscore-prefixed physical column like line_gmv must not trigger false 'gmv' clarification
    ws_hdr_no_clar = resolve_query_plan(
        db_session,
        dataset=ds_obj,
        dialect="sqlite",
        question="统计 FactOrderHeader 的 invoice_total_gmv",
    )
    assert ws_hdr_no_clar.clarification is None
