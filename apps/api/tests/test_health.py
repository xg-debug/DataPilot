from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app


def test_healthz_returns_ok() -> None:
    client = TestClient(app)
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_system_limits_exposes_budget_defaults() -> None:
    client = TestClient(app)
    resp = client.get("/api/v1/system/limits")
    assert resp.status_code == 200
    body = resp.json()
    assert body["max_active_query_per_user"] == 2
    assert body["upload_max_mb"] == 100
    assert body["result_initial_rows"] == 200
