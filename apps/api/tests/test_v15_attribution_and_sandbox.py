from __future__ import annotations

import io
import json
import re
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.core.errors import AppError
from app.main import app
from app.modules.identity.mailer import InMemoryMailSender
from app.modules.query.attribution.engine import (
    decompose_multiplicative_change,
    decompose_ratio_change,
)
from app.modules.query.generators.s1_direct import get_llm_client
from app.modules.query.sandbox.runner import run_sandbox_analysis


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


def _import_fluctuation_workbook(client: TestClient, headers: Dict[str, str], name: str = "电商波动归因集") -> Dict[str, Any]:
    wb = Workbook()
    ws = wb.active
    ws.title = "DailySales"
    ws.append(["biz_month", "channel", "category", "uv", "orders", "gmv", "secret_margin"])
    # 2026-10 baseline:
    # 3C App: uv=1000, orders=100 (CVR=10%), gmv=50000 (AOV=500)
    ws.append(["2026-10", "App", "3C", 1000, 100, 50000, 0.25])
    # 3C Web: uv=500, orders=50 (CVR=10%), gmv=20000 (AOV=400)
    ws.append(["2026-10", "Web", "3C", 500, 50, 20000, 0.22])
    # 服饰 App: uv=1000, orders=50 (CVR=5%), gmv=10000 (AOV=200)
    ws.append(["2026-10", "App", "服饰", 1000, 50, 10000, 0.45])

    # 2026-11 current:
    # 3C App CVR plunges 10% -> 2% (uv=1000, orders=20, gmv=10000, AOV=500 -> delta = -40000)
    ws.append(["2026-11", "App", "3C", 1000, 20, 10000, 0.24])
    # 3C Web CVR drops slightly 10% -> 8% (uv=500, orders=40, gmv=16000, AOV=400 -> delta = -4000)
    ws.append(["2026-11", "Web", "3C", 500, 40, 16000, 0.21])
    # 服饰 App slightly improves (uv=1000, orders=52, gmv=10400, AOV=200 -> delta = +400)
    ws.append(["2026-11", "App", "服饰", 1000, 52, 10400, 0.46])

    buf = io.BytesIO()
    wb.save(buf)
    wb.close()

    resp = client.post(
        "/api/v1/datasets/import",
        headers=headers,
        data={"name": name},
        files={"file": ("fluctuation.xlsx", buf.getvalue(), "application/octet-stream")},
    )
    assert resp.status_code == 201
    return resp.json()


def _activate_fields(
    client: TestClient,
    headers: Dict[str, str],
    ds: Dict[str, Any],
    disallow_names: set[str] | None = None,
) -> Dict[str, Any]:
    dataset_id = ds["id"]
    table = ds["tables"][0]
    by_name: Dict[str, Dict[str, Any]] = {}
    disallow = disallow_names or set()
    for f in table["fields"]:
        pname = f["physical_name"]
        by_name[pname] = f
        if pname in disallow:
            patch = client.patch(
                f"/api/v1/datasets/{dataset_id}/fields/{f['id']}",
                headers=headers,
                json={"is_query_allowed": False, "status": "ACTIVE"},
            )
            assert patch.status_code == 200
        else:
            patch = client.patch(
                f"/api/v1/datasets/{dataset_id}/fields/{f['id']}",
                headers=headers,
                json={"status": "ACTIVE"},
            )
            assert patch.status_code == 200
    return {"table": table, "fields": by_name}


