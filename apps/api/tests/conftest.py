from __future__ import annotations

import os
from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.database import Base, create_db_engine, get_db
from app.core.rate_limit import InMemoryRateLimiter, get_rate_limiter
from app.core.storage import InMemoryObjectStorage, get_object_storage
from app.main import app
from app.modules.datasets import models as _dataset_models  # noqa: F401
from app.modules.datasets.mysql_inspector import InMemoryMySQLInspector, get_mysql_inspector
from app.modules.identity.mailer import InMemoryMailSender, get_mail_sender
from app.modules.semantics import models as _semantic_models  # noqa: F401
from app.modules.workers.events import InMemoryTaskEventBus, get_task_event_bus


@pytest.fixture()
def test_db_url(tmp_path: Path) -> str:
    override = os.environ.get("TEST_DATABASE_URL")
    if override:
        return override
    db_path = tmp_path / "test_datapilot.db"
    return f"sqlite:///{db_path.as_posix()}"


@pytest.fixture()
def test_engine(test_db_url: str) -> Generator[Engine, None, None]:
    engine = create_db_engine(test_db_url)
    if test_db_url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    Base.metadata.create_all(bind=engine)
    try:
        yield engine
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture()
def db_session(test_engine: Engine) -> Generator[Session, None, None]:
    testing_session_local = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)
    session = testing_session_local()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def mail_sender() -> InMemoryMailSender:
    return InMemoryMailSender()


@pytest.fixture()
def rate_limiter() -> InMemoryRateLimiter:
    return InMemoryRateLimiter()


@pytest.fixture()
def object_storage() -> InMemoryObjectStorage:
    return InMemoryObjectStorage()


@pytest.fixture()
def task_event_bus() -> InMemoryTaskEventBus:
    return InMemoryTaskEventBus()


@pytest.fixture()
def mysql_inspector() -> InMemoryMySQLInspector:
    return InMemoryMySQLInspector()


@pytest.fixture()
def client(
    test_engine: Engine,
    mail_sender: InMemoryMailSender,
    rate_limiter: InMemoryRateLimiter,
    object_storage: InMemoryObjectStorage,
    task_event_bus: InMemoryTaskEventBus,
    mysql_inspector: InMemoryMySQLInspector,
) -> Generator[TestClient, None, None]:
    testing_session_local = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)

    def _override_get_db() -> Generator[Session, None, None]:
        session = testing_session_local()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_mail_sender] = lambda: mail_sender
    app.dependency_overrides[get_rate_limiter] = lambda: rate_limiter
    app.dependency_overrides[get_object_storage] = lambda: object_storage
    app.dependency_overrides[get_task_event_bus] = lambda: task_event_bus
    app.dependency_overrides[get_mysql_inspector] = lambda: mysql_inspector

    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()
