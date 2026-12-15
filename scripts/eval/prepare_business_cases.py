"""Freeze business answers from the checked-in UCI workbook, independent of model SQL.

Reference queries run only in an isolated in-memory SQLite database. Neither these
queries nor their results are passed to the system under evaluation.
"""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from openpyxl import load_workbook

HERE = Path(__file__).resolve().parent
OUTPUT = HERE / "golden_uci_business.json"


def build_suite():
    suite = json.loads((HERE / "golden_uci_multitable_complex.json").read_text())
    suite["suite_name"] = "uci_business_outcomes_v2"
    suite["cases"] = []
    book = load_workbook(HERE.parents[1] / suite["dataset_file"], read_only=True, data_only=True)
    with closing(book), closing(sqlite3.connect(":memory:")) as db:
        for sheet in book:
            rows = iter(sheet.values)
            columns = next(rows)
            db.execute(f'CREATE TABLE "{sheet.title}" ({",".join(columns)})')
            db.executemany(f'INSERT INTO "{sheet.title}" VALUES ({",".join("?" for _ in columns)})', rows)
        db.execute("CREATE INDEX by_invoice ON FactOrderLine(invoice_no)")
        db.execute("CREATE INDEX by_sku ON DimProduct(stock_code)")
        build_cases(db, suite["cases"])
    return suite


def build_cases(db, cases):
    def add(key, question, sql, *, tags=(), group=None, previous=None, column="gmv"):
        rows = db.execute(sql).fetchall()
        assert len(rows) == 1 and rows[0][0] is not None, key
        amount = round(rows[0][0], 2)
        assert amount > 0, key
        target = {"column": column, "expected_value": amount, "tolerance_pct": 0}
        if group:
            target.update(match_column=group[0], match_value=group[1])
        checks = ["join"] if "multi_table" in tags else []
        cases.append({
            "id": key, "question": question, "intent_type": "data_query",
            "category": "零售经营", "tags": list(tags), "expected_rule_required": True,
            "expected_sql_must_contain": checks, "expected_numeric_target": target,
            "previous_case_id": previous,
        })

    header = "FROM FactOrderHeader h"
    line = "FROM FactOrderLine l"
    completed = "h.order_status='COMPLETED'"
    item = "l.order_status='COMPLETED'"
    customer = "JOIN DimCustomer c ON c.customer_id=h.customer_id"
    product = "JOIN DimProduct p ON p.stock_code=l.stock_code"
    for segment in ("VIP", "CORE"):
        add("buyer_"+segment.lower(), f"按客户层级看已完成订单的订单头GMV，{segment} 客户贡献了多少？",
            f"SELECT SUM(h.invoice_total_gmv) {header} {customer} WHERE {completed} AND c.segment='{segment}'",
            tags=["multi_table","consistency"], group=("segment",segment))
    for category in ("HOME_DECOR", "KITCHEN_DINING"):
        add("sku_"+category.lower(), f"按商品品类看已完成的明细GMV，{category} 是多少？",
            f"SELECT SUM(l.line_gmv) {line} {product} WHERE {item} AND p.category='{category}'",
            tags=["multi_table","consistency"], group=("category",category))

    # Semi-join is the independent reference. One qualifying invoice counts once.
    for category in ("HOME_DECOR","BAGS_ACCESSORIES"):
        qualifying = f""" {header} WHERE {completed} AND EXISTS
            (SELECT 1 {line} {product} WHERE {item} AND l.invoice_no=h.invoice_no AND p.category='{category}')"""
        for measure, expression, name in [
            ("orders","COUNT(*)","不同订单一共有多少单"),
            ("gmv","SUM(h.invoice_total_gmv)","整单金额合计是多少，同一个订单的金额只算一次"),
        ]:
            add(f"basket_{category.lower()}_{measure}",
                f"在已完成订单中，包含 {category} 商品的{name}？",
                f"SELECT {expression} {qualifying}", column=measure, tags=["multi_table","dedup"])

    for country in ("Germany","France"):
        add("filter_"+country.lower(),f"2011 年 7 月到 11 月（含首尾月），{country} 单笔金额至少 500 的已完成订单，订单头GMV合计多少？",
            f"""SELECT SUM(h.invoice_total_gmv) {header} WHERE {completed} AND country='{country}'
            AND biz_month BETWEEN '2011-07' AND '2011-11' AND invoice_total_gmv>=500""", tags=["filters"])
    for segment in ("VIP","CORE"):
        add("segment_"+segment.lower(),f"2011 年上半年，英国（United Kingdom）{segment} 客户的已完成订单中，单笔满 100 的一共有多少单？",
            f"""SELECT COUNT(*) {header} {customer} WHERE {completed} AND h.country='United Kingdom'
            AND h.biz_month BETWEEN '2011-01' AND '2011-06' AND c.segment='{segment}' AND h.invoice_total_gmv>=100""",
            column="orders", tags=["multi_table","filters"])

    for region in ("Europe","Overseas"):
        add("share_"+region.lower(),f"按国家月报统计已完成 GMV，{region} 占所有区域合计的百分之几？请给出两位小数。",
            f"""SELECT 100.0*SUM(CASE WHEN region='{region}' THEN gmv ELSE 0 END)/SUM(gmv)
            FROM MonthlyCountrySales WHERE order_status='COMPLETED'""",
            tags=["consistency"], group=("region",region), column="share_pct")

    for country, replacement in [("Germany","France"), ("France","Germany")]:
        prev = None
        for turn, (question, location, month) in enumerate([
            (f"根据国家月报，2011 年 10 月 {country} 的已完成 GMV 是多少？",country,"2011-10"),
            ("只把月份换成 11 月呢？",country,"2011-11"),
            (f"保持这个月份和口径，改看 {replacement} 呢？",replacement,"2011-11"),
        ],1):
            key = f"conversation_{country.lower()}_{turn}"
            add(key, question, f"""SELECT SUM(gmv) FROM MonthlyCountrySales WHERE order_status='COMPLETED'
                AND country='{location}' AND biz_month='{month}'""", previous=prev, tags=["filters"])
            prev = key


if __name__ == "__main__":
    suite = build_suite()
    OUTPUT.write_text(json.dumps(suite, ensure_ascii=False, indent=2)+"\n")
    print(f"Verified {len(suite['cases'])} reference results")
