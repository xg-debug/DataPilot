import sqlite3
from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.modules.query.execution.sql_guard import validate_sql_candidate
from app.modules.query.planner.paths import include_bridges
from app.modules.query.planner.service import _find_join_relations


@pytest.fixture
def ctx():
    cols = {
        "plans": ["id", "budget"],
        "days": ["id", "plan_id"],
        "activities": ["id", "day_id"],
        "other": ["id"],
    }
    fields = {f"{t}.{f}": {"physical_name": f, "table_id": t} for t in cols for f in cols[t]}
    relations = {}
    for tid, key, right in [("days", "plan_id", "plans"), ("activities", "day_id", "days")]:
        relations[tid] = {
            "left_table_id": tid,
            "right_table_id": right,
            "cardinality": "N:1",
            "join_keys": [{"left_field_id": f"{tid}.{key}", "right_field_id": f"{right}.id"}],
        }
    return SimpleNamespace(
        dialect="sqlite",
        tables_by_id={
            t: SimpleNamespace(id=t, physical_name=t, physical_schema="main") for t in cols
        },
        allowed_fields_by_id=fields,
        allowed_fields_by_table={
            t: [f for f in fields.values() if f["table_id"] == t] for t in cols
        },
        forbidden_fields=[],
        metrics_by_id={},
        relations_by_id=relations,
        rules=[],
    )


def test_bridge_and_parallel_paths(ctx):
    rels = ctx.relations_by_id
    assert include_bridges({"activities", "plans"}, rels) == {"activities", "days", "plans"}
    assert _find_join_relations("activities", ["plans"], rels) == ["activities", "days"]
    assert _find_join_relations("plans", ["other"], rels) == []
    rels["alternative"] = dict(rels["days"])
    assert _find_join_relations("activities", ["plans"], rels) == []


@pytest.mark.parametrize(
    "measure",
    ["SUM(p.budget)", "SUM(DISTINCT p.budget)", "AVG(p.budget)", "COUNT(p.id)", "COUNT(*)"],
)
@pytest.mark.parametrize("model", [True, False])
def test_guard_parent_measure(ctx, measure, model):
    sql = f"SELECT {measure} FROM plans p JOIN days d ON d.plan_id=p.id"
    with pytest.raises(AppError, match="重复计算"):
        validate_sql_candidate(sql, {}, ctx, model_query=model)


def test_join_key_and_grain(ctx):
    def check(sql):
        return validate_sql_candidate(sql, {}, ctx, model_query=True).safe_sql

    raw = "FROM plans p JOIN days d ON p.id=d.plan_id"
    with pytest.raises(AppError, match="重复计算"):
        check("SELECT SUM(d.id) " + raw + " JOIN activities a ON a.day_id=d.id")
    with pytest.raises(AppError, match="重复计算"):
        check(
            "SELECT SUM(a.id) FROM activities a JOIN days d ON a.day_id=d.id JOIN plans p ON d.plan_id=p.id JOIN days x ON x.plan_id=p.id"
        )
    for bad in ["d.id=p.id", "p.id=d.plan_id OR p.id=d.id", "p.id=d.plan_id AND p.id=d.id"]:
        with pytest.raises(AppError):
            check("SELECT p.id FROM plans p JOIN days d ON " + bad)
    assert validate_sql_candidate("SELECT d.id " + raw, {}, ctx).relation_ids == ("days",)
    db = sqlite3.connect(":memory:")
    db.executescript("""
    CREATE TABLE plans(id INT, budget INT);
    CREATE TABLE days(id INT, plan_id INT);
    INSERT INTO plans VALUES (1,100),(2,100);
    INSERT INTO days VALUES (1,1),(2,1),(3,2);
    """)
    assert db.execute(check("SELECT COUNT(DISTINCT p.id) " + raw)).fetchone() == (2,)
    grouped = """WITH totals AS (SELECT plan_id AS pid, COUNT(*) AS n FROM days GROUP BY plan_id)
        SELECT SUM(p.budget), SUM(t.n) FROM plans p JOIN totals t ON t.pid=p.id"""
    assert db.execute(check(grouped)).fetchone() == (200, 3)
    with pytest.raises(AppError, match="重复计算"):
        check(grouped.replace("GROUP BY plan_id", "GROUP BY plan_id, id"))
    with pytest.raises(AppError):
        check(grouped.replace("t.pid=p.id", "t.n=p.id"))
    db.close()
    ctx.relations_by_id["days"]["join_keys"].append(
        {"left_field_id": "days.id", "right_field_id": "plans.budget"}
    )
    with pytest.raises(AppError):
        check("SELECT d.id " + raw)
    check("SELECT d.id " + raw + " AND d.id=p.budget")


def test_outer_sum_of_repeated_projection(ctx):
    sql = """WITH line AS (SELECT p.budget AS amount, d.id AS day_id
      FROM plans p JOIN days d ON p.id=d.plan_id)
      SELECT SUM(amount) FROM line"""
    with pytest.raises(AppError, match="重复计算"):
        validate_sql_candidate(sql, {}, ctx, model_query=True)
    validate_sql_candidate(sql.replace("SUM(amount)", "COUNT(day_id)"), {}, ctx, model_query=True)
