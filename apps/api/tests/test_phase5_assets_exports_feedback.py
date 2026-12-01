from __future__ import annotations

import io
import json
import re
import uuid
from datetime import date, timedelta
from typing import Any, Dict, List

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import ErrorCode
from app.modules.datasets.models import Dataset, DatasetVersion
from app.modules.datasets.mysql_inspector import IntrospectedColumn, IntrospectedTable
from app.modules.identity.mailer import InMemoryMailSender
from app.modules.query.evidence.few_shot import retrieve_few_shot_examples
from app.modules.query.models import ExportJob, QueryExecution, QueryResult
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


def _create_sales_dataset(
    client: TestClient,
    headers: Dict[str, str],
    *,
    extra_rows: int = 0,
) -> Dict[str, Any]:
    today_iso = date.today().isoformat()
    yesterday_iso = (date.today() - timedelta(days=1)).isoformat()
    lines = [
        "channel,region,amount,paid_at,phone",
        f"App,华东,100,{today_iso} 10:00:00,13800000001",
        f"App,华南,200,{yesterday_iso} 11:00:00,13800000002",
        f"Web,华东,150,{today_iso} 12:00:00,13800000003",
    ]
    for idx in range(extra_rows):
        lines.append(f"Mini,华北,{10 + idx},{today_iso} 13:00:00,1380000{idx:04d}")
    csv_bytes = ("\n".join(lines) + "\n").encode("utf-8")

    resp = client.post(
        "/api/v1/datasets/import",
        headers=headers,
        data={"name": f"Phase5销售表_{uuid.uuid4().hex[:6]}", "encoding": "UTF-8"},
        files={"file": ("orders.csv", csv_bytes, "text/csv")},
    )
    assert resp.status_code == 201
    ds = resp.json()
    ds_id = ds["id"]
    tbl = ds["tables"][0]
    fields = {f["physical_name"]: f["id"] for f in tbl["fields"]}

    for phys, label in (
        ("channel", "渠道"),
        ("region", "地区"),
        ("amount", "金额"),
        ("paid_at", "支付时间"),
        ("phone", "手机号"),
    ):
        p = client.patch(
            f"/api/v1/datasets/{ds_id}/fields/{fields[phys]}",
            headers=headers,
            json={
                "display_name": label,
                "is_query_allowed": phys != "phone",
                "status": "ACTIVE",
            },
        )
        assert p.status_code == 200

    m = client.post(
        f"/api/v1/datasets/{ds_id}/metrics",
        headers=headers,
        json={
            "name": "充值金额",
            "table_id": tbl["id"],
            "aggregation": "SUM",
            "field_id": fields["amount"],
            "default_time_field_id": fields["paid_at"],
            "status": "ACTIVE",
        },
    )
    assert m.status_code == 201
    return {
        "dataset_id": ds_id,
        "table_id": tbl["id"],
        "fields": fields,
        "metric_id": m.json()["id"],
    }


