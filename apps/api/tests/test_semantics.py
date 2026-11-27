from __future__ import annotations

import io
import re
import uuid
from urllib.parse import unquote

from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy.orm import Session

from app.modules.identity.mailer import InMemoryMailSender
from app.modules.semantics.service import get_trusted_semantic_context


def _register_activate_and_login(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    email: str,
    password: str = "StrongPass123",
) -> str:
    reg = client.post("/api/v1/auth/register", json={"email": email, "password": password})
    assert reg.status_code == 202
    match = re.search(r"token=([^\s\"&]+)", mail_sender.sent[-1].text_body)
    assert match is not None
    token = unquote(match.group(1))
    ver = client.post("/api/v1/auth/verify-email", json={"verification_token": token})
    assert ver.status_code == 200
    login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200
    client.cookies.clear()
    return str(login.json()["access_token"])


def _import_sample_workbook(client: TestClient, headers: dict[str, str]) -> dict:
    wb = Workbook()
    ws1 = wb.active
    ws1.title = "Orders"
    ws1.append(["order_id", "channel_id", "amount", "customer_phone"])
    ws1.append([1, 10, 500, "13800138000"])
    ws1.append([2, 20, 300, "13900139000"])

    ws2 = wb.create_sheet("Channels")
    ws2.append(["channel_id", "channel_name"])
    ws2.append([10, "App"])
    ws2.append([20, "Web"])

    buf = io.BytesIO()
    wb.save(buf)
    wb.close()

    resp = client.post(
        "/api/v1/datasets/import",
        headers=headers,
        data={"name": "语义治理测试集"},
        files={"file": ("sem.xlsx", buf.getvalue(), "application/octet-stream")},
    )
    assert resp.status_code == 201
    return resp.json()


