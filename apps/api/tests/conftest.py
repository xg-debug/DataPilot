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
from app.main import app
from app.modules.identity.mailer import InMemoryMailSender, get_mail_sender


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
def client(
    test_engine: Engine,
    mail_sender: InMemoryMailSender,
    rate_limiter: InMemoryRateLimiter,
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

    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()
