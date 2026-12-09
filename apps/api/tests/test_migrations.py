from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from sqlalchemy import create_engine, inspect

from alembic import command

API_DIR = Path(__file__).resolve().parents[1]


def test_alembic_upgrade_downgrade_reupgrade(tmp_path: Path, monkeypatch) -> None:
    db_file = tmp_path / "alembic_verify.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    cfg = Config(str(API_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(API_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(cfg, "head")
    engine = create_engine(db_url)
    try:
        tables = set(inspect(engine).get_table_names())
        assert {
            "app_user",
            "auth_email_token",
            "auth_refresh_session",
            "background_task",
            "datasource",
            "dataset",
            "dataset_version",
            "dataset_version_ref",
            "dataset_table",
            "dataset_field",
            "table_relation",
            "semantic_term",
            "semantic_rule",
            "semantic_embedding",
            "metric_definition",
            "sql_example",
            "query_session",
            "query_turn",
            "query_attempt",
            "query_trace",
            "query_plan_version",
            "query_clarification",
            "query_execution",
            "query_result",
            "saved_analysis",
            "export_job",
            "query_feedback",
            "alembic_version",
        }.issubset(tables)
    finally:
        engine.dispose()

    command.downgrade(cfg, "base")
    engine = create_engine(db_url)
    try:
        tables_after_downgrade = set(inspect(engine).get_table_names())
        assert "app_user" not in tables_after_downgrade
        assert "auth_email_token" not in tables_after_downgrade
        assert "auth_refresh_session" not in tables_after_downgrade
        assert "background_task" not in tables_after_downgrade
        assert "dataset" not in tables_after_downgrade
        assert "metric_definition" not in tables_after_downgrade
        assert "query_session" not in tables_after_downgrade
        assert "query_result" not in tables_after_downgrade
        assert "saved_analysis" not in tables_after_downgrade
        assert "export_job" not in tables_after_downgrade
        assert "query_feedback" not in tables_after_downgrade
    finally:
        engine.dispose()

    command.upgrade(cfg, "head")
    engine = create_engine(db_url)
    try:
        tables_reupgraded = set(inspect(engine).get_table_names())
        assert {
            "app_user",
            "auth_email_token",
            "auth_refresh_session",
            "background_task",
            "datasource",
            "dataset",
            "dataset_version",
            "dataset_version_ref",
            "dataset_table",
            "dataset_field",
            "table_relation",
            "semantic_term",
            "semantic_rule",
            "semantic_embedding",
            "metric_definition",
            "sql_example",
            "query_session",
            "query_turn",
            "query_attempt",
            "query_trace",
            "query_plan_version",
            "query_clarification",
            "query_execution",
            "query_result",
            "saved_analysis",
            "export_job",
            "query_feedback",
        }.issubset(tables_reupgraded)
    finally:
        engine.dispose()
