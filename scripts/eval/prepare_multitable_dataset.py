from __future__ import annotations

import json
import sqlite3
import sys
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook

ROOT_DIR = Path(__file__).resolve().parents[2]
API_DIR = ROOT_DIR / "apps" / "api"
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

RAW_XLSX = ROOT_DIR / "scripts" / "eval" / "data" / "raw" / "Online_Retail.xlsx"
OUT_XLSX = ROOT_DIR / "scripts" / "eval" / "data" / "uci_multitable_warehouse_real.xlsx"
OUT_GT = ROOT_DIR / "scripts" / "eval" / "data" / "uci_multitable_ground_truth.json"

EUROPE_COUNTRIES = frozenset(
    {
        "Germany",
        "France",
        "EIRE",
        "Spain",
        "Netherlands",
        "Belgium",
        "Switzerland",
        "Portugal",
        "Norway",
        "Channel Islands",
        "Italy",
        "Finland",
        "Cyprus",
        "Sweden",
        "Austria",
        "Denmark",
        "Poland",
        "Greece",
        "Iceland",
        "Malta",
        "Czech Republic",
        "European Community",
        "Lithuania",
    }
)

COMPLETE_MONTHS = (
    "2010-12",
    "2011-01",
    "2011-02",
    "2011-03",
    "2011-04",
    "2011-05",
    "2011-06",
    "2011-07",
    "2011-08",
    "2011-09",
    "2011-10",
    "2011-11",
)
COMPLETE_MONTH_SET = frozenset(COMPLETE_MONTHS)
WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _country_to_region(country: str) -> str:
    if country == "United Kingdom":
        return "UK"
    if country in EUROPE_COUNTRIES:
        return "Europe"
    return "Overseas"


def _month_to_quarter(month: str) -> str:
    year, m = int(month[:4]), int(month[5:7])
    q = (m - 1) // 3 + 1
    return f"{year}-Q{q}"


def _month_to_season(month: str) -> str:
    m = int(month[5:7])
    if m in (12, 1, 2):
        return "Winter"
    if m in (3, 4, 5):
        return "Spring"
    if m in (6, 7, 8):
        return "Summer"
    return "Autumn"


def _classify_product_category(desc: str) -> str:
    d = (desc or "").upper()
    if any(k in d for k in ("CHRISTMAS", "XMAS", "BUNTING", "PARTY", "GIFT", "WRAP", "RIBBON", "CARD")):
        return "GIFT_SEASONAL"
    if any(k in d for k in ("MUG", "CUP", "TEA", "CAKE", "CAKESTAND", "PLATE", "BOWL", "KITCHEN", "TIN", "JAR")):
        return "KITCHEN_DINING"
    if any(k in d for k in ("BAG", "LUNCH", "TOTE", "POUCH", "PURSE", "SHOPPER")):
        return "BAGS_ACCESSORIES"
    if any(k in d for k in ("LIGHT", "LANTERN", "CANDLE", "HOLDER", "CLOCK", "FRAME", "SIGN", "CUSHION", "HEART")):
        return "HOME_DECOR"
    return "GENERAL_GOODS"


def _price_tier(unit_price: float) -> str:
    if unit_price < 2.0:
        return "LOW_UNDER_2"
    if unit_price < 6.0:
        return "MID_2_TO_6"
    return "HIGH_6_PLUS"


def _basket_bucket(qty: int) -> str:
    if qty <= 10:
        return "SMALL_1_10"
    if qty <= 50:
        return "MEDIUM_11_50"
    return "BULK_51_PLUS"


def _parse_dt(val: Any) -> datetime | None:
    if isinstance(val, datetime):
        return val
    if isinstance(val, date):
        return datetime(val.year, val.month, val.day)
    if isinstance(val, str):
        s = val.strip()
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%m/%d/%Y %H:%M"):
            try:
                return datetime.strptime(s[:19], fmt)
            except ValueError:
                continue
    return None


