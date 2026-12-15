from __future__ import annotations

import io
import re
import uuid

from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.datasets.models import DatasetVersion, Datasource
from app.modules.datasets.mysql_inspector import (
    InMemoryMySQLInspector,
    IntrospectedColumn,
    IntrospectedForeignKey,
    IntrospectedTable,
)
from app.modules.datasets.physical_store import count_physical_rows, physical_table_exists
from app.modules.datasets.versioning import (
    acquire_version_lease,
    reclaim_retired_versions,
    release_version_lease,
)
from app.modules.identity.mailer import InMemoryMailSender


def _register_activate_and_login(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    email: str,
    password: str = "StrongPass123",
) -> str:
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
    return str(login.json()["access_token"])


def _xlsx_bytes(sheets: list[tuple[str, list[list[object]]]]) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    for title, rows in sheets:
        ws = wb.create_sheet(title=title)
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def test_excel_cow_replace_failure_preserves_v1_and_schema_diff_selectively_invalidates_ac08_ac09_ac10(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    db_session: Session,
) -> None:
    token = _register_activate_and_login(client, mail_sender, "cow-user@example.com")
    headers = {"Authorization": f"Bearer {token}"}

    v1_bytes = _xlsx_bytes(
        [
            (
                "Orders",
                [
                    ["order_id", "pay_amount", "discount_amount"],
                    [1, 100, 10],
                    [2, 200, 20],
                ],
            )
        ]
    )
    imp = client.post(
        "/api/v1/datasets/import",
        headers=headers,
        data={"name": "订单表"},
        files={"file": ("orders_v1.xlsx", v1_bytes, "application/octet-stream")},
    )
    assert imp.status_code == 201
    ds = imp.json()
    ds_id = ds["id"]
    tbl = ds["tables"][0]
    tbl_id = tbl["id"]
    fields = {f["physical_name"]: f for f in tbl["fields"]}

    # Create and activate two metrics: M1 depends on pay_amount, M2 depends on discount_amount
    m1 = client.post(
        f"/api/v1/datasets/{ds_id}/metrics",
        headers=headers,
        json={
            "name": "实付总额",
            "table_id": tbl_id,
            "aggregation": "SUM",
            "field_id": fields["pay_amount"]["id"],
            "status": "ACTIVE",
        },
    )
    assert m1.status_code == 201
    m2 = client.post(
        f"/api/v1/datasets/{ds_id}/metrics",
        headers=headers,
        json={
            "name": "优惠总额",
            "table_id": tbl_id,
            "aggregation": "SUM",
            "field_id": fields["discount_amount"]["id"],
            "status": "ACTIVE",
        },
    )
    assert m2.status_code == 201

    # 1. Failed replacement (dirty value) must keep V1 intact (AC-08)
    bad_v2 = _xlsx_bytes(
        [
            (
                "Orders",
                [
                    ["order_id", "pay_amount", "discount_amount"],
                    [1, 100, 10],
                    [2, "待定", 20],
                    [3, 300, 30],
                ],
            )
        ]
    )
    fail_rep = client.post(
        f"/api/v1/datasets/{ds_id}/replace",
        headers=headers,
        files={"file": ("orders_bad.xlsx", bad_v2, "application/octet-stream")},
    )
    assert fail_rep.status_code == 422
    after_fail = client.get(f"/api/v1/datasets/{ds_id}", headers=headers).json()
    assert after_fail["active_version_label"] == "v1"
    assert count_physical_rows(
        db_session.get_bind(),
        after_fail["tables"][0]["physical_schema"],
        after_fail["tables"][0]["physical_name"],
    ) == 2

    # 2. Row-only replacement succeeds, switches to v2, and preserves all ACTIVE metrics (AC-09)
    row_v2 = _xlsx_bytes(
        [
            (
                "Orders",
                [
                    ["order_id", "pay_amount", "discount_amount"],
                    [1, 150, 10],
                    [2, 250, 20],
                    [3, 350, 30],
                ],
            )
        ]
    )
    ok_rep = client.post(
        f"/api/v1/datasets/{ds_id}/replace",
        headers=headers,
        files={"file": ("orders_v2.xlsx", row_v2, "application/octet-stream")},
    )
    assert ok_rep.status_code == 200
    assert ok_rep.json()["active_version_label"] == "v2"
    assert ok_rep.json()["schema_diff"]["has_schema_change"] is False
    metrics_after_v2 = {m["name"]: m["status"] for m in client.get(f"/api/v1/datasets/{ds_id}/metrics", headers=headers).json()["items"]}
    assert metrics_after_v2 == {"实付总额": "ACTIVE", "优惠总额": "ACTIVE"}

    # 3. Schema replacement dropping discount_amount marks ONLY 优惠总额 as NEEDS_REVALIDATION (AC-10 / D-07)
    schema_v3 = _xlsx_bytes(
        [("Orders", [["order_id", "pay_amount"], [1, 500]])]
    )
    rep_v3 = client.post(
        f"/api/v1/datasets/{ds_id}/replace",
        headers=headers,
        files={"file": ("orders_v3.xlsx", schema_v3, "application/octet-stream")},
    )
    assert rep_v3.status_code == 200
    diff = rep_v3.json()["schema_diff"]
    assert diff["has_schema_change"] is True
    assert diff["invalidated_metrics"] == ["优惠总额"]
    metrics_after_v3 = {m["name"]: m["status"] for m in client.get(f"/api/v1/datasets/{ds_id}/metrics", headers=headers).json()["items"]}
    assert metrics_after_v3 == {"实付总额": "ACTIVE", "优惠总额": "NEEDS_REVALIDATION"}


