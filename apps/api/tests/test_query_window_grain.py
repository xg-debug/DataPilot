"""Reproduce query shapes from the five-case retail run, without calling a model."""

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from app.core.errors import AppError
from app.modules.query.execution.sql_guard import validate_sql_candidate


@pytest.fixture(scope="module")
def retail():
    path = (
        Path(__file__).resolve().parents[3] / "scripts/eval/data/uci_multitable_warehouse_real.xlsx"
    )
    book = load_workbook(path, read_only=True, data_only=True)
    db = sqlite3.connect(":memory:")
    ctx = SimpleNamespace(
        dialect="sqlite",
        tables_by_id={},
        allowed_fields_by_id={},
        allowed_fields_by_table={},
        metrics_by_id={"sales": {"aggregation": "SUM", "field_id": "MonthlyCountrySales.gmv"}},
        forbidden_fields=[],
        relations_by_id={},
        rules=[],
    )
    try:
        for name in (
            "MonthlyCountrySales",
            "FactOrderHeader",
            "DimMonth",
            "FactOrderLine",
            "DimProduct",
        ):
            rows = iter(book[name].values)
            columns = next(rows)
            db.execute(f"CREATE TABLE {name} ({','.join(columns)})")
            db.executemany(f"INSERT INTO {name} VALUES ({','.join('?' for _ in columns)})", rows)
            ctx.tables_by_id[name] = SimpleNamespace(
                id=name, physical_name=name, physical_schema="main"
            )
            ctx.allowed_fields_by_table[name] = []
            for column in columns:
                field = {
                    "table_id": name,
                    "physical_name": column,
                    "display_name": column,
                    "id": f"{name}.{column}",
                }
                ctx.allowed_fields_by_id[f"{name}.{column}"] = field
                ctx.allowed_fields_by_table[name].append(field)
            if "order_status" in columns:
                ctx.rules.append(
                    {
                        "table_id": name,
                        "filter_spec": [
                            {"field_id": f"{name}.order_status", "op": "eq", "value": "COMPLETED"}
                        ],
                    }
                )
        for left, right, key in (
            ("FactOrderHeader", "DimMonth", "biz_month"),
            ("FactOrderLine", "DimProduct", "stock_code"),
        ):
            ctx.relations_by_id[left] = {
                "left_table_id": left,
                "right_table_id": right,
                "join_keys": [
                    {"left_field_id": f"{left}.{key}", "right_field_id": f"{right}.{key}"}
                ],
            }
        ctx.temporary_metrics = {}
        for rel in ctx.relations_by_id.values():
            rel["cardinality"] = "N:1"
        for key, table, field in [
            ("sales", "MonthlyCountrySales", "gmv"),
            ("invoice", "FactOrderHeader", "invoice_total_gmv"),
            ("line", "FactOrderLine", "line_gmv"),
        ]:
            ctx.metrics_by_id[key] = {
                "aggregation": "SUM",
                "name": key,
                "field_id": f"{table}.{field}",
                "table_id": table,
            }
        yield ctx, db
    finally:
        book.close()
        db.close()


@pytest.mark.parametrize(
    "projection, suffix",
    [
        ("country, region, gmv, RANK() OVER (PARTITION BY region ORDER BY gmv DESC)", ""),
        ("biz_month, gmv, SUM(gmv) OVER (ORDER BY biz_month ROWS UNBOUNDED PRECEDING)", ""),
        (
            "region, SUM(gmv), SUM(gmv)*1.0 / SUM(gmv) OVER ()",
            "GROUP BY region HAVING region='Europe'",
        ),
    ],
)
def test_window_rejects_unaggregated_additive_inputs(retail, projection, suffix):
    ctx, _ = retail
    sql = f"SELECT {projection} FROM MonthlyCountrySales WHERE order_status='COMPLETED' {suffix}"
    with pytest.raises(AppError, match="窗口"):
        validate_sql_candidate(sql, {}, ctx, model_query=True, expected_shape="grouped")


@pytest.mark.parametrize(
    "sql, target, expected",
    [
        (
            """SELECT p.category,SUM(l.line_gmv) FROM FactOrderLine l JOIN DimProduct p
    ON l.stock_code=p.stock_code WHERE l.order_status='COMPLETED' AND p.category=:target GROUP BY p.category""",
            "HOME_DECOR",
            433943.99,
        ),
        (
            """SELECT m.biz_quarter,SUM(h.invoice_total_gmv) FROM FactOrderHeader h JOIN DimMonth m
    ON h.biz_month=m.biz_month WHERE h.order_status='COMPLETED' AND m.biz_quarter=:target GROUP BY m.biz_quarter""",
            "2011-Q4",
            1105257.18,
        ),
        (
            """WITH base AS (SELECT region,country,SUM(gmv) AS amount FROM MonthlyCountrySales
    WHERE order_status='COMPLETED' GROUP BY region,country),
    ranked AS (SELECT country,amount,RANK() OVER (PARTITION BY region ORDER BY amount DESC) AS pos FROM base)
    SELECT country,amount FROM ranked WHERE pos<=2 AND country=:target""",
            "EIRE",
            276113.07,
        ),
        (
            """WITH base AS (SELECT biz_month,SUM(gmv) AS amount FROM MonthlyCountrySales
    WHERE order_status='COMPLETED' GROUP BY biz_month),
    running AS (SELECT biz_month,SUM(amount) OVER (ORDER BY biz_month) AS cum_gmv FROM base)
    SELECT biz_month,cum_gmv FROM running WHERE biz_month=:target""",
            "2011-11",
            10027891.86,
        ),
        (
            """WITH base AS (SELECT region,SUM(gmv) AS amount FROM MonthlyCountrySales
    WHERE order_status='COMPLETED' GROUP BY region),
    ratios AS (SELECT region,100.0*amount/NULLIF(SUM(amount) OVER (),0) AS share_pct FROM base)
    SELECT region,share_pct FROM ratios WHERE region=:target""",
            "Europe",
            13.53,
        ),
    ],
)
def test_retail_reference_queries(retail, sql, target, expected):
    ctx, db = retail
    guard = validate_sql_candidate(
        sql, {"target": target}, ctx, model_query=True, expected_shape="scalar"
    )
    rows = db.execute(guard.safe_sql, guard.params).fetchall()
    assert len(rows) == 1 and rows[0][0] == target
    assert rows[0][1] == pytest.approx(expected, abs=0.005)