def test_semantics_overview_batch_confirm_and_field_permission_gates_ac11_ac12_ac16(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    db_session: Session,
) -> None:
    token = _register_activate_and_login(client, mail_sender, "sem-a@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    ds = _import_sample_workbook(client, headers)
    ds_id = ds["id"]

    orders_tbl = ds["tables"][0]
    fields = {f["physical_name"]: f for f in orders_tbl["fields"]}

    # Batch confirm low-risk fields skips sensitive customer_phone (AC-12)
    batch_resp = client.post(
        f"/api/v1/datasets/{ds_id}/fields/batch-confirm",
        headers=headers,
        json={"field_ids": [fields["amount"]["id"], fields["customer_phone"]["id"]]},
    )
    assert batch_resp.status_code == 200
    assert batch_resp.json()["confirmed_count"] == 1
    assert fields["amount"]["id"] in batch_resp.json()["confirmed_ids"]
    assert fields["customer_phone"]["id"] in batch_resp.json()["skipped_sensitive_ids"]

    # Forbid customer_phone from query scope (AC-16)
    forbid_resp = client.patch(
        f"/api/v1/datasets/{ds_id}/fields/{fields['customer_phone']['id']}",
        headers=headers,
        json={"is_query_allowed": False},
    )
    assert forbid_resp.status_code == 200
    assert forbid_resp.json()["is_query_allowed"] is False

    # Cannot activate a metric referencing a forbidden field
    bad_metric = client.post(
        f"/api/v1/datasets/{ds_id}/metrics",
        headers=headers,
        json={
            "name": "手机号计数",
            "table_id": orders_tbl["id"],
            "aggregation": "COUNT",
            "field_id": fields["customer_phone"]["id"],
            "status": "ACTIVE",
        },
    )
    assert bad_metric.status_code == 400
    assert bad_metric.json()["error"]["code"] == "FORBIDDEN"

    # Trusted semantic context excludes forbidden field
    ctx = get_trusted_semantic_context(db_session, uuid.UUID(ds_id))
    ctx_field_names = {f["physical_name"] for f in ctx["fields"]}
    assert "amount" in ctx_field_names
    assert "customer_phone" not in ctx_field_names

    overview = client.get(f"/api/v1/datasets/{ds_id}/semantics/overview", headers=headers)
    assert overview.status_code == 200
    assert overview.json()["fields"]["forbidden"] == 1
    assert overview.json()["fields"]["active"] == 1


def test_draft_metrics_relations_and_unconfirmed_sql_examples_excluded_from_trusted_context_ac13_ac15_ac36_ac55(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    db_session: Session,
) -> None:
    token_a = _register_activate_and_login(client, mail_sender, "gate-a@example.com")
    token_b = _register_activate_and_login(client, mail_sender, "gate-b@example.com")
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    ds = _import_sample_workbook(client, headers_a)
    ds_id = ds["id"]
    orders_tbl = ds["tables"][0]
    channels_tbl = ds["tables"][1]
    orders_fields = {f["physical_name"]: f for f in orders_tbl["fields"]}
    channels_fields = {f["physical_name"]: f for f in channels_tbl["fields"]}

    # Draft term, draft metric, draft relation
    term = client.post(
        f"/api/v1/datasets/{ds_id}/terms",
        headers=headers_a,
        json={"name": "GMV", "aliases": ["成交额"], "description": "实付金额"},
    )
    assert term.status_code == 201
    term_id = term.json()["id"]

    metric = client.post(
        f"/api/v1/datasets/{ds_id}/metrics",
        headers=headers_a,
        json={
            "name": "订单总额",
            "table_id": orders_tbl["id"],
            "aggregation": "SUM",
            "field_id": orders_fields["amount"]["id"],
            "status": "DRAFT",
        },
    )
    assert metric.status_code == 201
    metric_id = metric.json()["id"]

    rel = client.post(
        f"/api/v1/datasets/{ds_id}/relations",
        headers=headers_a,
        json={
            "left_table_id": orders_tbl["id"],
            "right_table_id": channels_tbl["id"],
            "join_keys": [
                {
                    "left_field_id": orders_fields["channel_id"]["id"],
                    "right_field_id": channels_fields["channel_id"]["id"],
                }
            ],
            "cardinality": "N:1",
            "status": "DRAFT",
        },
    )
    assert rel.status_code == 201
    rel_id = rel.json()["id"]

    # SQL example rejects DML/DDL via sqlglot
    bad_sql = client.post(
        f"/api/v1/datasets/{ds_id}/sql-examples",
        headers=headers_a,
        json={
            "question": "删除订单",
            "sql_text": "DELETE FROM orders",
            "dialect": "postgresql",
        },
    )
    assert bad_sql.status_code == 400
    assert bad_sql.json()["error"]["code"] == "SQL_NOT_ALLOWED"

    # SQL example cannot be set ACTIVE without human_confirmed=True (P-06 / AC-55)
    unconfirmed_active = client.post(
        f"/api/v1/datasets/{ds_id}/sql-examples",
        headers=headers_a,
        json={
            "question": "各渠道销售额",
            "sql_text": "SELECT channel_id, SUM(amount) FROM orders GROUP BY channel_id",
            "dialect": "postgresql",
            "human_confirmed": False,
            "status": "ACTIVE",
        },
    )
    assert unconfirmed_active.status_code == 422

    draft_ex = client.post(
        f"/api/v1/datasets/{ds_id}/sql-examples",
        headers=headers_a,
        json={
            "question": "各渠道销售额",
            "sql_text": "SELECT channel_id, SUM(amount) FROM orders GROUP BY channel_id",
            "dialect": "postgresql",
            "human_confirmed": False,
            "status": "DRAFT",
        },
    )
    assert draft_ex.status_code == 201
    ex_id = draft_ex.json()["id"]

    # None of the unapproved drafts enter trusted context (AC-13 / AC-15 / AC-36 / AC-55)
    ctx_before = get_trusted_semantic_context(db_session, uuid.UUID(ds_id))
    assert ctx_before["terms"] == []
    assert ctx_before["metrics"] == []
    assert ctx_before["relations"] == []
    assert ctx_before["sql_examples"] == []

    # Approve term, metric, relation, and human-confirm SQL example
    assert client.patch(f"/api/v1/datasets/{ds_id}/terms/{term_id}", headers=headers_a, json={"status": "ACTIVE"}).status_code == 200
    assert client.patch(f"/api/v1/datasets/{ds_id}/metrics/{metric_id}", headers=headers_a, json={"status": "ACTIVE"}).status_code == 200
    assert client.patch(f"/api/v1/datasets/{ds_id}/relations/{rel_id}", headers=headers_a, json={"status": "ACTIVE"}).status_code == 200
    assert (
        client.patch(
            f"/api/v1/datasets/{ds_id}/sql-examples/{ex_id}",
            headers=headers_a,
            json={"human_confirmed": True, "status": "ACTIVE"},
        ).status_code
        == 200
    )

    ctx_after = get_trusted_semantic_context(db_session, uuid.UUID(ds_id))
    assert len(ctx_after["terms"]) == 1
    assert len(ctx_after["metrics"]) == 1
    assert len(ctx_after["relations"]) == 1
    assert len(ctx_after["sql_examples"]) == 1

    # Cross-user isolation on semantics endpoints
    assert client.get(f"/api/v1/datasets/{ds_id}/semantics/overview", headers=headers_b).status_code == 404
    assert client.get(f"/api/v1/datasets/{ds_id}/metrics", headers=headers_b).status_code == 404