def test_cow_version_lease_protects_inflight_query_until_release_ac56(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    db_session: Session,
) -> None:
    token = _register_activate_and_login(client, mail_sender, "lease-user@example.com")
    headers = {"Authorization": f"Bearer {token}"}

    v1_bytes = _xlsx_bytes([("Sales", [["id", "rev"], [1, 100], [2, 200]])])
    imp = client.post(
        "/api/v1/datasets/import",
        headers=headers,
        data={"name": "租约保护数据集"},
        files={"file": ("sales_v1.xlsx", v1_bytes, "application/octet-stream")},
    )
    assert imp.status_code == 201
    ds_id = uuid.UUID(imp.json()["id"])
    v1_id = uuid.UUID(imp.json()["active_version_id"])
    v1_schema = imp.json()["tables"][0]["physical_schema"]
    v1_table = imp.json()["tables"][0]["physical_name"]

    # In-flight query acquires lease on V1 before replacement commits
    leased_ver, lease = acquire_version_lease(db_session, ds_id, uuid.uuid4())
    assert leased_ver.id == v1_id

    # Replace dataset to V2 while V1 lease is active
    v2_bytes = _xlsx_bytes([("Sales", [["id", "rev"], [1, 999]])])
    rep = client.post(
        f"/api/v1/datasets/{ds_id}/replace",
        headers=headers,
        files={"file": ("sales_v2.xlsx", v2_bytes, "application/octet-stream")},
    )
    assert rep.status_code == 200
    assert rep.json()["active_version_label"] == "v2"
    assert str(v1_id) not in rep.json()["reclaimed_version_ids"]

    # V1 physical table remains intact & queryable while lease is held (AC-56)
    engine = db_session.get_bind()
    assert physical_table_exists(engine, v1_schema, v1_table) is True
    assert count_physical_rows(engine, v1_schema, v1_table) == 2

    # New queries bind V2
    new_ver, new_lease = acquire_version_lease(db_session, ds_id, uuid.uuid4())
    assert new_ver.revision == 2
    release_version_lease(db_session, new_lease.id)

    # Once V1 lease is released, reclamation drops V1 physical table and marks CLEANED
    release_version_lease(db_session, lease.id)
    reclaimed = reclaim_retired_versions(db_session, engine, dataset_id=ds_id, grace_seconds=0)
    assert v1_id in reclaimed
    assert physical_table_exists(engine, v1_schema, v1_table) is False
    v1_row = db_session.scalar(select(DatasetVersion).where(DatasetVersion.id == v1_id))
    assert v1_row is not None and v1_row.status == "CLEANED"