def test_saved_analysis_duplicate_names_formal_and_temporary_reruns_p5_01(
    client: TestClient,
    mail_sender: InMemoryMailSender,
) -> None:
    headers_a = _register_and_login(client, mail_sender, "p5_a1@example.com")
    headers_b = _register_and_login(client, mail_sender, "p5_b1@example.com")
    meta = _create_sales_dataset(client, headers_a)
    ds_id = meta["dataset_id"]

    sess_id = client.post(
        "/api/v1/sessions",
        headers=headers_a,
        json={"dataset_id": ds_id, "title": "分析资产会话"},
    ).json()["id"]

    q = client.post(
        "/api/v1/query/stream",
        headers=headers_a,
        json={
            "session_id": sess_id,
            "dataset_id": ds_id,
            "question": "最近30天按渠道统计充值金额",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert q.status_code == 200
    ev = next(e["data"] for e in _parse_sse_events(q.text) if e["event"] == "result")
    result_id = ev["result_id"]
    turn_id = ev["turn_id"]

    plan_resp = client.get(
        f"/api/v1/sessions/{sess_id}/turns/{turn_id}/plans", headers=headers_a
    )
    plan_json = plan_resp.json()["items"][0]["plan"]

    # 1. Create first SavedAnalysis & duplicate-named second SavedAnalysis (P-07 / AC-53)
    s1 = client.post(
        "/api/v1/analyses",
        headers=headers_a,
        json={
            "name": "渠道充值日报",
            "description": "近30天渠道汇总",
            "plan_json": plan_json,
            "query_result_id": result_id,
        },
    )
    assert s1.status_code == 201
    assert s1.json()["duplicate_name_warning"] is False
    a1_id = s1.json()["id"]

    s2 = client.post(
        "/api/v1/analyses",
        headers=headers_a,
        json={
            "name": "渠道充值日报",
            "description": "同名独立副本",
            "plan_json": plan_json,
            "query_result_id": result_id,
        },
    )
    assert s2.status_code == 201
    assert s2.json()["duplicate_name_warning"] is True
    assert s2.json()["id"] != a1_id  # Independent UUID; first untouched

    # 2. Temporary rerun with filter override leaves original definition & snapshot intact (AC-29)
    temp_run = client.post(
        f"/api/v1/analyses/{a1_id}/run",
        headers=headers_a,
        json={
            "mode": "temporary",
            "overrides": {
                "filters": [{"field_id": meta["fields"]["region"], "op": "eq", "value": "华东"}]
            },
        },
    )
    assert temp_run.status_code == 200
    assert temp_run.json()["snapshot_updated"] is False
    assert {r["渠道"]: r["充值金额"] for r in temp_run.json()["result"]["preview_rows"]} == {
        "App": 100,
        "Web": 150,
    }

    a1_after_temp = client.get(f"/api/v1/analyses/{a1_id}", headers=headers_a).json()
    assert a1_after_temp["latest_result_id"] == result_id
    assert {
        r["渠道"]: r["充值金额"] for r in a1_after_temp["latest_snapshot"]["preview_rows"]
    } == {"App": 300, "Web": 150}

    # Save-as creates another independent asset
    sa = client.post(
        f"/api/v1/analyses/{a1_id}/save-as",
        headers=headers_a,
        json={
            "name": "华东渠道充值专项",
            "plan_json": temp_run.json()["temporary_plan"],
            "query_result_id": temp_run.json()["result"]["result_id"],
        },
    )
    assert sa.status_code == 201
    assert sa.json()["id"] not in {a1_id, s2.json()["id"]}

    # 3. Formal rerun succeeds after CoW data update -> updates snapshot (AC-30)
    today_iso = date.today().isoformat()
    v2_csv = (
        "channel,region,amount,paid_at,phone\n"
        f"App,华东,500,{today_iso} 10:00:00,13800000001\n"
        f"Web,华东,200,{today_iso} 12:00:00,13800000003\n"
    ).encode()
    rep = client.post(
        f"/api/v1/datasets/{ds_id}/replace",
        headers=headers_a,
        files={"file": ("orders.csv", v2_csv, "text/csv")},
        data={"csv_encoding": "UTF-8"},
    )
    assert rep.status_code == 200

    orig_run = client.post(
        f"/api/v1/analyses/{a1_id}/run",
        headers=headers_a,
        json={"mode": "original"},
    )
    assert orig_run.status_code == 200
    assert orig_run.json()["snapshot_updated"] is True
    assert {r["渠道"]: r["充值金额"] for r in orig_run.json()["result"]["preview_rows"]} == {
        "App": 500,
        "Web": 200,
    }
    a1_after_orig = client.get(f"/api/v1/analyses/{a1_id}", headers=headers_a).json()
    v2_result_id = a1_after_orig["latest_result_id"]
    assert v2_result_id != result_id

    # 4. Formal rerun failure when field becomes forbidden -> preserves previous snapshot (AC-31)
    forbid_ch = client.patch(
        f"/api/v1/datasets/{ds_id}/fields/{meta['fields']['channel']}",
        headers=headers_a,
        json={"is_query_allowed": False},
    )
    assert forbid_ch.status_code == 200

    fail_run = client.post(
        f"/api/v1/analyses/{a1_id}/run",
        headers=headers_a,
        json={"mode": "original"},
    )
    assert fail_run.status_code == 409
    assert fail_run.json()["error"]["code"] == ErrorCode.SCHEMA_CHANGED

    a1_after_fail = client.get(f"/api/v1/analyses/{a1_id}", headers=headers_a).json()
    assert a1_after_fail["status"] == "NEEDS_REPAIR"
    assert a1_after_fail["last_run_status"] == "FAILED"
    assert a1_after_fail["latest_result_id"] == v2_result_id
    assert {
        r["渠道"]: r["充值金额"] for r in a1_after_fail["latest_snapshot"]["preview_rows"]
    } == {"App": 500, "Web": 200}

    # Cross-user isolation (AC-02)
    assert client.get(f"/api/v1/analyses/{a1_id}", headers=headers_b).status_code == 404
    assert (
        client.post(
            f"/api/v1/analyses/{a1_id}/run", headers=headers_b, json={"mode": "original"}
        ).status_code
        == 404
    )


def test_authorized_exports_provenance_budget_and_cross_user_ac26_27_40_50_51_52(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    mysql_inspector,
    mysql_query_runner,
    db_session: Session,
    monkeypatch,
) -> None:
    headers_a = _register_and_login(client, mail_sender, "p5_exp_a@example.com")
    headers_b = _register_and_login(client, mail_sender, "p5_exp_b@example.com")
    meta = _create_sales_dataset(client, headers_a, extra_rows=12)  # total 15 rows
    ds_id = meta["dataset_id"]

    sess_id = client.post(
        "/api/v1/sessions", headers=headers_a, json={"dataset_id": ds_id, "title": "导出测试"}
    ).json()["id"]

    settings = get_settings()
    monkeypatch.setattr(settings, "result_initial_rows", 3)

    q = client.post(
        "/api/v1/query/stream",
        headers=headers_a,
        json={
            "session_id": sess_id,
            "dataset_id": ds_id,
            "question": "查看全部订单前20条",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    assert q.status_code == 200
    ev = next(e["data"] for e in _parse_sse_events(q.text) if e["event"] == "result")
    result_id = ev["result_id"]
    assert ev["row_count"] == 15
    assert len(ev["preview_rows"]) == 3

    # 1. FULL_RESULT CSV export exports all 15 rows & rejects cross-user download (AC-26/40/50)
    exp_full = client.post(
        f"/api/v1/results/{result_id}/export",
        headers=headers_a,
        json={"format": "CSV", "scope": "FULL_RESULT", "source_mode": "EXCEL_VERSION"},
    )
    assert exp_full.status_code == 201
    body_full = exp_full.json()
    assert body_full["row_count"] == 15
    assert body_full["is_complete_coverage"] is True
    assert body_full["source_dataset_version_id"] is not None

    dl_a = client.get(body_full["download_url"], headers=headers_a)
    assert dl_a.status_code == 200
    csv_lines = [ln for ln in dl_a.content.decode("utf-8-sig").splitlines() if ln.strip()]
    assert len(csv_lines) == 16  # 1 header + 15 rows

    # Cross-user download blocked (AC-40)
    dl_b = client.get(body_full["download_url"], headers=headers_b)
    assert dl_b.status_code == 403
    assert client.get(f"/api/v1/exports/{body_full['export_id']}", headers=headers_b).status_code == 404

    # 2. CURRENT_VIEW XLSX export writes 3 preview rows + provenance sheet (AC-27)
    exp_view = client.post(
        f"/api/v1/results/{result_id}/export",
        headers=headers_a,
        json={"format": "XLSX", "scope": "CURRENT_VIEW", "source_mode": "SAVED_SNAPSHOT"},
    )
    assert exp_view.status_code == 201
    assert exp_view.json()["row_count"] == 3
    assert exp_view.json()["is_complete_coverage"] is False

    dl_xlsx = client.get(exp_view.json()["download_url"], headers=headers_a)
    assert dl_xlsx.status_code == 200
    wb = load_workbook(io.BytesIO(dl_xlsx.content))
    assert "导出数据" in wb.sheetnames and "导出元信息" in wb.sheetnames
    assert wb["导出数据"].max_row == 4  # header + 3 preview rows
    wb.close()

    # 3. Export row budget overflow rejects loudly instead of silently exporting 3 preview rows (AC-50)
    monkeypatch.setattr(settings, "export_max_rows", 5)
    over = client.post(
        f"/api/v1/results/{result_id}/export",
        headers=headers_a,
        json={"format": "CSV", "scope": "FULL_RESULT", "source_mode": "SAVED_SNAPSHOT"},
    )
    assert over.status_code == 422
    assert over.json()["error"]["code"] == ErrorCode.RESOURCE_LIMIT_EXCEEDED
    monkeypatch.setattr(settings, "export_max_rows", 200_000)

    # 4. Partial snapshot refuses FULL_RESULT + SAVED_SNAPSHOT (AC-52)
    res_obj = db_session.scalar(select(QueryResult).where(QueryResult.id == uuid.UUID(result_id)))
    assert res_obj is not None
    res_obj.is_full_snapshot = False
    db_session.commit()

    partial_refuse = client.post(
        f"/api/v1/results/{result_id}/export",
        headers=headers_a,
        json={"format": "CSV", "scope": "FULL_RESULT", "source_mode": "SAVED_SNAPSHOT"},
    )
    assert partial_refuse.status_code == 409
    assert partial_refuse.json()["error"]["code"] == ErrorCode.EXPORT_SOURCE_CHANGED

    # 5. Cleaned Excel version refuses EXCEL_VERSION export (P-08)
    ver_obj = db_session.scalar(
        select(DatasetVersion).where(DatasetVersion.id == res_obj.source_dataset_version_id)
    )
    assert ver_obj is not None
    ver_obj.status = "CLEANED"
    db_session.commit()

    cleaned_refuse = client.post(
        f"/api/v1/results/{result_id}/export",
        headers=headers_a,
        json={"format": "CSV", "scope": "FULL_RESULT", "source_mode": "EXCEL_VERSION"},
    )
    assert cleaned_refuse.status_code == 409
    assert cleaned_refuse.json()["error"]["code"] == ErrorCode.DATASET_VERSION_UNAVAILABLE

    # 6. MYSQL_REQUERY annotates execution time & requery notice (AC-51)
    mysql_inspector.register_database(
        "sales_p5",
        [
            IntrospectedTable(
                schema_name="sales_p5",
                physical_name="orders",
                object_type="TABLE",
                row_estimate=100,
                columns=[
                    IntrospectedColumn("channel", "varchar(32)", False),
                    IntrospectedColumn("amount", "decimal(10,2)", False),
                ],
            )
        ],
    )
    ds_src = client.post(
        "/api/v1/datasources",
        headers=headers_a,
        json={
            "name": "P5只读库",
            "host": "93.184.216.34",
            "port": 3306,
            "database": "sales_p5",
            "username": "ro",
            "password": "ro_pw",
        },
    ).json()["id"]
    mysql_ds = client.post(
        "/api/v1/datasets",
        headers=headers_a,
        json={
            "name": "MySQL导出库",
            "kind": "MYSQL",
            "datasource_id": ds_src,
            "selected_tables": ["orders"],
        },
    ).json()
    m_tbl = mysql_ds["tables"][0]
    mf = {f["physical_name"]: f["id"] for f in m_tbl["fields"]}
    client.patch(
        f"/api/v1/datasets/{mysql_ds['id']}/fields/{mf['channel']}",
        headers=headers_a,
        json={"display_name": "渠道", "status": "ACTIVE"},
    )
    client.patch(
        f"/api/v1/datasets/{mysql_ds['id']}/fields/{mf['amount']}",
        headers=headers_a,
        json={"display_name": "金额", "status": "ACTIVE"},
    )
    client.post(
        f"/api/v1/datasets/{mysql_ds['id']}/metrics",
        headers=headers_a,
        json={
            "name": "充值金额",
            "table_id": m_tbl["id"],
            "aggregation": "SUM",
            "field_id": mf["amount"],
            "status": "ACTIVE",
        },
    )
    ms_id = client.post(
        "/api/v1/sessions",
        headers=headers_a,
        json={"dataset_id": mysql_ds["id"], "title": "MySQL导出会话"},
    ).json()["id"]

    mysql_query_runner.next_columns = ["渠道", "充值金额"]
    mysql_query_runner.next_rows = [{"渠道": "App", "充值金额": 800}]
    mq = client.post(
        "/api/v1/query/stream",
        headers=headers_a,
        json={
            "session_id": ms_id,
            "dataset_id": mysql_ds["id"],
            "question": "按渠道统计充值金额",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    m_res_id = next(e["data"] for e in _parse_sse_events(mq.text) if e["event"] == "result")[
        "result_id"
    ]

    mysql_query_runner.next_rows = [{"渠道": "App", "充值金额": 920}, {"渠道": "Web", "充值金额": 300}]
    m_exp = client.post(
        f"/api/v1/results/{m_res_id}/export",
        headers=headers_a,
        json={"format": "CSV", "scope": "FULL_RESULT", "source_mode": "MYSQL_REQUERY"},
    )
    assert m_exp.status_code == 201
    assert m_exp.json()["row_count"] == 2
    assert m_exp.json()["requery_notice"] is not None


def test_three_state_feedback_and_manual_curation_gate_ac35_36_54_55(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    db_session: Session,
) -> None:
    headers_a = _register_and_login(client, mail_sender, "p5_fb_a@example.com")
    headers_b = _register_and_login(client, mail_sender, "p5_fb_b@example.com")
    meta = _create_sales_dataset(client, headers_a)
    ds_id = meta["dataset_id"]

    sess_id = client.post(
        "/api/v1/sessions", headers=headers_a, json={"dataset_id": ds_id, "title": "反馈会话"}
    ).json()["id"]
    q = client.post(
        "/api/v1/query/stream",
        headers=headers_a,
        json={
            "session_id": sess_id,
            "dataset_id": ds_id,
            "question": "最近30天按渠道统计充值金额",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    ev = next(e["data"] for e in _parse_sse_events(q.text) if e["event"] == "result")
    turn_id = ev["turn_id"]
    exec_id = ev["execution_id"]

    fb = client.post(
        f"/api/v1/query/{turn_id}/feedback",
        headers=headers_a,
        json={
            "execution_id": exec_id,
            "feedback_type": "inaccurate",
            "reason_type": "指标口径偏差",
            "comment": "请确认退款是否扣除",
        },
    )
    assert fb.status_code == 201
    fb_data = fb.json()
    assert fb_data["status"] == "PENDING"
    assert fb_data["plan_version_id"] is not None
    fb_id = fb_data["id"]

    # Missing resolution note fails 422
    bad_resolve = client.patch(
        f"/api/v1/feedback/{fb_id}",
        headers=headers_a,
        json={"action": "resolve", "resolution_type": "NO_FIX_NEEDED", "resolution_note": "  "},
    )
    assert bad_resolve.status_code == 422

    # Resolve -> Close -> Reopen audit trail (P-06 / AC-54)
    res_ok = client.patch(
        f"/api/v1/feedback/{fb_id}",
        headers=headers_a,
        json={
            "action": "resolve",
            "resolution_type": "NO_FIX_NEEDED",
            "resolution_note": "充值金额口径不含退款扣减，无需修正",
        },
    )
    assert res_ok.status_code == 200
    assert res_ok.json()["status"] == "RESOLVED"

    cls_ok = client.patch(
        f"/api/v1/feedback/{fb_id}", headers=headers_a, json={"action": "close"}
    )
    assert cls_ok.status_code == 200
    assert cls_ok.json()["status"] == "CLOSED"

    reopen_ok = client.patch(
        f"/api/v1/feedback/{fb_id}", headers=headers_a, json={"action": "reopen"}
    )
    assert reopen_ok.status_code == 200
    assert reopen_ok.json()["status"] == "PENDING"
    assert reopen_ok.json()["resolution_type"] == "NO_FIX_NEEDED"
    assert len(reopen_ok.json()["history"]) == 4

    # Resolving/handling feedback NEVER auto-promotes unconfirmed SQL into Few-shot retrieval (AC-36 / AC-55)
    examples = retrieve_few_shot_examples(
        db_session,
        dataset_id=uuid.UUID(ds_id),
        dialect=db_session.get_bind().dialect.name,
        question="最近30天按渠道统计充值金额",
    )
    assert examples == []

    # List user feedback across datasets & verify hydrated fields + owner isolation
    all_fb_a = client.get("/api/v1/feedback", headers=headers_a)
    assert all_fb_a.status_code == 200
    assert all_fb_a.json()["total"] == 1
    assert all_fb_a.json()["items"][0]["dataset_name"].startswith("Phase5销售表_")
    assert all_fb_a.json()["items"][0]["sql_redacted"]
    assert client.get("/api/v1/feedback", headers=headers_b).json()["total"] == 0

    sess_detail = client.get(f"/api/v1/sessions/{sess_id}", headers=headers_a)
    assert sess_detail.status_code == 200
    assert sess_detail.json()["turns"][0]["result"]["execution_id"] == exec_id
    assert sess_detail.json()["turns"][0]["result"]["sql_redacted"]

    # Cross-user isolation
    assert client.get(f"/api/v1/datasets/{ds_id}/feedback", headers=headers_b).status_code == 404
    assert (
        client.patch(
            f"/api/v1/feedback/{fb_id}", headers=headers_b, json={"action": "close"}
        ).status_code
        == 404
    )


def test_session_and_dataset_deletion_cleanup_and_workspace_summary_ac32_34(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    db_session: Session,
) -> None:
    headers = _register_and_login(client, mail_sender, "p5_del@example.com")
    meta = _create_sales_dataset(client, headers)
    ds_id = meta["dataset_id"]

    # Create a confirmed SqlExample on this dataset
    dialect_str = db_session.get_bind().dialect.name
    ex = SqlExample(
        dataset_id=uuid.UUID(ds_id),
        question="按渠道统计充值金额",
        sql_text="SELECT channel, SUM(amount) FROM orders GROUP BY channel",
        dialect="mysql" if dialect_str == "mysql" else "postgresql",
        status="ACTIVE",
        human_confirmed=True,
    )
    db_session.add(ex)
    db_session.commit()

    sess_id = client.post(
        "/api/v1/sessions", headers=headers, json={"dataset_id": ds_id, "title": "待删除会话"}
    ).json()["id"]
    q = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": sess_id,
            "dataset_id": ds_id,
            "question": "最近30天按渠道统计充值金额",
            "client_request_id": f"req_{uuid.uuid4().hex}",
        },
    )
    ev = next(e["data"] for e in _parse_sse_events(q.text) if e["event"] == "result")
    result_id = ev["result_id"]
    turn_id = ev["turn_id"]
    exec_id = ev["execution_id"]

    # Create export + SavedAnalysis + PENDING feedback
    exp = client.post(
        f"/api/v1/results/{result_id}/export",
        headers=headers,
        json={"format": "CSV", "scope": "FULL_RESULT", "source_mode": "EXCEL_VERSION"},
    )
    assert exp.status_code == 201
    dl_url = exp.json()["download_url"]
    export_id = exp.json()["export_id"]

    plan_json = client.get(
        f"/api/v1/sessions/{sess_id}/turns/{turn_id}/plans", headers=headers
    ).json()["items"][0]["plan"]
    saved = client.post(
        "/api/v1/analyses",
        headers=headers,
        json={
            "name": "独立保留资产",
            "plan_json": plan_json,
            "query_result_id": result_id,
        },
    )
    assert saved.status_code == 201
    analysis_id = saved.json()["id"]

    client.post(
        f"/api/v1/query/{turn_id}/feedback",
        headers=headers,
        json={"execution_id": exec_id, "feedback_type": "inaccurate", "comment": "待排查"},
    )

    # Verify workspace summary aggregates datasets, saved analyses, and pending feedback
    ws = client.get("/api/v1/workspace/summary", headers=headers)
    assert ws.status_code == 200
    assert any(d["id"] == ds_id for d in ws.json()["recent_datasets"])
    assert any(a["id"] == analysis_id for a in ws.json()["recent_analyses"])
    assert any(p["kind"] == "FEEDBACK_PENDING" for p in ws.json()["pending_items"])

    # 1. Delete session -> scrubs session export/result/exec params while keeping SavedAnalysis (AC-34)
    del_sess = client.delete(f"/api/v1/sessions/{sess_id}", headers=headers)
    assert del_sess.status_code == 200
    assert client.get(f"/api/v1/sessions/{sess_id}", headers=headers).status_code == 404
    assert client.get(dl_url, headers=headers).status_code in {404, 410}
    assert client.get(f"/api/v1/exports/{export_id}", headers=headers).status_code == 404

    db_session.expire_all()
    ex_scrubbed = db_session.scalar(
        select(QueryExecution).where(QueryExecution.id == uuid.UUID(exec_id))
    )
    assert ex_scrubbed is not None
    assert ex_scrubbed.bind_params_ciphertext is None
    assert ex_scrubbed.sql_redacted == "[CLEARED_ON_SESSION_DELETE]"

    kept_analysis = client.get(f"/api/v1/analyses/{analysis_id}", headers=headers)
    assert kept_analysis.status_code == 200
    assert kept_analysis.json()["status"] == "ACTIVE"
    assert kept_analysis.json()["latest_snapshot"] is not None

    # 2. Delete dataset -> disables SqlExample, clears SavedAnalysis snapshot & marks DATASET_DELETED (AC-32)
    del_ds = client.delete(f"/api/v1/datasets/{ds_id}", headers=headers)
    assert del_ds.status_code == 200

    db_session.expire_all()
    ds_row = db_session.scalar(select(Dataset).where(Dataset.id == uuid.UUID(ds_id)))
    assert ds_row is not None and ds_row.status == "DELETED"
    ex_after = db_session.scalar(select(SqlExample).where(SqlExample.id == ex.id))
    assert ex_after is not None and ex_after.status == "DISABLED"
    assert (
        retrieve_few_shot_examples(
            db_session,
            dataset_id=uuid.UUID(ds_id),
            dialect=dialect_str,
            question="按渠道统计充值金额",
        )
        == []
    )
    ej_after = db_session.scalar(select(ExportJob).where(ExportJob.id == uuid.UUID(export_id)))
    assert ej_after is not None and ej_after.status == "DELETED"

    an_after_ds_del = client.get(f"/api/v1/analyses/{analysis_id}", headers=headers)
    assert an_after_ds_del.status_code == 200
    assert an_after_ds_del.json()["status"] == "DATASET_DELETED"
    assert an_after_ds_del.json()["name"] == "独立保留资产"
    assert an_after_ds_del.json()["latest_snapshot"] is None

    rerun_deleted = client.post(
        f"/api/v1/analyses/{analysis_id}/run",
        headers=headers,
        json={"mode": "original"},
    )
    assert rerun_deleted.status_code == 409
    assert rerun_deleted.json()["error"]["code"] == ErrorCode.DATASET_NOT_FOUND
