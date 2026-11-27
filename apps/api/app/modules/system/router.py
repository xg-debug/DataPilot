from __future__ import annotations

from fastapi import APIRouter

from app.core.config import get_settings

router = APIRouter(prefix="/system", tags=["system"])


@router.get("/limits")
async def get_system_limits() -> dict:
    """Expose non-secret configurable resource limits (D-06 / P-10)."""
    settings = get_settings()
    return {
        "max_active_query_per_user": settings.max_active_query_per_user,
        "sql_timeout_seconds": settings.sql_timeout_seconds,
        "query_timeout_seconds": settings.query_timeout_seconds,
        "upload_max_mb": settings.upload_max_mb,
        "import_max_sheets": settings.import_max_sheets,
        "import_max_rows_per_table": settings.import_max_rows_per_table,
        "import_max_total_rows": settings.import_max_total_rows,
        "import_timeout_seconds": settings.import_timeout_seconds,
        "result_initial_rows": settings.result_initial_rows,
        "export_max_rows": settings.export_max_rows,
        "max_sql_repairs": settings.max_sql_repairs,
        "max_react_tool_batches": settings.max_react_tool_batches,
        "few_shot_top_k": settings.few_shot_top_k,
    }
