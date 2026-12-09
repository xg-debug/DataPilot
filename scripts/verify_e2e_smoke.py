#!/usr/bin/env python3
"""Live end-to-end smoke verification against a running DataPilot API + Mailpit stack."""

from __future__ import annotations

import argparse
import io
import json
import re
import secrets
import sys
import uuid
from typing import Any

import httpx
from openpyxl import Workbook


def _make_sample_xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Orders"
    ws.append(["order_id", "dt", "channel", "order_status", "gmv", "qty"])
    rows = [
        (1, "2026-10-01", "Direct", "COMPLETED", 1200.0, 4),
        (2, "2026-10-02", "Partner", "COMPLETED", 800.0, 2),
        (3, "2026-10-03", "Direct", "CANCELLED", 500.0, 1),
        (4, "2026-11-01", "Direct", "COMPLETED", 1800.0, 6),
        (5, "2026-11-02", "Partner", "COMPLETED", 950.0, 3),
    ]
    for r in rows:
        ws.append(list(r))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _fetch_mailpit_code(mailpit_url: str, email: str) -> str:
    resp = httpx.get(f"{mailpit_url.rstrip('/')}/api/v1/messages", timeout=10.0)
    resp.raise_for_status()
    messages = resp.json().get("messages") or []
    for msg in messages:
        recipients = [r.get("Address", "") for r in (msg.get("To") or [])]
        if email not in recipients:
            continue
        detail = httpx.get(
            f"{mailpit_url.rstrip('/')}/api/v1/message/{msg['ID']}",
            timeout=10.0,
        )
        detail.raise_for_status()
        text_body = detail.json().get("Text") or ""
        m = re.search(r"验证码(?:为)?[：:]\s*(\d{6})", text_body)
        if m:
            return m.group(1)
    raise RuntimeError(f"Verification code not found in Mailpit for {email}")


def _parse_sse(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in raw_text.split("\n\n"):
        lines = [line for line in block.splitlines() if line and not line.startswith(":")]
        if not lines:
            continue
        event_name = "message"
        data_parts: list[str] = []
        for line in lines:
            if line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_parts.append(line[5:].strip())
        if data_parts:
            events.append((event_name, json.loads("\n".join(data_parts))))
    return events


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify DataPilot live E2E workflow.")
    parser.add_argument("--api-url", default="http://127.0.0.1:8000")
    parser.add_argument("--mailpit-url", default="http://127.0.0.1:8025")
    parser.add_argument("--token", default="", help="Optional existing JWT access token")
    args = parser.parse_args()

    api = args.api_url.rstrip("/")
    client = httpx.Client(timeout=30.0)

    # 1. Health check
    hz = client.get(f"{api}/healthz")
    hz.raise_for_status()
    assert hz.json()["status"] == "ok"

    # 2. Authenticate (register + Mailpit verify + login unless token supplied)
    token = args.token.strip()
    if not token:
        email = f"e2e-{uuid.uuid4().hex[:8]}@example.com"
        password = f"Dp!{secrets.token_urlsafe(12)}"
        reg = client.post(f"{api}/api/v1/auth/register", json={"email": email, "password": password})
        reg.raise_for_status()
        code = _fetch_mailpit_code(args.mailpit_url, email)
        ver = client.post(f"{api}/api/v1/auth/verify-email", json={"email": email, "code": code})
        ver.raise_for_status()
        login = client.post(f"{api}/api/v1/auth/login", json={"email": email, "password": password})
        login.raise_for_status()
        token = login.json()["access_token"]

    headers = {"Authorization": f"Bearer {token}"}

    # 3. Upload Excel dataset & verify tables
    xlsx_bytes = _make_sample_xlsx()
    imp = client.post(
        f"{api}/api/v1/datasets/import",
        headers=headers,
        data={"name": f"E2E验证数据集-{uuid.uuid4().hex[:6]}"},
        files={"file": ("e2e_orders.xlsx", xlsx_bytes, "application/octet-stream")},
    )
    imp.raise_for_status()
    ds = imp.json()
    dataset_id = ds["id"]
    tbl = ds["tables"][0]
    fields = {f["physical_name"]: f for f in tbl["fields"]}

    try:
        # 4. Confirm fields, create rule & metric decomposition
        batch = client.post(
            f"{api}/api/v1/datasets/{dataset_id}/fields/batch-confirm",
            headers=headers,
            json={"field_ids": [f["id"] for f in tbl["fields"]]},
        )
        batch.raise_for_status()

        rule = client.post(
            f"{api}/api/v1/datasets/{dataset_id}/rules",
            headers=headers,
            json={
                "table_id": tbl["id"],
                "name": "仅统计已完成订单",
                "filter_spec": [{"field_id": fields["order_status"]["id"], "op": "eq", "value": "COMPLETED"}],
                "status": "ACTIVE",
            },
        )
        rule.raise_for_status()

        metric = client.post(
            f"{api}/api/v1/datasets/{dataset_id}/metrics",
            headers=headers,
            json={
                "name": "GMV",
                "table_id": tbl["id"],
                "aggregation": "SUM",
                "field_id": fields["gmv"]["id"],
                "default_time_field_id": fields["dt"]["id"],
                "formula_type": "ADDITIVE",
                "decomposition": {"total_field_id": fields["gmv"]["id"], "factors": []},
                "attribution_dimensions": [
                    {"field_id": fields["channel"]["id"], "label": "渠道", "perspective": "place"}
                ],
                "status": "ACTIVE",
            },
        )
        metric.raise_for_status()

        # 5. Create session & run SSE query
        sess = client.post(
            f"{api}/api/v1/sessions",
            headers=headers,
            json={"dataset_id": dataset_id, "title": "E2E验证会话"},
        )
        sess.raise_for_status()
        session_id = sess.json()["id"]

        sse_resp = client.post(
            f"{api}/api/v1/query/stream",
            headers=headers,
            json={
                "session_id": session_id,
                "dataset_id": dataset_id,
                "question": "按渠道统计GMV总和",
                "client_request_id": str(uuid.uuid4()),
            },
        )
        sse_resp.raise_for_status()
        events = _parse_sse(sse_resp.text)
        result_events = [payload for name, payload in events if name == "result"]
        assert result_events, f"No SSE result event received: {events}"
        turn_id = result_events[-1]["turn_id"]

        # 6. Verify QueryTrace
        trace = client.get(f"{api}/api/v1/query/turns/{turn_id}/trace", headers=headers)
        trace.raise_for_status()
        assert "node_statuses" in trace.json()

        # 7. Stage & confirm SQL example
        staged = client.post(
            f"{api}/api/v1/datasets/{dataset_id}/sql-examples/stage-from-turn",
            headers=headers,
            json={"turn_id": turn_id, "business_note": "E2E smoke"},
        )
        staged.raise_for_status()
        example_id = staged.json()["id"]
        assert staged.json()["human_confirmed"] is False

        confirmed = client.post(
            f"{api}/api/v1/datasets/{dataset_id}/sql-examples/{example_id}/confirm",
            headers=headers,
        )
        confirmed.raise_for_status()
        assert confirmed.json()["human_confirmed"] is True
        assert confirmed.json()["status"] == "ACTIVE"

        # Cleanup session
        del_sess = client.delete(f"{api}/api/v1/sessions/{session_id}", headers=headers)
        del_sess.raise_for_status()
    finally:
        # 8. Cleanup dataset
        client.delete(f"{api}/api/v1/datasets/{dataset_id}", headers=headers)

    print("[E2E SMOKE OK] Auth, Import, Semantics/Rule, SSE Query, QueryTrace, Staging Confirm, and Cleanup all passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