def test_mysql_ssrf_encryption_reuse_and_p09_reference_guard_ac03_ac04_ac05_ac57(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    db_session: Session,
    mysql_inspector: InMemoryMySQLInspector,
    monkeypatch,
) -> None:
    monkeypatch.setattr(get_settings(), "mysql_allow_private_networks", False)
    token = _register_activate_and_login(client, mail_sender, "mysql-user@example.com")
    headers = {"Authorization": f"Bearer {token}"}

    mysql_inspector.register_database(
        "analytics_ro",
        [
            IntrospectedTable(
                schema_name="analytics_ro",
                physical_name="orders",
                object_type="TABLE",
                row_estimate=5000,
                columns=[
                    IntrospectedColumn("id", "BIGINT", False, is_primary_key=True),
                    IntrospectedColumn("channel_id", "BIGINT", False),
                    IntrospectedColumn("tenant_id", "BIGINT", False),
                    IntrospectedColumn("other_id", "BIGINT", False),
                    IntrospectedColumn("amount", "DECIMAL(12,2)", False),
                ],
                foreign_keys=[
                    IntrospectedForeignKey("channel_id", "channels", "id", "channel_fk"),
                    IntrospectedForeignKey("tenant_id", "channels", "tenant_id", "channel_fk"),
                    IntrospectedForeignKey("other_id", "channels", "id", "other_fk"),
                ],
            ),
            IntrospectedTable(
                schema_name="analytics_ro",
                physical_name="channels",
                object_type="TABLE",
                row_estimate=20,
                columns=[
                    IntrospectedColumn("id", "BIGINT", False, is_primary_key=True),
                    IntrospectedColumn("tenant_id", "BIGINT", False),
                    IntrospectedColumn("channel_name", "VARCHAR(64)", False),
                ],
            ),
            IntrospectedTable(
                schema_name="analytics_ro",
                physical_name="internal_audit_secret",
                object_type="TABLE",
                row_estimate=100,
                columns=[IntrospectedColumn("id", "BIGINT", False)],
            ),
        ],
    )

    # 1. SSRF protection blocks loopback, metadata IP, RFC1918 private IPs, and disallowed ports
    for bad_host, bad_port in (
        ("127.0.0.1", 3306),
        ("localhost", 3306),
        ("169.254.169.254", 3306),
        ("10.0.0.5", 3306),
        ("8.8.8.8", 22),
    ):
        ssrf_resp = client.post(
            "/api/v1/datasources/test",
            headers=headers,
            json={
                "host": bad_host,
                "port": bad_port,
                "database": "analytics_ro",
                "username": "ro_user",
                "password": "secret_password",
            },
        )
        assert ssrf_resp.status_code == 400
        assert ssrf_resp.json()["error"]["code"] == "SSRF_BLOCKED"

    # 2. Create reusable MySQL datasource on allowed public IP
    create_conn = client.post(
        "/api/v1/datasources",
        headers=headers,
        json={
            "name": "生产分析只读库",
            "host": "93.184.216.34",
            "port": 3306,
            "database": "analytics_ro",
            "username": "bi_readonly",
            "password": "SuperSecretDBPassword!",
        },
    )
    assert create_conn.status_code == 201, create_conn.text
    conn_body = create_conn.json()
    conn_id = conn_body["id"]
    assert "SuperSecretDBPassword!" not in str(conn_body)

    # New and saved connections must expose the same complete, distinct paths.
    preview = client.post(
        "/api/v1/datasources/test",
        headers=headers,
        json={
            "host": "93.184.216.34",
            "port": 3306,
            "database": "analytics_ro",
            "username": "bi_readonly",
            "password": "SuperSecretDBPassword!",
        },
    )
    saved = client.get(f"/api/v1/datasources/{conn_id}/tables", headers=headers)
    for tables in (preview.json()["available_tables"], saved.json()["items"]):
        orders = next(t for t in tables if t["name"] == "orders")
        assert orders["foreign_keys"] == [
            {"target_table": "channels", "columns": ["channel_id", "tenant_id"],
             "target_columns": ["id", "tenant_id"]},
            {"target_table": "channels", "columns": ["other_id"], "target_columns": ["id"]},
        ]

    # Verify stored password is Fernet-encrypted in PostgreSQL
    ds_row = db_session.scalar(select(Datasource).where(Datasource.id == uuid.UUID(conn_id)))
    assert ds_row is not None
    assert ds_row.config_ciphertext != "SuperSecretDBPassword!"
    assert ds_row.config_ciphertext.startswith("gAAAAA")

    # 3. Create TWO datasets reusing the same MySQL connection with independent selected tables (AC-03 / AC-04 / AC-05)
    ds1 = client.post(
        "/api/v1/datasets",
        headers=headers,
        json={
            "name": "订单分析域",
            "kind": "MYSQL",
            "datasource_id": conn_id,
            "selected_tables": ["orders", "channels"],
        },
    )
    assert ds1.status_code == 201, ds1.text
    ds1_id = ds1.json()["id"]
    assert {t["physical_name"] for t in ds1.json()["tables"]} == {"orders", "channels"}
    # Unselected internal_audit_secret must NOT enter dataset scope (AC-04 / AC-05)
    assert "internal_audit_secret" not in {t["physical_name"] for t in ds1.json()["tables"]}
    # PK_FK relation auto-discovered as DRAFT
    rels = client.get(f"/api/v1/datasets/{ds1_id}/relations", headers=headers).json()["items"]
    assert sorted(len(r["join_keys"]) for r in rels) == [1, 2]
    assert all(r["status"] == "DRAFT" for r in rels)

    ds2 = client.post(
        "/api/v1/datasets",
        headers=headers,
        json={
            "name": "渠道维表域",
            "kind": "MYSQL",
            "datasource_id": conn_id,
            "selected_tables": ["channels"],
        },
    )
    assert ds2.status_code == 201
    ds2_id = ds2.json()["id"]

    endpoint = f"/api/v1/datasets/{ds2_id}/tables"
    other = _register_activate_and_login(client, mail_sender, "other-tables@example.com")
    payload = {"selected_tables": ["orders", "orders"]}
    assert client.post(endpoint, headers={"Authorization": f"Bearer {other}"}, json=payload).status_code == 404
    failed = client.post(endpoint, headers=headers, json={"selected_tables": ["orders", "missing"]})
    assert failed.status_code == 422
    before = client.get(f"/api/v1/datasets/{ds2_id}", headers=headers).json()
    assert before["tables"] == ds2.json()["tables"]
    added = client.post(endpoint, headers=headers, json=payload)
    assert added.status_code == 200, added.text
    updated = added.json()
    assert updated["schema_revision"] == before["schema_revision"] + 1
    assert updated["table_count"] == 2 and before["tables"][0] in updated["tables"]
    retry = client.post(endpoint, headers=headers, json=payload).json()
    assert retry["schema_revision"] == updated["schema_revision"]
    drafts = client.get(f"/api/v1/datasets/{ds2_id}/relations", headers=headers).json()["items"]
    assert len(drafts) == 2 and all(r["status"] == "DRAFT" for r in drafts)

    import pytest

    from app.core.errors import AppError
    from app.modules.datasets.models import Dataset
    from app.modules.query.execution.sql_guard import validate_sql_candidate
    from app.modules.query.planner.service import build_planner_context

    dataset = db_session.get(Dataset, uuid.UUID(ds2_id))
    scope = build_planner_context(db_session, dataset, "mysql", [before["tables"][0]["id"]])
    assert [t["physical_name"] for t in scope.llm_context_payload["tables"]] == ["channels"]
    assert not scope.relations_by_id
    with pytest.raises(AppError):
        validate_sql_candidate("SELECT id FROM orders", {}, scope)
    with pytest.raises(AppError):
        build_planner_context(db_session, dataset, "mysql", [ds1.json()["tables"][0]["id"]])

    # 4. P-09 / AC-57: Cannot delete datasource while referenced (2 -> 1 -> 0)
    blocked1 = client.delete(f"/api/v1/datasources/{conn_id}", headers=headers)
    assert blocked1.status_code == 409
    assert blocked1.json()["error"]["code"] == "DATASOURCE_IN_USE"

    del_ds1 = client.delete(f"/api/v1/datasets/{ds1_id}", headers=headers)
    assert del_ds1.status_code == 200
    assert del_ds1.json()["preserved_datasource_id"] == conn_id

    # Still referenced by ds2 -> deletion still blocked
    blocked2 = client.delete(f"/api/v1/datasources/{conn_id}", headers=headers)
    assert blocked2.status_code == 409
    assert blocked2.json()["error"]["details"]["referencing_dataset_count"] == 1

    # Delete ds2, then explicit datasource delete succeeds
    assert client.delete(f"/api/v1/datasets/{ds2_id}", headers=headers).status_code == 200
    ok_del_conn = client.delete(f"/api/v1/datasources/{conn_id}", headers=headers)
    assert ok_del_conn.status_code == 200
    assert ok_del_conn.json()["deleted"] is True


