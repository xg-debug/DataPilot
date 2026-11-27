from __future__ import annotations

import json
import re
import threading
import time
import uuid
from typing import Any, Dict, List, Tuple
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.modules.identity.mailer import InMemoryMailSender
from app.modules.identity.models import AppUser
from app.modules.workers.events import InMemoryTaskEventBus
from app.modules.workers.models import BackgroundTask
from app.modules.workers.service import (
    create_background_task,
    update_task_progress,
)
from app.modules.workers.tasks import run_tracked_stages


def _register_activate_and_login(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    email: str,
    password: str = "StrongPass123",
) -> Tuple[str, uuid.UUID]:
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
    return str(login.json()["access_token"]), uuid.UUID(str(login.json()["user"]["id"]))


def _parse_sse_events(body: str) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    for block in body.split("\n\n"):
        lines = [line for line in block.splitlines() if line and not line.startswith(":")]
        if not lines:
            continue
        item: Dict[str, Any] = {}
        for line in lines:
            if line.startswith("id: "):
                item["id"] = line[4:]
            elif line.startswith("event: "):
                item["event"] = line[7:]
            elif line.startswith("data: "):
                item["data"] = json.loads(line[6:])
        if item:
            events.append(item)
    return events


def test_task_creation_idempotency_list_and_cross_user_isolation(
    client: TestClient,
    db_session: Session,
    mail_sender: InMemoryMailSender,
    task_event_bus: InMemoryTaskEventBus,
) -> None:
    token_a, user_a_id = _register_activate_and_login(client, mail_sender, "worker-a@example.com")
    token_b, _user_b_id = _register_activate_and_login(client, mail_sender, "worker-b@example.com")
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    task1, created1 = create_background_task(
        db_session,
        task_event_bus,
        owner_id=user_a_id,
        task_type="IMPORT_DATASET",
        idempotency_key="import-key-1",
    )
    task2, created2 = create_background_task(
        db_session,
        task_event_bus,
        owner_id=user_a_id,
        task_type="IMPORT_DATASET",
        idempotency_key="import-key-1",
    )
    assert created1 is True
    assert created2 is False
    assert task1.id == task2.id

    list_a = client.get("/api/v1/tasks", headers=headers_a)
    assert list_a.status_code == 200
    assert list_a.json()["total"] == 1
    assert list_a.json()["items"][0]["id"] == str(task1.id)

    # User B cannot list, get, stream, or cancel User A's task
    list_b = client.get("/api/v1/tasks", headers=headers_b)
    assert list_b.status_code == 200
    assert list_b.json()["total"] == 0
    assert client.get(f"/api/v1/tasks/{task1.id}", headers=headers_b).status_code == 404
    assert client.get(f"/api/v1/tasks/{task1.id}/events", headers=headers_b).status_code == 404
    assert client.post(f"/api/v1/tasks/{task1.id}/cancel", headers=headers_b).status_code == 404


def test_sse_streams_live_worker_progress_and_recovers_after_disconnect_ac37(
    client: TestClient,
    test_engine: Engine,
    db_session: Session,
    mail_sender: InMemoryMailSender,
    task_event_bus: InMemoryTaskEventBus,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "task_sse_poll_ms", 40)
    token, user_id = _register_activate_and_login(client, mail_sender, "sse-user@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    dataset_id = uuid.uuid4()

    task, _ = create_background_task(
        db_session,
        task_event_bus,
        owner_id=user_id,
        dataset_id=dataset_id,
        task_type="IMPORT_DATASET",
        payload_json={"filename": "orders.xlsx"},
    )
    task_id = str(task.id)
    session_factory = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)

    # Simulate client leaving page early (only receives initial QUEUED + stage 20 via stream)
    update_task_progress(
        db_session,
        task_event_bus,
        task.id,
        status_value="RUNNING",
        progress=20,
        stage_message="正在校验文件编码与结构",
    )

    with session_factory() as worker_db:
        # Advance remaining stages asynchronously while SSE client connects from Last-Event-ID
        def _finish_in_background() -> None:
            time.sleep(0.08)
            run_tracked_stages(
                task_id,
                stages=[(65, "正在写入版本化物理表"), (90, "正在生成字段统计")],
                result={"dataset_id": str(dataset_id)},
                stage_delay_seconds=0.03,
                db_session_factory=session_factory,
                event_bus=task_event_bus,
            )

        bg_thread = threading.Thread(target=_finish_in_background, daemon=True)
        bg_thread.start()

        # Resume after the first two stream entries (id 1-0 was QUEUED, 2-0 was progress=20)
        with client.stream(
            "GET",
            f"/api/v1/tasks/{task_id}/events",
            headers={**headers, "Last-Event-ID": "2-0"},
        ) as resp:
            assert resp.status_code == 200
            raw_sse = resp.read().decode("utf-8")

        bg_thread.join(timeout=5.0)
        assert worker_db.scalar(select(BackgroundTask).where(BackgroundTask.id == task.id)) is not None

    events = _parse_sse_events(raw_sse)
    event_names = [ev["event"] for ev in events]
    assert event_names[0] == "snapshot"
    assert "progress" in event_names
    assert event_names[-1] == "done"
    assert events[-1]["data"]["status"] == "SUCCEEDED"
    assert events[-1]["data"]["progress"] == 100

    # AC-37 cold-recovery: even if Redis stream expires/clears after user left page,
    # reconnecting recovers authoritative SUCCEEDED state from PostgreSQL and closes cleanly
    task_event_bus.clear(task_id)
    with client.stream("GET", f"/api/v1/tasks/{task_id}/events", headers=headers) as cold_resp:
        assert cold_resp.status_code == 200
        cold_events = _parse_sse_events(cold_resp.read().decode("utf-8"))

    assert [ev["event"] for ev in cold_events] == ["snapshot", "done"]
    assert cold_events[0]["data"]["status"] == "SUCCEEDED"
    assert cold_events[0]["data"]["progress"] == 100
    assert cold_events[1]["data"]["result_json"]["dataset_id"] == str(dataset_id)