def test_metric_decomposition_identity_validation_and_ai_draft_ac64(
    client: TestClient,
    mail_sender: InMemoryMailSender,
) -> None:
    headers = _register_and_login(client, mail_sender, "s2_ac64@example.com")
    ds = _import_fluctuation_workbook(client, headers)
    dataset_id = ds["id"]
    meta = _activate_fields(client, headers, ds, disallow_names={"secret_margin"})
    table_id = meta["table"]["id"]
    f = meta["fields"]

    # 1. Invalid multiplicative decomposition (UV * UV != GMV) -> 422
    bad_resp = client.post(
        f"/api/v1/datasets/{dataset_id}/metrics",
        headers=headers,
        json={
            "name": "GMV_BAD",
            "table_id": table_id,
            "aggregation": "SUM",
            "field_id": f["gmv"]["id"],
            "formula_type": "MULTIPLICATIVE",
            "decomposition": {
                "total_field_id": f["gmv"]["id"],
                "factors": [
                    {"name": "uv1", "label": "访客数1", "kind": "column", "column_field_id": f["uv"]["id"]},
                    {"name": "uv2", "label": "访客数2", "kind": "column", "column_field_id": f["uv"]["id"]},
                ],
            },
            "attribution_dimensions": [
                {"field_id": f["category"]["id"], "label": "品类", "perspective": "goods"}
            ],
            "status": "ACTIVE",
        },
    )
    assert bad_resp.status_code == 422
    assert bad_resp.json()["error"]["code"] == "VALIDATION_ERROR"

    # 2. Forbidden field inside formula cannot be activated -> 400 FORBIDDEN
    forbidden_resp = client.post(
        f"/api/v1/datasets/{dataset_id}/metrics",
        headers=headers,
        json={
            "name": "FORBIDDEN_RATIO",
            "table_id": table_id,
            "aggregation": "SUM",
            "field_id": f["gmv"]["id"],
            "formula_type": "MULTIPLICATIVE",
            "decomposition": {
                "total_field_id": f["secret_margin"]["id"],
                "factors": [
                    {
                        "name": "m",
                        "label": "毛利率",
                        "kind": "column",
                        "column_field_id": f["secret_margin"]["id"],
                    }
                ],
            },
            "status": "ACTIVE",
        },
    )
    assert forbidden_resp.status_code == 400
    assert forbidden_resp.json()["error"]["code"] == "FORBIDDEN"

    # 3. AI / heuristic formula drafting returns valid DRAFT decomposition (UV * CVR * AOV)
    draft_resp = client.post(
        f"/api/v1/datasets/{dataset_id}/metrics/draft-formula",
        headers=headers,
        json={
            "table_id": table_id,
            "metric_name": "GMV",
            "total_field_id": f["gmv"]["id"],
        },
    )
    assert draft_resp.status_code == 200
    draft_body = draft_resp.json()
    assert draft_body["status"] == "DRAFT"
    assert draft_body["formula_type"] == "MULTIPLICATIVE"
    assert len(draft_body["decomposition"]["factors"]) >= 3
    dim_fids = {d["field_id"] for d in draft_body["attribution_dimensions"]}
    assert f["category"]["id"] in dim_fids or f["channel"]["id"] in dim_fids

    # 4. Save & activate confirmed GMV = UV * (orders / uv) * (gmv / orders)
    ok_resp = client.post(
        f"/api/v1/datasets/{dataset_id}/metrics",
        headers=headers,
        json={
            "name": "GMV",
            "table_id": table_id,
            "aggregation": "SUM",
            "field_id": f["gmv"]["id"],
            "formula_type": "MULTIPLICATIVE",
            "decomposition": draft_body["decomposition"],
            "attribution_dimensions": draft_body["attribution_dimensions"],
            "default_time_field_id": f["biz_month"]["id"],
            "status": "ACTIVE",
        },
    )
    assert ok_resp.status_code == 201
    created = ok_resp.json()
    assert created["formula_type"] == "MULTIPLICATIVE"
    assert created["status"] == "ACTIVE"


def test_lmdi_and_shapley_zero_boundary_exact_convergence_ac65() -> None:
    # Strict positive -> LMDI
    base = {"uv": 1000.0, "cvr": 0.05, "aov": 200.0}  # total = 10,000
    curr = {"uv": 1200.0, "cvr": 0.03, "aov": 220.0}  # total = 7,920 (delta = -2,080)
    contrib_lmdi, method_lmdi = decompose_multiplicative_change(base, curr)
    assert method_lmdi == "LMDI"
    assert abs(sum(contrib_lmdi.values()) - (7920.0 - 10000.0)) < 1e-6

    # Zero-boundary -> Shapley fallback with exact sum and zero exceptions
    base_zero = {"uv": 1000.0, "cvr": 0.0, "aov": 200.0}  # total = 0
    curr_pos = {"uv": 800.0, "cvr": 0.04, "aov": 250.0}  # total = 8,000
    contrib_shap, method_shap = decompose_multiplicative_change(base_zero, curr_pos)
    assert method_shap == "SHAPLEY_FALLBACK"
    assert abs(sum(contrib_shap.values()) - 8000.0) < 1e-6

    # Ratio decomposition -> exact sum to R1 - R0
    ratio_contrib, ratio_method = decompose_ratio_change(100.0, 1000.0, 20.0, 1000.0)
    assert ratio_method == "SHAPLEY_RATIO"
    assert abs(sum(ratio_contrib.values()) - (0.02 - 0.10)) < 1e-6