def test_mysql_schema_refresh_selectively_invalidates_changed_columns(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    mysql_inspector: InMemoryMySQLInspector,
    monkeypatch,
) -> None:
    monkeypatch.setattr(get_settings(), "mysql_allow_private_networks", False)
    token = _register_activate_and_login(client, mail_sender, "refresh-user@example.com")
    headers = {"Authorization": f"Bearer {token}"}

    mysql_inspector.register_database(
        "bi_ro",
        [
            IntrospectedTable(
                schema_name="bi_ro",
                physical_name="orders",
                object_type="TABLE",
                row_estimate=100,
                columns=[
                    IntrospectedColumn("id", "BIGINT", False),
                    IntrospectedColumn("gmv", "DECIMAL(12,2)", False),
                    IntrospectedColumn("legacy_fee", "DECIMAL(12,2)", True),
                ],
            )
        ],
    )
    conn_id = client.post(
        "/api/v1/datasources",
        headers=headers,
        json={
            "name": "刷新测试库",
            "host": "93.184.216.35",
            "port": 3306,
            "database": "bi_ro",
            "username": "ro",
            "password": "pw",
        },
    ).json()["id"]
    ds = client.post(
        "/api/v1/datasets",
        headers=headers,
        json={
            "name": "刷新数据集",
            "kind": "MYSQL",
            "datasource_id": conn_id,
            "selected_tables": ["orders"],
        },
    ).json()
    ds_id = ds["id"]
    tbl_id = ds["tables"][0]["id"]
    fields = {f["physical_name"]: f for f in ds["tables"][0]["fields"]}

    client.post(
        f"/api/v1/datasets/{ds_id}/metrics",
        headers=headers,
        json={
            "name": "GMV总和",
            "table_id": tbl_id,
            "aggregation": "SUM",
            "field_id": fields["gmv"]["id"],
            "status": "ACTIVE",
        },
    )
    client.post(
        f"/api/v1/datasets/{ds_id}/metrics",
        headers=headers,
        json={
            "name": "旧手续费",
            "table_id": tbl_id,
            "aggregation": "SUM",
            "field_id": fields["legacy_fee"]["id"],
            "status": "ACTIVE",
        },
    )

    # Drop legacy_fee from MySQL source and refresh schema
    mysql_inspector.register_database(
        "bi_ro",
        [
            IntrospectedTable(
                schema_name="bi_ro",
                physical_name="orders",
                object_type="TABLE",
                row_estimate=120,
                columns=[
                    IntrospectedColumn("id", "BIGINT", False),
                    IntrospectedColumn("gmv", "DECIMAL(12,2)", False),
                ],
            )
        ],
    )
    ref = client.post(f"/api/v1/datasets/{ds_id}/refresh", headers=headers)
    assert ref.status_code == 200
    assert ref.json()["schema_diff"]["invalidated_metrics"] == ["旧手续费"]
    metrics_map = {m["name"]: m["status"] for m in client.get(f"/api/v1/datasets/{ds_id}/metrics", headers=headers).json()["items"]}
    assert metrics_map == {"GMV总和": "ACTIVE", "旧手续费": "NEEDS_REVALIDATION"}


