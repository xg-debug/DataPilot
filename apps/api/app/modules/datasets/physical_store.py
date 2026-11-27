from __future__ import annotations

import uuid
from typing import Dict, List, Optional, Sequence

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Date,
    DateTime,
    Double,
    MetaData,
    Table,
    Text,
    func,
    inspect,
    select,
    text,
)
from sqlalchemy.engine import Engine

from app.modules.datasets.file_parser import ColumnType, ParsedTable


def _sqlalchemy_type_for(col_type: ColumnType):
    if col_type == "BOOLEAN":
        return Boolean()
    if col_type == "BIGINT":
        return BigInteger()
    if col_type == "DOUBLE":
        return Double()
    if col_type == "DATE":
        return Date()
    if col_type == "TIMESTAMP":
        return DateTime(timezone=False)
    return Text()


def build_physical_table_name(
    dataset_id: uuid.UUID,
    revision: int,
    table_index: int,
    logical_name: str,
    dialect_name: str,
) -> tuple[Optional[str], str]:
    """Return (schema_or_none, table_name) isolated per dataset version."""
    short_id = dataset_id.hex[:8]
    base_name = f"ds_{short_id}_v{revision}_{table_index}_{logical_name}"[:58]
    if dialect_name == "postgresql":
        return "imported", base_name
    return None, f"imported__{base_name}"[:63]


def materialize_version_tables(
    engine: Engine,
    dataset_id: uuid.UUID,
    revision: int,
    tables: Sequence[ParsedTable],
) -> List[Dict[str, str]]:
    """Create and populate isolated physical tables for a DatasetVersion (D-02 / P-08)."""
    dialect_name = engine.dialect.name
    metadata = MetaData()
    manifest: List[Dict[str, str]] = []

    if dialect_name == "postgresql":
        with engine.begin() as conn:
            conn.execute(text("CREATE SCHEMA IF NOT EXISTS imported"))

    created_tables: List[Table] = []
    try:
        for idx, parsed in enumerate(tables):
            schema_name, physical_name = build_physical_table_name(
                dataset_id, revision, idx, parsed.logical_name, dialect_name
            )
            cols = [
                Column(col.physical_name, _sqlalchemy_type_for(col.data_type), nullable=True)
                for col in parsed.columns
            ]
            sa_table = Table(physical_name, metadata, *cols, schema=schema_name)
            created_tables.append(sa_table)
            manifest.append(
                {
                    "logical_name": parsed.logical_name,
                    "physical_schema": schema_name or "main",
                    "physical_name": physical_name,
                }
            )

        metadata.create_all(bind=engine)

        with engine.begin() as conn:
            for sa_table, parsed in zip(created_tables, tables):
                if not parsed.rows:
                    continue
                batch_size = 500
                for start in range(0, len(parsed.rows), batch_size):
                    conn.execute(sa_table.insert(), parsed.rows[start : start + batch_size])
        return manifest
    except Exception:
        # Clean up any partially materialized tables on failure
        drop_physical_tables(
            engine,
            manifest_entries=manifest,
        )
        raise


def drop_physical_tables(
    engine: Engine,
    *,
    manifest_entries: Sequence[Dict[str, str]],
) -> None:
    """Drop physical version tables safely if they exist."""
    dialect_name = engine.dialect.name
    with engine.begin() as conn:
        for item in manifest_entries:
            physical_name = item["physical_name"]
            physical_schema = item.get("physical_schema")
            if dialect_name == "postgresql" and physical_schema and physical_schema != "main":
                qualified = f'"{physical_schema}"."{physical_name}"'
            else:
                qualified = f'"{physical_name}"'
            conn.execute(text(f"DROP TABLE IF EXISTS {qualified}"))


def physical_table_exists(
    engine: Engine,
    physical_schema: str,
    physical_name: str,
) -> bool:
    inspector = inspect(engine)
    schema = None if engine.dialect.name == "sqlite" or physical_schema == "main" else physical_schema
    return bool(inspector.has_table(physical_name, schema=schema))


def count_physical_rows(
    engine: Engine,
    physical_schema: str,
    physical_name: str,
) -> int:
    metadata = MetaData()
    schema = None if engine.dialect.name == "sqlite" or physical_schema == "main" else physical_schema
    tbl = Table(physical_name, metadata, autoload_with=engine, schema=schema)
    with engine.connect() as conn:
        count = conn.execute(select(func.count()).select_from(tbl)).scalar_one()
        return int(count)