def prepare_multitable_dataset(
    raw_path: Path = RAW_XLSX,
    out_xlsx: Path = OUT_XLSX,
    out_gt: Path = OUT_GT,
) -> dict[str, Any]:
    if not raw_path.exists():
        raise FileNotFoundError(f"Raw UCI Online Retail file not found: {raw_path}")

    wb = load_workbook(raw_path, read_only=True, data_only=True)
    ws = wb.active
    row_iter = ws.iter_rows(values_only=True)
    header = [str(c or "").strip() for c in next(row_iter)]
    col_idx = {name: idx for idx, name in enumerate(header)}

    i_inv = col_idx["InvoiceNo"]
    i_sku = col_idx["StockCode"]
    i_desc = col_idx["Description"]
    i_qty = col_idx["Quantity"]
    i_date = col_idx["InvoiceDate"]
    i_price = col_idx["UnitPrice"]
    i_cust = col_idx["CustomerID"]
    i_country = col_idx["Country"]

    # First pass aggregators over all 516,384 real 12-month rows
    countries_seen: set[str] = set()
    sku_completed_gmv: dict[str, float] = defaultdict(float)
    sku_desc_counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    sku_price_sum: dict[str, float] = defaultdict(float)
    sku_price_cnt: dict[str, int] = defaultdict(int)

    cust_completed_gmv: dict[str, float] = defaultdict(float)
    cust_country_counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    cust_first_month: dict[str, str] = {}
    cust_active_months: dict[str, set[str]] = defaultdict(set)
    cust_month_gmv: dict[tuple[str, str], float] = defaultdict(float)

    mc_orders: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    mc_buyers: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    mc_qty: dict[tuple[str, str, str], int] = defaultdict(int)
    mc_amt: dict[tuple[str, str, str], float] = defaultdict(float)

    mp_orders: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    mp_qty: dict[tuple[str, str, str], int] = defaultdict(int)
    mp_amt: dict[tuple[str, str, str], float] = defaultdict(float)

    qr_orders: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    qr_qty: dict[tuple[str, str, str], int] = defaultdict(int)
    qr_amt: dict[tuple[str, str, str], float] = defaultdict(float)

    wd_orders: dict[tuple[int, str, str], set[str]] = defaultdict(set)
    wd_amt: dict[tuple[int, str, str], float] = defaultdict(float)

    hr_orders: dict[tuple[int, str], set[str]] = defaultdict(set)
    hr_amt: dict[tuple[int, str], float] = defaultdict(float)

    cat_orders: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    cat_qty: dict[tuple[str, str, str], int] = defaultdict(int)
    cat_amt: dict[tuple[str, str, str], float] = defaultdict(float)

    pb_lines: dict[tuple[str, str], int] = defaultdict(int)
    pb_qty: dict[tuple[str, str], int] = defaultdict(int)
    pb_amt: dict[tuple[str, str], float] = defaultdict(float)

    cancel_orders: dict[tuple[str, str], set[str]] = defaultdict(set)
    cancel_qty: dict[tuple[str, str], int] = defaultdict(int)
    cancel_amt: dict[tuple[str, str], float] = defaultdict(float)

    inv_meta: dict[str, tuple[str, str, str, str]] = {}
    inv_qty: dict[str, int] = defaultdict(int)
    inv_amt: dict[str, float] = defaultdict(float)

    # Compact raw rows kept for second pass after selecting Top 100 SKUs & Top 300 customers
    compact_lines: list[tuple[str, str, str, str, str, int, float, float]] = []

    for row in row_iter:
        dt = _parse_dt(row[i_date])
        if dt is None:
            continue
        month = dt.strftime("%Y-%m")
        if month not in COMPLETE_MONTH_SET:
            continue

        inv = str(row[i_inv] or "").strip()
        sku = str(row[i_sku] or "").strip()
        desc = str(row[i_desc] or "").strip()
        country = str(row[i_country] or "Unspecified").strip()
        countries_seen.add(country)
        try:
            qty_raw = int(row[i_qty] or 0)
        except (TypeError, ValueError):
            qty_raw = 0
        try:
            price_raw = float(row[i_price] or 0.0)
        except (TypeError, ValueError):
            price_raw = 0.0

        cust_raw = row[i_cust]
        cust_str = (
            str(int(cust_raw))
            if isinstance(cust_raw, (int, float)) and cust_raw
            else (str(cust_raw).strip() if cust_raw else "")
        )
        is_cancelled = inv.upper().startswith("C") or qty_raw <= 0 or price_raw <= 0
        status = "CANCELLED" if is_cancelled else "COMPLETED"
        abs_qty = abs(qty_raw)
        abs_price = abs(price_raw)
        abs_amt = abs_qty * abs_price
        region = _country_to_region(country)
        quarter = _month_to_quarter(month)
        cat = _classify_product_category(desc)
        ptier = _price_tier(abs_price)

        mc_key = (month, country, status)
        if inv:
            mc_orders[mc_key].add(inv)
        if cust_str:
            mc_buyers[mc_key].add(cust_str)
        mc_qty[mc_key] += abs_qty
        mc_amt[mc_key] += abs_amt

        if sku:
            if status == "COMPLETED":
                sku_completed_gmv[sku] += abs_amt
                sku_price_sum[sku] += abs_price
                sku_price_cnt[sku] += 1
            if desc:
                sku_desc_counts[sku][desc] += 1
            mp_key = (month, sku, status)
            if inv:
                mp_orders[mp_key].add(inv)
            mp_qty[mp_key] += abs_qty
            mp_amt[mp_key] += abs_amt

        qr_key = (quarter, region, status)
        if inv:
            qr_orders[qr_key].add(inv)
        qr_qty[qr_key] += abs_qty
        qr_amt[qr_key] += abs_amt

        wday = dt.weekday()
        if inv:
            wd_orders[(wday, WEEKDAY_NAMES[wday], status)].add(inv)
            hr_orders[(dt.hour, status)].add(inv)
        wd_amt[(wday, WEEKDAY_NAMES[wday], status)] += abs_amt
        hr_amt[(dt.hour, status)] += abs_amt

        if inv:
            cat_orders[(month, cat, status)].add(inv)
        cat_qty[(month, cat, status)] += abs_qty
        cat_amt[(month, cat, status)] += abs_amt

        pb_lines[(ptier, status)] += 1
        pb_qty[(ptier, status)] += abs_qty
        pb_amt[(ptier, status)] += abs_amt

        if status == "CANCELLED":
            if inv:
                cancel_orders[(month, country)].add(inv)
            cancel_qty[(month, country)] += abs_qty
            cancel_amt[(month, country)] += abs_amt

        if cust_str and status == "COMPLETED":
            cust_completed_gmv[cust_str] += abs_amt
            cust_country_counts[cust_str][country] += 1
            if cust_str not in cust_first_month or month < cust_first_month[cust_str]:
                cust_first_month[cust_str] = month
            cust_active_months[cust_str].add(month)
            cust_month_gmv[(cust_str, month)] += abs_amt

        if inv and cust_str:
            if inv not in inv_meta:
                inv_meta[inv] = (month, cust_str, country, status)
            inv_qty[inv] += abs_qty
            inv_amt[inv] += abs_amt
            if sku:
                compact_lines.append((inv, month, sku, cust_str, status, abs_qty, abs_price, abs_amt))

    wb.close()

    top_skus = [s for s, _ in sorted(sku_completed_gmv.items(), key=lambda x: x[1], reverse=True)[:100]]
    top_sku_set = set(top_skus)
    top_custs = [c for c, _ in sorted(cust_completed_gmv.items(), key=lambda x: x[1], reverse=True)[:300]]
    top_cust_set = set(top_custs)
    top_countries = sorted(
        {
            c
            for (_, c, st), amt in mc_amt.items()
            if st == "COMPLETED"
        },
        key=lambda c: sum(mc_amt[(m, c, "COMPLETED")] for m in COMPLETE_MONTHS),
        reverse=True,
    )[:10]
    top_country_set = set(top_countries)
    top20_sku_set = set(top_skus[:20])

    # Build 18 sheet row tables
    sheets: dict[str, tuple[list[str], list[list[Any]]]] = {}

    # 1. DimCountry
    sheets["DimCountry"] = (
        ["country", "region", "currency_zone"],
        [
            [c, _country_to_region(c), "GBP" if c == "United Kingdom" else ("EUR" if c in EUROPE_COUNTRIES else "INTL")]
            for c in sorted(countries_seen)
        ],
    )

    # 2. DimMonth
    sheets["DimMonth"] = (
        ["biz_month", "biz_quarter", "season_tag"],
        [[m, _month_to_quarter(m), _month_to_season(m)] for m in COMPLETE_MONTHS],
    )

    # 3. DimProduct (Top 100 SKUs)
    dim_prod_rows: list[list[Any]] = []
    for sku in top_skus:
        canonical_desc = max(sku_desc_counts[sku].items(), key=lambda kv: kv[1])[0] if sku_desc_counts[sku] else sku
        avg_p = sku_price_sum[sku] / max(1, sku_price_cnt[sku])
        dim_prod_rows.append([sku, canonical_desc[:120], _classify_product_category(canonical_desc), _price_tier(avg_p)])
    # Sort alphanumeric stock_codes first so Excel type inference detects TEXT cleanly
    dim_prod_rows.sort(key=lambda r: (str(r[0]).isdigit(), str(r[0])))
    sheets["DimProduct"] = (["stock_code", "product_name", "category", "price_tier"], dim_prod_rows)

    # 4. DimCustomer (Top 300 customers; customer_code is forbidden field)
    dim_cust_rows: list[list[Any]] = []
    for idx, cid in enumerate(top_custs, start=1):
        c_country = max(cust_country_counts[cid].items(), key=lambda kv: kv[1])[0]
        seg = "VIP" if idx <= 50 else ("CORE" if idx <= 150 else "STANDARD")
        dim_cust_rows.append([cid, f"CUST_{cid}", c_country, seg])
    sheets["DimCustomer"] = (["customer_id", "customer_code", "country", "segment"], dim_cust_rows)

    # 5. FactOrderHeader (invoices belonging to Top 300 customers that contain >=1 Top 100 SKU line or all Top 300 invoices)
    fact_header_rows: list[list[Any]] = []
    selected_invoices: set[str] = set()
    for inv, (m, cid, country, st) in sorted(inv_meta.items()):
        if cid in top_cust_set:
            selected_invoices.add(inv)
            fact_header_rows.append([inv, m, cid, country, st, round(inv_amt[inv], 2)])
    fact_header_rows.sort(key=lambda r: (not str(r[0]).startswith("C"), str(r[0])))
    sheets["FactOrderHeader"] = (
        ["invoice_no", "biz_month", "customer_id", "country", "order_status", "invoice_total_gmv"],
        fact_header_rows,
    )

    # 6. FactOrderLine (lines in Top 300 customers & Top 100 SKUs, deterministic slice up to 3500 rows for fast import)
    fact_line_rows: list[list[Any]] = []
    for inv, m, sku, cid, st, qty, uprice, lgmv in compact_lines:
        if cid in top_cust_set and sku in top_sku_set:
            fact_line_rows.append([len(fact_line_rows) + 1, inv, m, sku, cid, st, qty, round(uprice, 2), round(lgmv, 2)])
    fact_line_rows.sort(key=lambda r: (not str(r[1]).startswith("C"), str(r[3]).isdigit(), str(r[1])))
    for idx, r in enumerate(fact_line_rows, start=1):
        r[0] = idx
    sheets["FactOrderLine"] = (
        ["line_id", "invoice_no", "biz_month", "stock_code", "customer_id", "order_status", "quantity", "unit_price", "line_gmv"],
        fact_line_rows,
    )

    # 7. MonthlyCountrySales
    sheets["MonthlyCountrySales"] = (
        ["biz_month", "country", "region", "order_status", "order_count", "total_quantity", "gmv", "buyer_count"],
        [
            [m, c, _country_to_region(c), st, len(mc_orders[(m, c, st)]), mc_qty[(m, c, st)], round(mc_amt[(m, c, st)], 2), len(mc_buyers[(m, c, st)])]
            for (m, c, st) in sorted(mc_amt.keys())
        ],
    )

    # 8. MonthlyProductSales (Top 100 SKUs)
    mp_rows = [
        [m, s, st, len(mp_orders[(m, s, st)]), mp_qty[(m, s, st)], round(mp_amt[(m, s, st)], 2)]
        for (m, s, st) in sorted(mp_amt.keys())
        if s in top_sku_set
    ]
    mp_rows.sort(key=lambda r: (str(r[1]).isdigit(), str(r[0]), str(r[1])))
    sheets["MonthlyProductSales"] = (
        ["biz_month", "stock_code", "order_status", "order_count", "total_quantity", "gmv"],
        mp_rows,
    )

    # 9. QuarterlyRegionSummary
    sheets["QuarterlyRegionSummary"] = (
        ["biz_quarter", "region", "order_status", "order_count", "total_quantity", "gmv"],
        [
            [q, reg, st, len(qr_orders[(q, reg, st)]), qr_qty[(q, reg, st)], round(qr_amt[(q, reg, st)], 2)]
            for (q, reg, st) in sorted(qr_amt.keys())
        ],
    )

    # 10. WeekdaySalesSummary
    sheets["WeekdaySalesSummary"] = (
        ["weekday_num", "weekday_name", "order_status", "order_count", "gmv"],
        [
            [wnum + 1, wname, st, len(wd_orders[(wnum, wname, st)]), round(wd_amt[(wnum, wname, st)], 2)]
            for (wnum, wname, st) in sorted(wd_amt.keys())
        ],
    )

    # 11. HourlyOrderTraffic
    sheets["HourlyOrderTraffic"] = (
        ["hour_of_day", "order_status", "order_count", "gmv"],
        [
            [hr, st, len(hr_orders[(hr, st)]), round(hr_amt[(hr, st)], 2)]
            for (hr, st) in sorted(hr_amt.keys())
        ],
    )

    # 12. CategoryMonthlySales
    sheets["CategoryMonthlySales"] = (
        ["biz_month", "category", "order_status", "order_count", "total_quantity", "gmv"],
        [
            [m, cat, st, len(cat_orders[(m, cat, st)]), cat_qty[(m, cat, st)], round(cat_amt[(m, cat, st)], 2)]
            for (m, cat, st) in sorted(cat_amt.keys())
        ],
    )

    # 13. PriceBandPerformance
    sheets["PriceBandPerformance"] = (
        ["price_tier", "order_status", "line_count", "total_quantity", "gmv"],
        [
            [pt, st, pb_lines[(pt, st)], pb_qty[(pt, st)], round(pb_amt[(pt, st)], 2)]
            for (pt, st) in sorted(pb_amt.keys())
        ],
    )

    # 14. CustomerCohortMonthly
    month_idx_map = {m: idx for idx, m in enumerate(COMPLETE_MONTHS)}
    cohort_buyers: dict[str, set[str]] = defaultdict(set)
    for cid, fm in cust_first_month.items():
        cohort_buyers[fm].add(cid)
    cohort_rows: list[list[Any]] = []
    for cm in COMPLETE_MONTHS:
        c_set = cohort_buyers[cm]
        c_size = len(c_set)
        if c_size == 0:
            continue
        for am in COMPLETE_MONTHS:
            if am < cm:
                continue
            offset = month_idx_map[am] - month_idx_map[cm]
            active_cnt = sum(1 for cid in c_set if am in cust_active_months[cid])
            cohort_gmv = sum(cust_month_gmv[(cid, am)] for cid in c_set)
            cohort_rows.append(
                [cm, am, offset, active_cnt, c_size, round((active_cnt / c_size) * 100.0, 2), round(cohort_gmv, 2)]
            )
    sheets["CustomerCohortMonthly"] = (
        ["cohort_month", "activity_month", "months_since_first", "active_buyers", "cohort_size", "retention_rate", "gmv"],
        cohort_rows,
    )

    # 15. CancelledOrderAudit
    sheets["CancelledOrderAudit"] = (
        ["biz_month", "country", "cancelled_orders", "cancelled_qty", "cancelled_gmv"],
        [
            [m, c, len(cancel_orders[(m, c)]), cancel_qty[(m, c)], round(cancel_amt[(m, c)], 2)]
            for (m, c) in sorted(cancel_amt.keys())
        ],
    )

    # 16. HighValueOrders
    hv_rows = [
        [inv, m, cid, c, st, round(inv_amt[inv], 2)]
        for inv, (m, cid, c, st) in sorted(inv_meta.items())
        if inv_amt[inv] >= 1000.0
    ]
    hv_rows.sort(key=lambda r: (not str(r[0]).startswith("C"), str(r[0])))
    sheets["HighValueOrders"] = (
        ["invoice_no", "biz_month", "customer_id", "country", "order_status", "order_gmv"],
        hv_rows,
    )

    # 17. BasketSizeDistribution
    b_orders: dict[tuple[str, str], int] = defaultdict(int)
    b_amt: dict[tuple[str, str], float] = defaultdict(float)
    for inv, (_, _, _, st) in inv_meta.items():
        bk = _basket_bucket(inv_qty[inv])
        b_orders[(bk, st)] += 1
        b_amt[(bk, st)] += inv_amt[inv]
    sheets["BasketSizeDistribution"] = (
        ["basket_bucket", "order_status", "order_count", "gmv"],
        [[bk, st, b_orders[(bk, st)], round(b_amt[(bk, st)], 2)] for (bk, st) in sorted(b_amt.keys())],
    )

    # 18. CountryProductMatrix (Top 10 countries × Top 20 SKUs)
    cp_qty: dict[tuple[str, str, str], int] = defaultdict(int)
    cp_amt: dict[tuple[str, str, str], float] = defaultdict(float)
    for inv, _m, sku, _cid, st, qty, _uprice, lgmv in compact_lines:
        _, _, ctry, _ = inv_meta[inv]
        if ctry in top_country_set and sku in top20_sku_set:
            cp_qty[(ctry, sku, st)] += qty
            cp_amt[(ctry, sku, st)] += lgmv
    cp_rows = [
        [c, s, st, cp_qty[(c, s, st)], round(cp_amt[(c, s, st)], 2)]
        for (c, s, st) in sorted(cp_amt.keys())
    ]
    cp_rows.sort(key=lambda r: (str(r[1]).isdigit(), str(r[0]), str(r[1])))
    sheets["CountryProductMatrix"] = (
        ["country", "stock_code", "order_status", "total_quantity", "gmv"],
        cp_rows,
    )

    assert len(sheets) == 18

    # Save workbook
    out_xlsx.parent.mkdir(parents=True, exist_ok=True)
    out_wb = Workbook()
    first = True
    for sname, (cols, rows) in sheets.items():
        ws_out = out_wb.active if first else out_wb.create_sheet(sname)
        ws_out.title = sname
        first = False
        ws_out.append(cols)
        for r in rows:
            ws_out.append(r)
    out_wb.save(out_xlsx)
    out_wb.close()

    # Compute exact verified ground truth via in-memory SQLite over the exact generated sheets
    conn = sqlite3.connect(":memory:")
    for sname, (cols, rows) in sheets.items():
        col_defs = ", ".join(
            f"{c} {'INTEGER' if rows and isinstance(rows[0][i], int) else ('REAL' if rows and isinstance(rows[0][i], float) else 'TEXT')}"
            for i, c in enumerate(cols)
        )
        conn.execute(f"CREATE TABLE {sname} ({col_defs})")
        placeholders = ", ".join("?" for _ in cols)
        conn.executemany(f"INSERT INTO {sname} VALUES ({placeholders})", rows)
    conn.commit()

    def _q(sql: str) -> list[dict[str, Any]]:
        cur = conn.execute(sql)
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]

    gt: dict[str, Any] = {
        "table_row_counts": {sname: len(rows) for sname, (_, rows) in sheets.items()},
        "q01_join_category_line_gmv": _q(
            "SELECT p.category, ROUND(SUM(f.line_gmv), 2) AS gmv "
            "FROM FactOrderLine f JOIN DimProduct p ON f.stock_code = p.stock_code "
            "WHERE f.order_status = 'COMPLETED' GROUP BY p.category ORDER BY gmv DESC"
        ),
        "q02_join_region_header_gmv": _q(
            "SELECT c.region, ROUND(SUM(h.invoice_total_gmv), 2) AS gmv "
            "FROM FactOrderHeader h JOIN DimCountry c ON h.country = c.country "
            "WHERE h.order_status = 'COMPLETED' GROUP BY c.region ORDER BY gmv DESC"
        ),
        "q03_join_quarter_header_gmv": _q(
            "SELECT m.biz_quarter, ROUND(SUM(h.invoice_total_gmv), 2) AS gmv "
            "FROM FactOrderHeader h JOIN DimMonth m ON h.biz_month = m.biz_month "
            "WHERE h.order_status = 'COMPLETED' GROUP BY m.biz_quarter ORDER BY m.biz_quarter"
        ),
        "q04_join_segment_header_gmv": _q(
            "SELECT dc.segment, ROUND(SUM(h.invoice_total_gmv), 2) AS gmv "
            "FROM FactOrderHeader h JOIN DimCustomer dc ON h.customer_id = dc.customer_id "
            "WHERE h.order_status = 'COMPLETED' GROUP BY dc.segment ORDER BY gmv DESC"
        ),
        "q05_3table_region_category_gmv": _q(
            "SELECT c.region, p.category, ROUND(SUM(f.line_gmv), 2) AS gmv "
            "FROM FactOrderLine f "
            "JOIN DimProduct p ON f.stock_code = p.stock_code "
            "JOIN DimCustomer dc ON f.customer_id = dc.customer_id "
            "JOIN DimCountry c ON dc.country = c.country "
            "WHERE f.order_status = 'COMPLETED' "
            "GROUP BY c.region, p.category ORDER BY gmv DESC LIMIT 10"
        ),
        "q06_fanout_1n_header_orders_and_line_gmv": _q(
            "WITH pre_line AS ("
            "  SELECT f.invoice_no, SUM(f.line_gmv) AS sku_line_gmv "
            "  FROM FactOrderLine f JOIN DimProduct p ON f.stock_code = p.stock_code "
            "  WHERE f.order_status = 'COMPLETED' AND p.category = 'HOME_DECOR' "
            "  GROUP BY f.invoice_no"
            ") "
            "SELECT h.country, COUNT(DISTINCT h.invoice_no) AS order_cnt, ROUND(SUM(pl.sku_line_gmv), 2) AS line_gmv "
            "FROM FactOrderHeader h JOIN pre_line pl ON h.invoice_no = pl.invoice_no "
            "WHERE h.order_status = 'COMPLETED' GROUP BY h.country ORDER BY line_gmv DESC LIMIT 5"
        ),
        "q07_window_rank_country_in_region": _q(
            "WITH agg AS ("
            "  SELECT region, country, ROUND(SUM(gmv), 2) AS gmv "
            "  FROM MonthlyCountrySales WHERE order_status = 'COMPLETED' GROUP BY region, country"
            "), ranked AS ("
            "  SELECT region, country, gmv, RANK() OVER (PARTITION BY region ORDER BY gmv DESC) AS rnk FROM agg"
            ") SELECT * FROM ranked WHERE rnk <= 2 ORDER BY region, rnk"
        ),
        "q08_window_cumulative_monthly_gmv": _q(
            "WITH m AS ("
            "  SELECT biz_month, ROUND(SUM(gmv), 2) AS month_gmv "
            "  FROM MonthlyCountrySales WHERE order_status = 'COMPLETED' GROUP BY biz_month"
            ") SELECT biz_month, month_gmv, ROUND(SUM(month_gmv) OVER (ORDER BY biz_month), 2) AS cum_gmv FROM m ORDER BY biz_month"
        ),
        "q09_window_region_share_pct": _q(
            "WITH r AS ("
            "  SELECT region, ROUND(SUM(gmv), 2) AS gmv "
            "  FROM MonthlyCountrySales WHERE order_status = 'COMPLETED' GROUP BY region"
            ") SELECT region, gmv, ROUND(gmv * 100.0 / SUM(gmv) OVER (), 2) AS share_pct FROM r ORDER BY gmv DESC"
        ),
        "q10_subquery_above_avg_countries": _q(
            "WITH c AS ("
            "  SELECT country, ROUND(SUM(gmv), 2) AS gmv "
            "  FROM MonthlyCountrySales WHERE order_status = 'COMPLETED' GROUP BY country"
            ") SELECT country, gmv FROM c WHERE gmv > (SELECT AVG(gmv) FROM c) ORDER BY gmv DESC"
        ),
        "q11_window_sku_top1_per_category": _q(
            "WITH agg AS ("
            "  SELECT p.category, p.stock_code, ROUND(SUM(m.gmv), 2) AS gmv "
            "  FROM MonthlyProductSales m JOIN DimProduct p ON m.stock_code = p.stock_code "
            "  WHERE m.order_status = 'COMPLETED' GROUP BY p.category, p.stock_code"
            "), rk AS ("
            "  SELECT category, stock_code, gmv, ROW_NUMBER() OVER (PARTITION BY category ORDER BY gmv DESC) AS rn FROM agg"
            ") SELECT category, stock_code, gmv FROM rk WHERE rn = 1 ORDER BY gmv DESC"
        ),
        "q12_cte_mom_growth_2011_11": _q(
            "WITH m AS ("
            "  SELECT biz_month, ROUND(SUM(gmv), 2) AS gmv "
            "  FROM MonthlyCountrySales WHERE order_status = 'COMPLETED' GROUP BY biz_month"
            "), prev AS ("
            "  SELECT biz_month, gmv, LAG(gmv) OVER (ORDER BY biz_month) AS prev_gmv FROM m"
            ") SELECT biz_month, gmv, prev_gmv, ROUND((gmv - prev_gmv) * 100.0 / prev_gmv, 2) AS mom_pct "
            "FROM prev WHERE biz_month = '2011-11'"
        ),
        "q13_cte_qoq_2011q4_vs_2011q3": _q(
            "WITH q AS ("
            "  SELECT region, biz_quarter, SUM(gmv) AS gmv "
            "  FROM QuarterlyRegionSummary WHERE order_status = 'COMPLETED' "
            "  AND biz_quarter IN ('2011-Q3', '2011-Q4') GROUP BY region, biz_quarter"
            ") SELECT region, "
            "ROUND(SUM(CASE WHEN biz_quarter='2011-Q3' THEN gmv ELSE 0 END), 2) AS q3_gmv, "
            "ROUND(SUM(CASE WHEN biz_quarter='2011-Q4' THEN gmv ELSE 0 END), 2) AS q4_gmv, "
            "ROUND(SUM(CASE WHEN biz_quarter='2011-Q4' THEN gmv ELSE -gmv END), 2) AS delta_gmv "
            "FROM q GROUP BY region ORDER BY delta_gmv DESC"
        ),
        "q14_cohort_2010_12_month3_retention": _q(
            "SELECT cohort_month, months_since_first, active_buyers, cohort_size, retention_rate "
            "FROM CustomerCohortMonthly WHERE cohort_month = '2010-12' AND months_since_first = 3"
        ),
        "q15_cte_vip_vs_standard_avg_order_value": _q(
            "WITH seg_orders AS ("
            "  SELECT dc.segment, COUNT(DISTINCT h.invoice_no) AS orders, SUM(h.invoice_total_gmv) AS gmv "
            "  FROM FactOrderHeader h JOIN DimCustomer dc ON h.customer_id = dc.customer_id "
            "  WHERE h.order_status = 'COMPLETED' GROUP BY dc.segment"
            ") SELECT segment, orders, ROUND(gmv, 2) AS gmv, ROUND(gmv / orders, 2) AS aov FROM seg_orders ORDER BY aov DESC"
        ),
        "q16_cte_multistage_top_category_growth": _q(
            "WITH h1 AS ("
            "  SELECT category, SUM(gmv) AS gmv_h1 FROM CategoryMonthlySales "
            "  WHERE order_status = 'COMPLETED' AND biz_month BETWEEN '2011-01' AND '2011-06' GROUP BY category"
            "), h2 AS ("
            "  SELECT category, SUM(gmv) AS gmv_h2 FROM CategoryMonthlySales "
            "  WHERE order_status = 'COMPLETED' AND biz_month BETWEEN '2011-07' AND '2011-11' GROUP BY category"
            ") SELECT h1.category, ROUND(h1.gmv_h1, 2) AS gmv_h1, ROUND(h2.gmv_h2, 2) AS gmv_h2, "
            "ROUND(h2.gmv_h2 - h1.gmv_h1, 2) AS diff FROM h1 JOIN h2 ON h1.category = h2.category ORDER BY diff DESC"
        ),
        "q20_rule_uk_completed_line_gmv": _q(
            "SELECT dc.country, ROUND(SUM(f.line_gmv), 2) AS gmv "
            "FROM FactOrderLine f JOIN DimCustomer dc ON f.customer_id = dc.customer_id "
            "WHERE f.order_status = 'COMPLETED' AND dc.country = 'United Kingdom' GROUP BY dc.country"
        ),
    }
    conn.close()

    out_gt.parent.mkdir(parents=True, exist_ok=True)
    out_gt.write_text(json.dumps(gt, indent=2, ensure_ascii=False), encoding="utf-8")
    return gt


if __name__ == "__main__":
    summary = prepare_multitable_dataset()
    print(json.dumps(summary, indent=2, ensure_ascii=False))
