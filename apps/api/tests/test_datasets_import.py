from __future__ import annotations

import io
import json
import re
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.datasets.physical_store import count_physical_rows
from app.modules.identity.mailer import InMemoryMailSender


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


def _build_xlsx_bytes(sheets: list[tuple[str, str, list[list[object]]]]) -> bytes:
    wb = Workbook()
    default_ws = wb.active
    wb.remove(default_ws)
    for title, state, rows in sheets:
        ws = wb.create_sheet(title=title)
        ws.sheet_state = state
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def test_csv_utf8_bom_and_gb18030_decoding_ac44(
    client: TestClient,
    mail_sender: InMemoryMailSender,
) -> None:
    token = _register_activate_and_login(client, mail_sender, "csv-user@example.com")
    headers = {"Authorization": f"Bearer {token}"}

    # 1. UTF-8 BOM CSV
    csv_bom = "\ufeff渠道,订单金额\n线上,1200\n线下,850\n".encode("utf-8")
    resp_bom = client.post(
        "/api/v1/datasets/import",
        headers=headers,
        data={"name": "渠道BOM报表", "csv_encoding": "UTF-8-BOM"},
        files={"file": ("channels_bom.csv", csv_bom, "text/csv")},
    )
    assert resp_bom.status_code == 201, resp_bom.text
    body_bom = resp_bom.json()
    assert body_bom["source_type"] == "CSV"
    assert body_bom["import_summary"]["detected_encoding"] == "UTF-8-BOM"
    assert body_bom["import_summary"]["total_rows"] == 2
    assert [f["display_name"] for f in body_bom["tables"][0]["fields"]] == ["渠道", "订单金额"]

    # 2. GB18030 CSV
    csv_gb = "省份,销售额\n华东,3200\n华南,1900\n".encode("gb18030")
    resp_gb = client.post(
        "/api/v1/datasets/import",
        headers=headers,
        data={"name": "区域GB报表", "csv_encoding": "GB18030"},
        files={"file": ("regions_gb.csv", csv_gb, "text/csv")},
    )
    assert resp_gb.status_code == 201, resp_gb.text
    assert resp_gb.json()["import_summary"]["detected_encoding"] == "GB18030"

    # 3. Wrong encoding declared on GB18030 bytes -> strictly rejected without silent garbling
    bad_decode = client.post(
        "/api/v1/datasets/import",
        headers=headers,
        data={"name": "编码错误", "csv_encoding": "UTF-8"},
        files={"file": ("regions_gb.csv", csv_gb, "text/csv")},
    )
    assert bad_decode.status_code == 422
    assert bad_decode.json()["error"]["code"] == "IMPORT_VALIDATION_FAILED"