def test_task_cancellation_and_failure_persistence(
    client: TestClient,
    test_engine: Engine,
    db_session: Session,
    mail_sender: InMemoryMailSender,
    task_event_bus: InMemoryTaskEventBus,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "task_sse_poll_ms", 40)
    token, user_id = _register_activate_and_login(client, mail_sender, "cancel-user@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    session_factory = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)

    # 1. Cancellation prevents subsequent stages from completing
    cancel_task_row, _ = create_background_task(
        db_session,
        task_event_bus,
        owner_id=user_id,
        task_type="EXPORT_RESULT",
    )
    cancel_resp = client.post(f"/api/v1/tasks/{cancel_task_row.id}/cancel", headers=headers)
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "CANCELLED"

    # Idempotent second cancel
    cancel_again = client.post(f"/api/v1/tasks/{cancel_task_row.id}/cancel", headers=headers)
    assert cancel_again.status_code == 200
    assert cancel_again.json()["status"] == "CANCELLED"

    outcome = run_tracked_stages(
        str(cancel_task_row.id),
        stages=[(50, "should-not-run")],
        result={"export_job_id": "exp-1"},
        db_session_factory=session_factory,
        event_bus=task_event_bus,
    )
    assert outcome["status"] == "CANCELLED"

    # 2. Worker exception persists FAILED + TASK_FAILED and SSE delivers terminal state
    failed_task_row, _ = create_background_task(
        db_session,
        task_event_bus,
        owner_id=user_id,
        task_type="REFRESH_SCHEMA",
    )

    def _boom(_progress: int, _msg: str) -> None:
        raise RuntimeError("simulated source connection timeout")

    with pytest.raises(RuntimeError):
        run_tracked_stages(
            str(failed_task_row.id),
            stages=[(30, "connecting")],
            result={"dataset_id": "ds-1"},
            db_session_factory=session_factory,
            event_bus=task_event_bus,
            stage_hook=_boom,
        )

    status_resp = client.get(f"/api/v1/tasks/{failed_task_row.id}", headers=headers)
    assert status_resp.status_code == 200
    assert status_resp.json()["status"] == "FAILED"
    assert status_resp.json()["error_code"] == "TASK_FAILED"

    with client.stream("GET", f"/api/v1/tasks/{failed_task_row.id}/events", headers=headers) as err_sse:
        err_events = _parse_sse_events(err_sse.read().decode("utf-8"))
    assert [ev["event"] for ev in err_events] == ["snapshot", "done"]
    assert err_events[0]["data"]["status"] == "FAILED"
    assert err_events[0]["data"]["error_code"] == "TASK_FAILED"


def test_user_cannot_read_other_users_task_details_even_with_valid_id(
    client: TestClient,
    db_session: Session,
    mail_sender: InMemoryMailSender,
    task_event_bus: InMemoryTaskEventBus,
) -> None:
    token_a, _ = _register_activate_and_login(client, mail_sender, "iso-a@example.com")
    _token_b, user_b_id = _register_activate_and_login(client, mail_sender, "iso-b@example.com")
    task_b, _ = create_background_task(
        db_session,
        task_event_bus,
        owner_id=user_b_id,
        task_type="BUILD_EMBEDDINGS",
    )
    resp = client.get(
        f"/api/v1/tasks/{task_b.id}/events",
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert resp.status_code == 404
    assert AppUser is not None