def test_end_to_end_attribution_diagnosis_tree_sse_and_budgets_ac65(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    monkeypatch,
) -> None:
    class Model:
        def complete_json(self, **kwargs):
            return {"parsed": {"action": "query", "tool": "attribution"}}

    monkeypatch.setitem(app.dependency_overrides, get_llm_client, Model)
    headers_a = _register_and_login(client, mail_sender, "s2_attr_a@example.com")
    headers_b = _register_and_login(client, mail_sender, "s2_attr_b@example.com")

    ds = _import_fluctuation_workbook(client, headers_a)
    dataset_id = ds["id"]
    meta = _activate_fields(client, headers_a, ds, disallow_names={"secret_margin"})
    table_id = meta["table"]["id"]
    f = meta["fields"]

    # Create ACTIVE GMV multiplicative metric
    m_resp = client.post(
        f"/api/v1/datasets/{dataset_id}/metrics",
        headers=headers_a,
        json={
            "name": "GMV",
            "table_id": table_id,
            "aggregation": "SUM",
            "field_id": f["gmv"]["id"],
            "formula_type": "MULTIPLICATIVE",
            "decomposition": {
                "total_field_id": f["gmv"]["id"],
                "factors": [
                    {"name": "uv", "label": "访客数", "kind": "column", "column_field_id": f["uv"]["id"]},
                    {
                        "name": "cvr",
                        "label": "转化率",
                        "kind": "ratio",
                        "numerator_field_id": f["orders"]["id"],
                        "denominator_field_id": f["uv"]["id"],
                    },
                    {
                        "name": "aov",
                        "label": "客单价",
                        "kind": "ratio",
                        "numerator_field_id": f["gmv"]["id"],
                        "denominator_field_id": f["orders"]["id"],
                    },
                ],
            },
            "attribution_dimensions": [
                {"field_id": f["category"]["id"], "label": "品类", "perspective": "goods"},
                {"field_id": f["channel"]["id"], "label": "渠道", "perspective": "place"},
            ],
            "default_time_field_id": f["biz_month"]["id"],
            "status": "ACTIVE",
        },
    )
    assert m_resp.status_code == 201

    sess = client.post(
        "/api/v1/sessions",
        headers=headers_a,
        json={"dataset_id": dataset_id, "title": "GMV 下降归因"},
    )
    assert sess.status_code == 201
    session_id = sess.json()["id"]

    stream_resp = client.post(
        "/api/v1/query/stream",
        headers=headers_a,
        json={
            "session_id": session_id,
            "dataset_id": dataset_id,
            "question": "2026-11 相比 2026-10 为什么 GMV 下降了？",
            "client_request_id": "attr-req-1",
        },
    )
    assert stream_resp.status_code == 200
    raw_text = stream_resp.text
    for forbidden in ('"S0"', '"S1"', '"S2"', '"S3"', '"strategy"'):
        assert forbidden not in raw_text

    events = _parse_sse_events(raw_text)
    ev_names = [e["event"] for e in events]
    assert "attribution.node" in ev_names, f"Unexpected events: {events}"
    assert "result" in ev_names
    assert "trace.summary" in ev_names

    result_ev = next(e["data"] for e in events if e["event"] == "result")
    diag = result_ev.get("diagnosis_tree")
    assert diag is not None
    assert diag["max_depth_reached"] <= 3
    assert diag["sql_count"] <= 12

    root = diag["root"]
    # Oct GMV = 80,000, Nov GMV = 36,400 => delta = -43,600
    assert root["base_value"] == 80000.0
    assert root["curr_value"] == 36400.0
    assert abs(root["delta"] - (-43600.0)) < 1e-4

    # CVR factor should be flagged as primary driver
    factors = root["children"]
    assert len(factors) == 3
    primary_factors = [c for c in factors if c["is_primary_driver"]]
    assert len(primary_factors) == 1
    assert primary_factors[0]["name"] == "cvr"

    # Under CVR factor, 3C category should be the top negative slice driver
    slices = primary_factors[0]["children"]
    assert len(slices) >= 1
    assert any("3C" in s["label"] and s["delta"] < 0 for s in slices)
    top_slice = max(slices, key=lambda s: abs(s["contribution"]))
    assert "3C" in top_slice["label"]

    # Persistence on GET /sessions/{session_id} and GET /query/turns/{turn_id}/trace
    sess_detail = client.get(f"/api/v1/sessions/{session_id}", headers=headers_a)
    assert sess_detail.status_code == 200
    turn_payload = sess_detail.json()["turns"][0]
    assert turn_payload["diagnosis_tree"]["metric_name"] == "GMV"

    turn_id = result_ev["turn_id"]
    trace_resp = client.get(f"/api/v1/query/turns/{turn_id}/trace", headers=headers_a)
    assert trace_resp.status_code == 200
    trace_json = trace_resp.json()
    assert trace_json["routed_agent"] == "AnalysisAgent"
    assert trace_json["diagnosis_tree"]["sql_count"] <= 12

    # Cross-owner isolation -> 404
    denied_trace = client.get(f"/api/v1/query/turns/{turn_id}/trace", headers=headers_b)
    assert denied_trace.status_code == 404


    class NoModel:
        def complete_json(self, **kwargs):
            raise AssertionError("explicit mode must not ask the model to choose a tool")

    monkeypatch.setitem(app.dependency_overrides, get_llm_client, NoModel)

    def compare(question, request_id):
        resp = client.post("/api/v1/query/stream", headers=headers_a, json={
            "session_id": session_id, "dataset_id": dataset_id, "analysis_mode": "attribution",
            "question": question, "client_request_id": request_id,
        })
        assert resp.status_code == 200, resp.text
        return _parse_sse_events(resp.text)

    scoped = compare("2026-10 相比 2026-11 GMV，channel=App", "explicit-filtered")
    tree = next(e["data"]["diagnosis_tree"] for e in scoped if e["event"] == "result")
    assert tree["base_period"] == "2026-11" and tree["curr_period"] == "2026-10"
    assert tree["root"]["base_value"] == 20400 and tree["root"]["curr_value"] == 60000
    missing = compare("2026-12 相比 2026-10 GMV", "explicit-missing")
    assert not any(e["event"] == "result" for e in missing)
    assert "2026-12" in str(next(e["data"] for e in missing if e["event"] == "error"))