def test_list_datasource_tables_returns_columns_and_enforces_owner_isolation(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    mysql_inspector: InMemoryMySQLInspector,
    monkeypatch,
) -> None:
    monkeypatch.setattr(get_settings(), "mysql_allow_private_networks", False)
    owner_token = _register_activate_and_login(client, mail_sender, "ds-tables-owner@example.com")
    other_token = _register_activate_and_login(client, mail_sender, "ds-tables-other@example.com")
    owner_headers = {"Authorization": f"Bearer {owner_token}"}
    other_headers = {"Authorization": f"Bearer {other_token}"}

    mysql_inspector.register_database(
        "sales_dw",
        [
            IntrospectedTable(
                schema_name="sales_dw",
                physical_name="fact_orders",
                object_type="TABLE",
                row_estimate=12800,
                comment="订单事实表",
                columns=[
                    IntrospectedColumn("order_id", "BIGINT", False, comment="订单ID", is_primary_key=True),
                    IntrospectedColumn("pay_amount", "DECIMAL(12,2)", False, comment="实付金额"),
                ],
            ),
            IntrospectedTable(
                schema_name="sales_dw",
                physical_name="v_daily_gmv",
                object_type="VIEW",
                row_estimate=365,
                comment="日汇总视图",
                columns=[
                    IntrospectedColumn("dt", "DATE", False, comment="日期"),
                    IntrospectedColumn("gmv", "DECIMAL(14,2)", True, comment="日GMV"),
                ],
            ),
        ],
    )

    conn = client.post(
        "/api/v1/datasources",
        headers=owner_headers,
        json={
            "name": "销售数仓只读库",
            "host": "93.184.216.36",
            "port": 3306,
            "database": "sales_dw",
            "username": "bi_ro",
            "password": "StrongReadOnlyPass123",
        },
    )
    assert conn.status_code == 201, conn.text
    conn_id = conn.json()["id"]

    tables_resp = client.get(f"/api/v1/datasources/{conn_id}/tables", headers=owner_headers)
    assert tables_resp.status_code == 200, tables_resp.text
    body = tables_resp.json()
    assert body["datasource_id"] == conn_id
    assert body["database"] == "sales_dw"
    assert [item["name"] for item in body["items"]] == ["fact_orders", "v_daily_gmv"]
    assert body["items"][0]["comment"] == "订单事实表"
    assert body["items"][0]["row_estimate"] == 12800
    assert body["items"][0]["columns"] == [
        {
            "name": "order_id",
            "data_type": "BIGINT",
            "nullable": False,
            "comment": "订单ID",
            "is_primary_key": True,
        },
        {
            "name": "pay_amount",
            "data_type": "DECIMAL(12,2)",
            "nullable": False,
            "comment": "实付金额",
            "is_primary_key": False,
        },
    ]

    # Cross-owner access must return 404 without existence leakage
    cross_resp = client.get(f"/api/v1/datasources/{conn_id}/tables", headers=other_headers)
    assert cross_resp.status_code == 404
