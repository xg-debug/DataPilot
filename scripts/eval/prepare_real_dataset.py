from __future__ import annotations

import json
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

from app.modules.query.attribution.engine import decompose_multiplicative_change

RAW_XLSX = ROOT_DIR / "scripts" / "eval" / "data" / "raw" / "Online_Retail.xlsx"
OUT_XLSX = ROOT_DIR / "scripts" / "eval" / "data" / "uci_online_retail_real.xlsx"
OUT_STATS = ROOT_DIR / "scripts" / "eval" / "data" / "uci_ground_truth_stats.json"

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

COMPLETE_MONTHS = frozenset(
    {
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
    }
)


def _country_to_region(country: str) -> str:
    if country == "United Kingdom":
        return "UK"
    if country in EUROPE_COUNTRIES:
        return "Europe"
    return "Overseas"


def _parse_month(val: Any) -> str | None:
    if isinstance(val, (datetime, date)):
        return val.strftime("%Y-%m")
    if isinstance(val, str):
        s = val.strip()
        if len(s) >= 7 and s[4] == "-":
            return s[:7]
    return None


def prepare_dataset(raw_path: Path = RAW_XLSX, out_xlsx: Path = OUT_XLSX, out_stats: Path = OUT_STATS) -> dict[str, Any]:
    if not raw_path.exists():
        raise FileNotFoundError(
            f"Raw UCI Online Retail file not found at {raw_path}. "
            "Download it from https://archive.ics.uci.edu/ml/machine-learning-databases/00352/Online%20Retail.xlsx"
        )

    wb = load_workbook(raw_path, read_only=True, data_only=True)
    ws = wb.active
    row_iter = ws.iter_rows(values_only=True)
    header = [str(c or "").strip() for c in next(row_iter)]
    col_idx = {name: idx for idx, name in enumerate(header)}

    req_cols = ("InvoiceNo", "StockCode", "Description", "Quantity", "InvoiceDate", "UnitPrice", "CustomerID", "Country")
    for rc in req_cols:
        if rc not in col_idx:
            raise ValueError(f"Missing expected column {rc} in UCI workbook header: {header}")

    i_inv = col_idx["InvoiceNo"]
    i_sku = col_idx["StockCode"]
    i_desc = col_idx["Description"]
    i_qty = col_idx["Quantity"]
    i_date = col_idx["InvoiceDate"]
    i_price = col_idx["UnitPrice"]
    i_cust = col_idx["CustomerID"]
    i_country = col_idx["Country"]

    # Aggregators
    # Key: (biz_month, country, order_status)
    mc_orders: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    mc_buyers: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    mc_qty: dict[tuple[str, str, str], int] = defaultdict(int)
    mc_amt: dict[tuple[str, str, str], float] = defaultdict(float)

    # Product candidates: track completed sales per stock_code
    sku_completed_amt: dict[str, float] = defaultdict(float)
    sku_desc_counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

    # Key: (biz_month, stock_code, order_status)
    mp_orders: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    mp_qty: dict[tuple[str, str, str], int] = defaultdict(int)
    mp_amt: dict[tuple[str, str, str], float] = defaultdict(float)

    # Customers: customer_id -> stats (COMPLETED)
    cust_orders: dict[str, set[str]] = defaultdict(set)
    cust_amt: dict[str, float] = defaultdict(float)
    cust_country: dict[str, str] = {}

    raw_rows_read = 0
    rows_kept_12m = 0
    rows_skipped_partial_dec2011 = 0
    completed_line_rows = 0
    cancelled_line_rows = 0

    for row in row_iter:
        raw_rows_read += 1
        month = _parse_month(row[i_date])
        if not month:
            continue
        if month not in COMPLETE_MONTHS:
            rows_skipped_partial_dec2011 += 1
            continue

        rows_kept_12m += 1
        inv = str(row[i_inv] or "").strip()
        sku = str(row[i_sku] or "").strip()
        desc = str(row[i_desc] or "").strip()
        country = str(row[i_country] or "Unspecified").strip()
        try:
            qty_raw = int(row[i_qty] or 0)
        except (TypeError, ValueError):
            qty_raw = 0
        try:
            price_raw = float(row[i_price] or 0.0)
        except (TypeError, ValueError):
            price_raw = 0.0

        cust_raw = row[i_cust]
        cust_str = str(int(cust_raw)) if isinstance(cust_raw, (int, float)) and cust_raw else (
            str(cust_raw).strip() if cust_raw else ""
        )

        is_cancelled = inv.upper().startswith("C") or qty_raw <= 0 or price_raw <= 0
        order_status = "CANCELLED" if is_cancelled else "COMPLETED"
        if is_cancelled:
            cancelled_line_rows += 1
        else:
            completed_line_rows += 1

        # Store positive magnitude for cancelled rows so un-filtered aggregates noticeably overstate revenue
        abs_qty = abs(qty_raw)
        abs_amt = abs(qty_raw * price_raw)

        mc_key = (month, country, order_status)
        if inv:
            mc_orders[mc_key].add(inv)
        if cust_str:
            mc_buyers[mc_key].add(cust_str)
        mc_qty[mc_key] += abs_qty
        mc_amt[mc_key] += abs_amt

        if sku:
            if order_status == "COMPLETED":
                sku_completed_amt[sku] += abs_amt
            if desc:
                sku_desc_counts[sku][desc] += 1
            mp_key = (month, sku, order_status)
            if inv:
                mp_orders[mp_key].add(inv)
            mp_qty[mp_key] += abs_qty
            mp_amt[mp_key] += abs_amt

        if cust_str and order_status == "COMPLETED":
            if inv:
                cust_orders[cust_str].add(inv)
            cust_amt[cust_str] += abs_amt
            cust_country[cust_str] = country

    wb.close()

    # Select top 50 authentic SKUs by completed GMV
    top_skus = [
        sku for sku, _ in sorted(sku_completed_amt.items(), key=lambda x: x[1], reverse=True)[:50]
    ]
    top_sku_set = set(top_skus)
    sku_canonical_name = {
        sku: max(sku_desc_counts[sku].items(), key=lambda kv: kv[1])[0] if sku_desc_counts[sku] else sku
        for sku in top_skus
    }

    # Select top 200 authentic customers by completed spend
    top_customers = [
        cid for cid, _ in sorted(cust_amt.items(), key=lambda x: x[1], reverse=True)[:200]
    ]

    # Write clean workbook
    out_xlsx.parent.mkdir(parents=True, exist_ok=True)
    out_wb = Workbook()

    ws1 = out_wb.active
    ws1.title = "MonthlyCountrySales"
    ws1.append(
        [
            "biz_month",
            "country",
            "region",
            "order_status",
            "order_count",
            "total_quantity",
            "gmv",
            "buyer_count",
        ]
    )
    mc_rows_sorted = sorted(mc_amt.keys())
    for month, country, st in mc_rows_sorted:
        ws1.append(
            [
                month,
                country,
                _country_to_region(country),
                st,
                len(mc_orders[(month, country, st)]),
                mc_qty[(month, country, st)],
                round(mc_amt[(month, country, st)], 2),
                len(mc_buyers[(month, country, st)]),
            ]
        )

    ws2 = out_wb.create_sheet("MonthlyProductSales")
    ws2.append(
        [
            "biz_month",
            "product_name",
            "order_status",
            "order_count",
            "total_quantity",
            "gmv",
        ]
    )
    for (month, sku, st) in sorted(mp_amt.keys()):
        if sku not in top_sku_set:
            continue
        ws2.append(
            [
                month,
                sku_canonical_name[sku],
                st,
                len(mp_orders[(month, sku, st)]),
                mp_qty[(month, sku, st)],
                round(mp_amt[(month, sku, st)], 2),
            ]
        )

    ws3 = out_wb.create_sheet("CustomerDirectory")
    ws3.append(["customer_code", "country", "order_count", "total_spent"])
    for cid in top_customers:
        ws3.append(
            [
                cid,
                cust_country[cid],
                len(cust_orders[cid]),
                round(cust_amt[cid], 2),
            ]
        )

    out_wb.save(out_xlsx)
    out_wb.close()

    # Compute ground-truth statistics strictly from MonthlyCountrySales values stored in workbook
    monthly_completed: dict[str, dict[str, float]] = defaultdict(
        lambda: {"orders": 0.0, "total_quantity": 0.0, "gmv": 0.0, "buyers": 0.0}
    )
    country_completed_gmv: dict[str, float] = defaultdict(float)
    region_completed_gmv: dict[str, float] = defaultdict(float)
    completed_total_gmv = 0.0
    all_rows_total_gmv = 0.0

    # Per (month, country) & (month, region) completed factors
    mc_completed: dict[tuple[str, str], dict[str, float]] = {}
    mr_completed: dict[tuple[str, str], dict[str, float]] = defaultdict(
        lambda: {"orders": 0.0, "total_quantity": 0.0, "gmv": 0.0}
    )

    for month, country, st in mc_rows_sorted:
        gmv = round(mc_amt[(month, country, st)], 2)
        ord_cnt = float(len(mc_orders[(month, country, st)]))
        qty = float(mc_qty[(month, country, st)])
        buyers = float(len(mc_buyers[(month, country, st)]))
        reg = _country_to_region(country)
        all_rows_total_gmv += gmv
        if st == "COMPLETED":
            completed_total_gmv += gmv
            monthly_completed[month]["orders"] += ord_cnt
            monthly_completed[month]["total_quantity"] += qty
            monthly_completed[month]["gmv"] += gmv
            monthly_completed[month]["buyers"] += buyers
            country_completed_gmv[country] += gmv
            region_completed_gmv[reg] += gmv
            mc_completed[(month, country)] = {"orders": ord_cnt, "total_quantity": qty, "gmv": gmv}
            mr_completed[(month, reg)]["orders"] += ord_cnt
            mr_completed[(month, reg)]["total_quantity"] += qty
            mr_completed[(month, reg)]["gmv"] += gmv

    months_ordered = sorted(monthly_completed.keys())
    monthly_series: dict[str, dict[str, float]] = {}
    for m in months_ordered:
        rec = monthly_completed[m]
        o = rec["orders"]
        q = rec["total_quantity"]
        g = round(rec["gmv"], 2)
        monthly_series[m] = {
            "orders": o,
            "total_quantity": q,
            "gmv": g,
            "buyers": rec["buyers"],
            "items_per_order": round(q / o, 6) if o else 0.0,
            "unit_price": round(g / q, 6) if q else 0.0,
        }

    # Compute exact MoM LMDI transitions using the exact multiplicative formula:
    # GMV = orders * (total_quantity / orders) * (gmv / total_quantity)
    mom_transitions: list[dict[str, Any]] = []
    for idx in range(1, len(months_ordered)):
        bm = months_ordered[idx - 1]
        cm = months_ordered[idx]
        b = monthly_series[bm]
        c = monthly_series[cm]
        b_factors = {
            "orders": b["orders"],
            "items_per_order": b["total_quantity"] / b["orders"],
            "unit_price": b["gmv"] / b["total_quantity"],
        }
        c_factors = {
            "orders": c["orders"],
            "items_per_order": c["total_quantity"] / c["orders"],
            "unit_price": c["gmv"] / c["total_quantity"],
        }
        contribs, method = decompose_multiplicative_change(b_factors, c_factors)
        delta = round(c["gmv"] - b["gmv"], 2)
        primary_factor = max(
            contribs.items(),
            key=lambda kv: abs(kv[1]),
        )[0]

        # Country GMV deltas between bm and cm
        all_c = {c_name for (m_name, c_name) in mc_completed if m_name in (bm, cm)}
        country_deltas = []
        for c_name in all_c:
            bg = mc_completed.get((bm, c_name), {}).get("gmv", 0.0)
            cg = mc_completed.get((cm, c_name), {}).get("gmv", 0.0)
            country_deltas.append({"country": c_name, "base_gmv": round(bg, 2), "curr_gmv": round(cg, 2), "delta": round(cg - bg, 2)})
        country_deltas.sort(key=lambda x: abs(x["delta"]), reverse=True)

        mom_transitions.append(
            {
                "base_month": bm,
                "curr_month": cm,
                "base_gmv": b["gmv"],
                "curr_gmv": c["gmv"],
                "delta": delta,
                "delta_pct": round((delta / b["gmv"]) * 100.0, 2) if b["gmv"] else 0.0,
                "method": method,
                "contributions": {k: round(v, 2) for k, v in contribs.items()},
                "primary_factor": primary_factor,
                "top_country_deltas": country_deltas[:3],
            }
        )

    # Pareto on completed countries
    sorted_countries = sorted(country_completed_gmv.items(), key=lambda kv: kv[1], reverse=True)
    cum = 0.0
    a_tier_countries: list[str] = []
    top_countries_summary: list[dict[str, Any]] = []
    for c_name, c_gmv in sorted_countries:
        share = (c_gmv / completed_total_gmv) * 100.0 if completed_total_gmv else 0.0
        cum += share
        if cum <= 80.0 or not a_tier_countries:
            a_tier_countries.append(c_name)
        top_countries_summary.append(
            {"country": c_name, "gmv": round(c_gmv, 2), "share_pct": round(share, 2), "cum_pct": round(cum, 2)}
        )

    sorted_products = [
        {"stock_code": sku, "product_name": sku_canonical_name[sku], "gmv": round(sku_completed_amt[sku], 2)}
        for sku in top_skus[:10]
    ]

    stats: dict[str, Any] = {
        "source": {
            "dataset": "UCI Machine Learning Repository — Online Retail (00352)",
            "license": "CC BY 4.0",
            "url": "https://archive.ics.uci.edu/ml/machine-learning-databases/00352/Online%20Retail.xlsx",
            "raw_rows_read": raw_rows_read,
            "rows_kept_complete_12m": rows_kept_12m,
            "rows_skipped_partial_2011_12": rows_skipped_partial_dec2011,
            "completed_line_rows": completed_line_rows,
            "cancelled_line_rows": cancelled_line_rows,
            "monthly_country_rows": len(mc_rows_sorted),
            "top_products_tracked": len(top_skus),
            "top_customers_tracked": len(top_customers),
        },
        "totals": {
            "completed_total_gmv": round(completed_total_gmv, 2),
            "unfiltered_total_gmv_with_cancelled": round(all_rows_total_gmv, 2),
            "cancelled_total_gmv": round(all_rows_total_gmv - completed_total_gmv, 2),
            "completed_regions": {k: round(v, 2) for k, v in sorted(region_completed_gmv.items(), key=lambda x: x[1], reverse=True)},
        },
        "monthly_completed": monthly_series,
        "mom_transitions": mom_transitions,
        "top_countries_completed": top_countries_summary[:10],
        "pareto_a_tier_countries": a_tier_countries,
        "top_products_completed": sorted_products,
    }

    out_stats.parent.mkdir(parents=True, exist_ok=True)
    out_stats.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    return stats


if __name__ == "__main__":
    result = prepare_dataset()
    print(f"Prepared real workbook at {OUT_XLSX} ({OUT_XLSX.stat().st_size} bytes)")
    print(f"Source stats: {json.dumps(result['source'], ensure_ascii=False)}")
    print(f"Totals: {json.dumps(result['totals'], ensure_ascii=False)}")