def test_invalid_period_pairs_and_pareto_threshold():
    from app.modules.query.attribution.engine import comparison_periods
    from app.modules.query.sandbox.runner import build_builtin_analysis_script

    last = ("2024-01", "2024-03")
    assert comparison_periods("只看华东", inherited=last) == last
    assert comparison_periods("2025-03 相比 2025-01", inherited=last) == ("2025-01", "2025-03")
    assert comparison_periods("2025年1月相比2025年2月") == ("2025-02", "2025-01")
    assert comparison_periods("2025/2/1 相比 2025/1/1") == ("2025-01-01", "2025-02-01")
    for question in ("2025-01", "2025-01 和 2025-01", "2025-01 和 2025-03-02", "2025-01 2025-02 2025-03"):
        with pytest.raises(AppError):
            comparison_periods(question)
    rows = [{"city": name, "gmv": v} for name, v in zip("ABC", [60, 25, 15])]
    _, code = build_builtin_analysis_script("", ["city", "gmv"], rows, statistic="pareto")
    out = run_sandbox_analysis(code=code, rows=rows)
    assert [r["帕累托分层"][0] for r in out["rows"]] == ["A", "A", "B"]
    assert "85.0%" in out["summary"]
    with pytest.raises(AppError):
        build_builtin_analysis_script("", ["city", "gmv"], [{"city": "A", "gmv": -1}], statistic="pareto")
    _, code = build_builtin_analysis_script("", ["city", "gmv"], rows, statistic="quantile")
    stats = run_sandbox_analysis(code=code, rows=rows)
    assert stats["analysis_kind"] == "quantile"
    assert next(r["值"] for r in stats["rows"] if "中位数" in r["统计项"]) == 25