@pytest.mark.parametrize(
    "metric,dim,operation,focus,expected",
    [
        ("line", "category", "group", "HOME_DECOR", 433943.99),
        ("invoice", "biz_quarter", "group", "2011-Q4", 1105257.18),
        ("sales", "country", "rank", "EIRE", 276113.07),
        ("sales", "biz_month", "cumulative", "2011-11", 10027891.86),
        ("sales", "region", "share", "Europe", 13.53),
    ],
)
def test_generated_calculation(retail, metric, dim, operation, focus, expected):
    from app.modules.query.generators.s0_compiler import S0Compiler
    from app.modules.query.planner.calculation import bind_calculation
    from app.modules.query.schemas import MetricCalculation, ResolvedQueryPlan

    ctx, db = retail
    spec = MetricCalculation(
        operation=operation,
        metric=metric,
        dimension=dim,
        focus=focus,
        partition="region" if operation == "rank" else None,
        top_n=2 if operation == "rank" else None,
    )
    base, refs, dims = bind_calculation(ctx, spec)
    plan = ResolvedQueryPlan(
        dataset_id="retail",
        execution_domain_id="file",
        plan_version=1,
        query_type="aggregation",
        base_table_id=base,
        metric_refs=refs,
        dimensions=dims,
        calculation=spec,
        limit=1,
        join_relation_ids=[base] if base in ctx.relations_by_id else [],
        filters=[{"field_id": base + ".order_status", "op": "eq", "value": "COMPLETED"}],
        schema_revision=1,
        semantic_revision=1,
    )
    assert S0Compiler.supports(plan, ctx)
    candidate = S0Compiler.compile_sql(plan, ctx)
    assert focus not in candidate.sql
    guard = validate_sql_candidate(candidate.sql, candidate.params, ctx)
    rows = db.execute(guard.safe_sql, guard.params).fetchall()
    assert len(rows) == 1
    if operation == "rank":
        assert rows[0][-1] <= 2
    assert rows[0][-2 if operation == "rank" else -1] == pytest.approx(expected, abs=0.005)


def test_header_join_must_not_multiply_amounts(retail):
    ctx, _ = retail
    ctx = SimpleNamespace(**vars(ctx))
    ctx.relations_by_id = {
        "detail": {
            "left_table_id": "FactOrderHeader",
            "right_table_id": "FactOrderLine",
            "cardinality": "1:N",
            "join_keys": [
                {
                    "left_field_id": "FactOrderHeader.invoice_no",
                    "right_field_id": "FactOrderLine.invoice_no",
                }
            ],
        }
    }
    sql = """SELECT SUM({}) FROM FactOrderLine l JOIN FactOrderHeader h
             ON l.invoice_no=h.invoice_no WHERE h.order_status='COMPLETED' AND l.order_status='COMPLETED'"""
    for field in ("h.invoice_total_gmv", "invoice_total_gmv"):
        with pytest.raises(AppError, match="重复计算") as err:
            validate_sql_candidate(sql.format(field), {}, ctx, model_query=True)
        assert err.value.details == {
            "evidence_table": "FactOrderHeader",
            "evidence_tool": "get_relation_info",
        }
    validate_sql_candidate(sql.format("l.line_gmv"), {}, ctx, model_query=True)


def test_summary_targets_explicit_group_only():
    from app.modules.query.chat.evidence import calculation_summary
    from app.modules.query.schemas import MetricCalculation

    plan = SimpleNamespace(
        dimensions=[SimpleNamespace(alias="region")],
        calculation=MetricCalculation(
            operation="share", metric="GMV", dimension="region", output="share_pct"
        ),
    )
    rows = [
        {"region": "UK", "GMV": 8432599.99, "share_pct": 84.09145},
        {"region": "Europe", "GMV": 1356494.39, "share_pct": 13.52721},
    ]
    answer = calculation_summary(plan, rows, "各地区占比，查看 Europe")
    assert "13.53%" in answer and "UK" not in answer
    assert "2 个分组" in calculation_summary(plan, rows, "查看 UK 和 Europe")