def test_excel_multisheet_and_hidden_sheet_selection_ac06_ac45(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    db_session: Session,
) -> None:
    token = _register_activate_and_login(client, mail_sender, "xlsx-user@example.com")
    headers = {"Authorization": f"Bearer {token}"}

    xlsx_bytes = _build_xlsx_bytes(
        [
            ("Orders", "visible", [["order_id", "amount"], [1, 100], [2, 200]]),
            ("Channels", "visible", [["channel_code", "channel_name"], ["APP", "App"]]),
            ("HiddenBackup", "hidden", [["secret_col"], ["backup_only"]]),
        ]
    )

    # Preview excludes hidden sheet by default
    prev = client.post(
        "/api/v1/datasets/preview",
        headers=headers,
        files={
            "file": (
                "sales.xlsx",
                xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert prev.status_code == 200
    sheets_meta = {s["name"]: s for s in prev.json()["sheets"]}
    assert sheets_meta["Orders"]["selected_by_default"] is True
    assert sheets_meta["Channels"]["selected_by_default"] is True
    assert sheets_meta["HiddenBackup"]["hidden"] is True
    assert sheets_meta["HiddenBackup"]["selected_by_default"] is False

    # Default import imports only visible sheets (2 tables), excluding HiddenBackup (AC-06 / AC-45)
    imp = client.post(
        "/api/v1/datasets/import",
        headers=headers,
        data={"name": "多Sheet销售工作簿"},
        files={
            "file": (
                "sales.xlsx",
                xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert imp.status_code == 201, imp.text
    imp_body = imp.json()
    assert imp_body["table_count"] == 2
    assert [t["display_name"] for t in imp_body["tables"]] == ["Orders", "Channels"]
    orders_tbl = imp_body["tables"][0]
    assert count_physical_rows(db_session.get_bind(), orders_tbl["physical_schema"], orders_tbl["physical_name"]) == 2

    # Legacy .xls rejected
    xls_resp = client.post(
        "/api/v1/datasets/import",
        headers=headers,
        data={"name": "旧格式"},
        files={"file": ("legacy.xls", b"dummy", "application/vnd.ms-excel")},
    )
    assert xls_resp.status_code == 422
    assert xls_resp.json()["error"]["code"] == "IMPORT_VALIDATION_FAILED"


def test_strict_validation_blocks_duplicate_columns_and_type_errors_while_counting_blank_rows_ac07_ac46(
    client: TestClient,
    mail_sender: InMemoryMailSender,
) -> None:
    token = _register_activate_and_login(client, mail_sender, "strict-user@example.com")
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Duplicate header blocks import
    dup_xlsx = _build_xlsx_bytes(
        [("Orders", "visible", [["order_amount", "Order Amount"], [10, 20]])]
    )
    dup_resp = client.post(
        "/api/v1/datasets/import",
        headers=headers,
        data={"name": "重复列阻断"},
        files={"file": ("dup.xlsx", dup_xlsx, "application/octet-stream")},
    )
    assert dup_resp.status_code == 422
    assert dup_resp.json()["error"]["code"] == "IMPORT_VALIDATION_FAILED"
    assert dup_resp.json()["error"]["details"]["issues"][0]["reason"] == "DUPLICATE_COLUMN"

    # 2. Type error on row 4 (with a blank row at row 3) pinpoints exact row & column without silent drop
    dirty_xlsx = _build_xlsx_bytes(
        [
            (
                "Orders",
                "visible",
                [
                    ["order_id", "pay_amount"],
                    [1, 100],
                    [None, None],  # completely blank row -> skipped & counted
                    [2, "待补充"],  # row 4 dirty non-numeric value -> must block
                    [3, 300],
                ],
            )
        ]
    )
    dirty_resp = client.post(
        "/api/v1/datasets/import",
        headers=headers,
        data={"name": "类型错误阻断"},
        files={"file": ("dirty.xlsx", dirty_xlsx, "application/octet-stream")},
    )
    assert dirty_resp.status_code == 422
    err_details = dirty_resp.json()["error"]["details"]
    assert err_details["skipped_empty_rows"] == 1
    assert err_details["issues"][0]["reason"] == "TYPE_CONVERSION_ERROR"
    assert err_details["issues"][0]["row_number"] == 4
    assert err_details["issues"][0]["column"] == "pay_amount"
    assert err_details["issues"][0]["raw_value"] == "待补充"

    # 3. Clean file with completely blank rows skips blanks and reports exact count
    clean_xlsx = _build_xlsx_bytes(
        [
            (
                "Orders",
                "visible",
                [
                    ["order_id", "pay_amount", "customer_phone"],
                    [1, 100, "13800138000"],
                    [None, None, None],
                    ["", "  ", None],
                    [2, 200, "13900139000"],
                ],
            )
        ]
    )
    clean_resp = client.post(
        "/api/v1/datasets/import",
        headers=headers,
        data={"name": "含空行合规导入"},
        files={"file": ("clean.xlsx", clean_xlsx, "application/octet-stream")},
    )
    assert clean_resp.status_code == 201, clean_resp.text
    summary = clean_resp.json()["import_summary"]
    assert summary["total_rows"] == 2
    assert summary["skipped_empty_rows"] == 2
    # PII column flagged for semantic review
    phone_field = next(
        f for f in clean_resp.json()["tables"][0]["fields"] if f["physical_name"] == "customer_phone"
    )
    assert phone_field["sensitive_risk_reason"] is not None


def test_import_quotas_reject_without_truncation_and_cross_user_isolation_ac58_ac02(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token_a = _register_activate_and_login(client, mail_sender, "quota-a@example.com")
    token_b = _register_activate_and_login(client, mail_sender, "quota-b@example.com")
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    # Enforce per-table row cap without silent truncation (P-10 / AC-58)
    monkeypatch.setattr(get_settings(), "import_max_rows_per_table", 2)
    three_rows_csv = b"id,val\n1,a\n2,b\n3,c\n"
    over_rows = client.post(
        "/api/v1/datasets/import",
        headers=headers_a,
        data={"name": "超行数限制"},
        files={"file": ("three.csv", three_rows_csv, "text/csv")},
    )
    assert over_rows.status_code == 422
    assert over_rows.json()["error"]["code"] == "RESOURCE_LIMIT_EXCEEDED"

    # Enforce sheet cap
    monkeypatch.setattr(get_settings(), "import_max_rows_per_table", 500000)
    monkeypatch.setattr(get_settings(), "import_max_sheets", 1)
    two_sheets = _build_xlsx_bytes(
        [("S1", "visible", [["a"], [1]]), ("S2", "visible", [["b"], [2]])]
    )
    over_sheets = client.post(
        "/api/v1/datasets/import",
        headers=headers_a,
        data={"name": "超Sheet限制"},
        files={"file": ("two.xlsx", two_sheets, "application/octet-stream")},
    )
    assert over_sheets.status_code == 422
    assert over_sheets.json()["error"]["code"] == "RESOURCE_LIMIT_EXCEEDED"

    # Normal import for User A, then User B cannot access it (AC-02)
    ok_resp = client.post(
        "/api/v1/datasets/import",
        headers=headers_a,
        data={"name": "用户A私有数据"},
        files={"file": ("ok.csv", b"id,val\n1,x\n2,y\n", "text/csv")},
    )
    assert ok_resp.status_code == 201
    ds_id = ok_resp.json()["id"]

    assert client.get(f"/api/v1/datasets/{ds_id}", headers=headers_b).status_code == 404
    assert client.get(f"/api/v1/datasets/{ds_id}/schema", headers=headers_b).status_code == 404
    assert client.delete(f"/api/v1/datasets/{ds_id}", headers=headers_b).status_code == 404
    assert json.loads(json.dumps(ok_resp.json()["import_summary"]))["total_rows"] == 2