def test_python_sandbox_security_and_pareto_analysis_ac66(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    monkeypatch,
) -> None:
    class Model:
        def complete_json(self, **kwargs):
            return {"parsed": {"action": "query", "tool": "statistics"}}

    monkeypatch.setitem(app.dependency_overrides, get_llm_client, Model)
    sample_rows = [
        {"category": "3C", "amount": 8000},
        {"category": "服饰", "amount": 1500},
        {"category": "美妆", "amount": 500},
    ]

    # 1. Malicious scripts blocked by AST guard -> 400 SQL_NOT_ALLOWED
    malicious_payloads = [
        "import os\nresult = {'x': os.getcwd()}",
        "from socket import socket\nresult = {}",
        "f = open('/etc/passwd')\nresult = {'d': f.read()}",
        "x = ().__class__.__base__.__subclasses__()\nresult = {'n': len(x)}",
    ]
    for code in malicious_payloads:
        try:
            run_sandbox_analysis(code=code, rows=sample_rows)
            raise AssertionError(f"Expected AppError for dangerous code: {code}")
        except AppError as exc:
            assert exc.status_code == 400
            assert exc.code == "SQL_NOT_ALLOWED"

    # 2. Row budget (> 5000 rows) -> 422 VALIDATION_ERROR
    too_many_rows = [{"category": f"c_{i}", "amount": i} for i in range(5001)]
    try:
        run_sandbox_analysis(code="result = {'rows': []}", rows=too_many_rows)
        raise AssertionError("Expected row-budget AppError")
    except AppError as exc:
        assert exc.status_code == 422
        assert exc.code == "VALIDATION_ERROR"

    # 3. Infinite loop timeout -> 504 QUERY_TIMEOUT
    try:
        run_sandbox_analysis(
            code="while True:\n    pass\nresult = {'rows': []}",
            rows=sample_rows,
            timeout_seconds=1,
        )
        raise AssertionError("Expected timeout AppError")
    except AppError as exc:
        assert exc.status_code == 504
        assert exc.code == "QUERY_TIMEOUT"

    # 4. Legitimate Pareto & quantile computation succeeds
    pareto_out = run_sandbox_analysis(
        code="result = pareto_analysis(rows, 'category', 'amount')",
        rows=sample_rows,
    )
    assert pareto_out["analysis_kind"] == "pareto"
    assert pareto_out["rows"][0]["category"] == "3C"
    assert pareto_out["rows"][0]["帕累托分层"].startswith("A类")

    # 5. End-to-end SSE deep_analysis execution (sandbox.completed + persisted sandbox_summary)
    headers = _register_and_login(client, mail_sender, "s2_sandbox@example.com")
    ds = _import_fluctuation_workbook(client, headers, name="帕累托分析数据集")
    dataset_id = ds["id"]
    meta_sbx = _activate_fields(client, headers, ds, disallow_names={"secret_margin"})
    f_sbx = meta_sbx["fields"]
    m_sbx = client.post(
        f"/api/v1/datasets/{dataset_id}/metrics",
        headers=headers,
        json={
            "name": "GMV",
            "table_id": meta_sbx["table"]["id"],
            "aggregation": "SUM",
            "field_id": f_sbx["gmv"]["id"],
            "status": "ACTIVE",
        },
    )
    assert m_sbx.status_code == 201

    sess = client.post(
        "/api/v1/sessions",
        headers=headers,
        json={"dataset_id": dataset_id, "title": "帕累托二八分析"},
    )
    assert sess.status_code == 201
    session_id = sess.json()["id"]

    stream_resp = client.post(
        "/api/v1/query/stream",
        headers=headers,
        json={
            "session_id": session_id,
            "dataset_id": dataset_id,
            "question": "按 category 统计 GMV 并做帕累托二八分析",
            "client_request_id": "sbx-req-1",
        },
    )
    assert stream_resp.status_code == 200
    events = _parse_sse_events(stream_resp.text)
    ev_names = [e["event"] for e in events]
    assert "sandbox.completed" in ev_names, f"Unexpected events: {events}"
    assert "result" in ev_names
    assert "trace.summary" in ev_names

    result_ev = next(e["data"] for e in events if e["event"] == "result")
    assert result_ev["sandbox_summary"]["analysis_kind"] == "pareto"
    assert "帕累托分层" in {col["name"] for col in result_ev["schema"]}
    assert result_ev["preview_rows"][0]["累计占比(%)"] >= 50.0

    sess_detail = client.get(f"/api/v1/sessions/{session_id}", headers=headers)
    assert sess_detail.status_code == 200
    assert sess_detail.json()["turns"][0]["sandbox_summary"]["analysis_kind"] == "pareto"

    trace_resp = client.get(f"/api/v1/query/turns/{result_ev['turn_id']}/trace", headers=headers)
    assert trace_resp.status_code == 200
    assert trace_resp.json()["routed_agent"] == "AnalysisAgent"
    assert trace_resp.json()["sandbox_summary"]["analysis_kind"] == "pareto"
