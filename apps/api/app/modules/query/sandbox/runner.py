from __future__ import annotations

import json
import math
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional

from fastapi import status

from app.core.config import get_settings
from app.core.errors import AppError, ErrorCode
from app.modules.query.sandbox.ast_guard import ALLOWED_IMPORTS, validate_sandbox_code

_SANDBOX_BOOTSTRAP = r'''
import json
import math
import statistics
import sys

try:
    import resource
except ImportError:
    resource = None

payload = json.loads(sys.stdin.read())
rows = payload.get("rows") or []
code = payload.get("code") or ""
cpu_limit = int(payload.get("timeout_seconds") or 5)

if resource is not None:
    try:
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit, cpu_limit))
    except (OSError, ValueError):
        pass

ALLOWED_MODS = set(payload.get("allowed_imports") or [])

def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    root = str(name or "").split(".")[0]
    if level != 0 or root not in ALLOWED_MODS:
        raise ImportError(f"Blocked import: {name}")
    return __import__(name, globals, locals, fromlist, level)

def pareto_analysis(input_rows, category_col, value_col):
    grouped = {}
    for r in input_rows:
        cat = str(r.get(category_col) if r.get(category_col) is not None else "未知")
        try:
            val = float(r.get(value_col) or 0.0)
        except (TypeError, ValueError):
            val = 0.0
        grouped[cat] = grouped.get(cat, 0.0) + val
    ordered = sorted(grouped.items(), key=lambda x: x[1], reverse=True)
    total = sum(v for _, v in ordered)
    cum = 0.0
    out_rows = []
    a_items = []
    for cat, val in ordered:
        share = (val / total * 100.0) if total > 0 else 0.0
        tier = "A类(核心80%)" if cum < 80.0 - 1e-9 else ("B类(80%~95%)" if cum < 95.0 - 1e-9 else "C类(长尾)")
        cum += share
        if tier.startswith("A类"):
            a_items.append(cat)
        out_rows.append({
            category_col: cat,
            value_col: round(val, 4),
            "占比(%)": round(share, 2),
            "累计占比(%)": round(min(cum, 100.0), 2),
            "帕累托分层": tier,
        })
    return {
        "analysis_kind": "pareto",
        "summary": f"共 {len(out_rows)} 个分组，前 {len(a_items)} 项合计占{value_col}的 {out_rows[len(a_items)-1]['累计占比(%)']}%。其中 {ordered[0][0]} 占 {out_rows[0]['占比(%)']}%。",
        "columns": [category_col, value_col, "占比(%)", "累计占比(%)", "帕累托分层"],
        "rows": out_rows,
        "chart_recommendation": {"chart_type": "bar", "x_field": category_col, "y_fields": [value_col, "累计占比(%)"]},
    }

def quantile_summary(input_rows, value_col):
    vals = []
    for r in input_rows:
        try:
            if r.get(value_col) is not None:
                vals.append(float(r[value_col]))
        except (TypeError, ValueError):
            continue
    vals.sort()
    if not vals:
        return {
            "analysis_kind": "quantile",
            "summary": f"列 {value_col} 没有有效数值记录。",
            "columns": ["指标", "数值"],
            "rows": [],
            "chart_recommendation": {"chart_type": "table", "x_field": None, "y_fields": []},
        }
    def _pct(p):
        if len(vals) == 1:
            return vals[0]
        pos = (len(vals) - 1) * p
        lo = int(math.floor(pos))
        hi = int(math.ceil(pos))
        if lo == hi:
            return vals[lo]
        return vals[lo] + (vals[hi] - vals[lo]) * (pos - lo)
    stats_rows = [
        {"统计项": "样本数", "值": len(vals)},
        {"统计项": "最小值", "值": round(vals[0], 4)},
        {"统计项": "P25 分位数", "值": round(_pct(0.25), 4)},
        {"统计项": "中位数 (P50)", "值": round(_pct(0.50), 4)},
        {"统计项": "P75 分位数", "值": round(_pct(0.75), 4)},
        {"统计项": "P90 分位数", "值": round(_pct(0.90), 4)},
        {"统计项": "最大值", "值": round(vals[-1], 4)},
        {"统计项": "均值", "值": round(statistics.fmean(vals), 4)},
    ]
    return {
        "analysis_kind": "quantile",
        "summary": f"字段「{value_col}」共 {len(vals)} 条记录，中位数 {round(_pct(0.50), 2)}，P90 为 {round(_pct(0.90), 2)}。",
        "columns": ["统计项", "值"],
        "rows": stats_rows,
        "chart_recommendation": {"chart_type": "bar", "x_field": "统计项", "y_fields": ["值"]},
    }

def pearson_correlation(input_rows, col_x, col_y):
    xs, ys = [], []
    for r in input_rows:
        try:
            vx, vy = r.get(col_x), r.get(col_y)
            if vx is not None and vy is not None:
                x, y = float(vx), float(vy)
                xs.append(x)
                ys.append(y)
        except (TypeError, ValueError):
            continue
    if len(xs) < 2 or len(set(xs)) == 1 or len(set(ys)) == 1:
        return {
            "analysis_kind": "correlation",
            "summary": "有效样本不足或数值没有变化，无法计算相关系数。",
            "columns": ["样本数", "Pearson相关系数"],
            "rows": [{"样本数": len(xs), "Pearson相关系数": None}],
        }
    else:
        mx, my = statistics.fmean(xs), statistics.fmean(ys)
        num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
        dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
        dy = math.sqrt(sum((y - my) ** 2 for y in ys))
        corr = 0.0 if dx == 0 or dy == 0 else num / (dx * dy)
    out_rows = [{"指标X": col_x, "指标Y": col_y, "样本数": len(xs), "Pearson相关系数": round(corr, 4)}]
    return {
        "analysis_kind": "correlation",
        "summary": f"「{col_x}」与「{col_y}」的 Pearson 相关系数为 {round(corr, 4)}（样本数 {len(xs)}）。",
        "columns": ["指标X", "指标Y", "样本数", "Pearson相关系数"],
        "rows": out_rows,
        "chart_recommendation": {"chart_type": "table", "x_field": None, "y_fields": []},
    }

safe_builtins = {
    "__import__": _safe_import,
    "abs": abs,
    "all": all,
    "any": any,
    "bool": bool,
    "dict": dict,
    "enumerate": enumerate,
    "filter": filter,
    "float": float,
    "int": int,
    "isinstance": isinstance,
    "len": len,
    "list": list,
    "map": map,
    "max": max,
    "min": min,
    "pow": pow,
    "range": range,
    "reversed": reversed,
    "round": round,
    "set": set,
    "sorted": sorted,
    "str": str,
    "sum": sum,
    "tuple": tuple,
    "zip": zip,
}

env = {
    "__builtins__": safe_builtins,
    "rows": rows,
    "pareto_analysis": pareto_analysis,
    "quantile_summary": quantile_summary,
    "pearson_correlation": pearson_correlation,
    "result": None,
}
exec(compile(code, "<sandbox>", "exec"), env, env)
res = env.get("result")
if not isinstance(res, dict):
    raise ValueError("Sandbox script must assign a dict to `result`.")
print(json.dumps(res, ensure_ascii=False))
'''


def run_sandbox_analysis(
    *,
    code: str,
    rows: List[Dict[str, Any]],
    max_rows: Optional[int] = None,
    timeout_seconds: Optional[int] = None,
) -> Dict[str, Any]:
    """Execute AST-validated analytics Python code in an isolated networkless subprocess (AC-66)."""
    settings = get_settings()
    row_limit = max_rows if max_rows is not None else settings.sandbox_max_rows
    timeout_limit = timeout_seconds if timeout_seconds is not None else settings.sandbox_timeout_seconds

    if len(rows) > row_limit:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message=f"二次统计输入行数（{len(rows)}）超过沙箱上限（{row_limit} 行），请先聚合或缩小筛选范围。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    validate_sandbox_code(code)

    started = time.perf_counter()
    stdin_payload = json.dumps(
        {
            "rows": rows,
            "code": code,
            "timeout_seconds": timeout_limit,
            "allowed_imports": sorted(ALLOWED_IMPORTS),
        },
        ensure_ascii=False,
        default=str,
    )
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-c", _SANDBOX_BOOTSTRAP],
            input=stdin_payload,
            text=True,
            capture_output=True,
            timeout=timeout_limit,
            env={"PATH": "", "PYTHONNOUSERSITE": "1", "LC_ALL": "C.UTF-8"},
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise AppError(
            code=ErrorCode.QUERY_TIMEOUT,
            message=f"二次统计沙箱执行超过 {timeout_limit} 秒限制，已安全终止。",
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
        ) from exc

    duration_ms = int((time.perf_counter() - started) * 1000)
    if proc.returncode != 0:
        err_msg = (proc.stderr or proc.stdout or "沙箱执行失败").strip().splitlines()[-1][:240]
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message=f"二次统计执行失败: {err_msg}",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    try:
        out = json.loads(proc.stdout.strip())
    except json.JSONDecodeError as exc:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="二次统计沙箱返回格式无效。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        ) from exc

    out["duration_ms"] = duration_ms
    out["input_rows"] = len(rows)
    return out


def build_builtin_analysis_script(
    question: str,
    columns: List[str],
    rows: List[Dict[str, Any]],
    *, statistic: str | None = None,
) -> tuple[str, str]:
    """Construct a safe deterministic sandbox script matching the user's secondary analysis intent."""
    q_low = (question or "").lower()
    numeric_cols: List[str] = []
    categorical_cols: List[str] = []
    sample = rows[:20]
    for col in columns:
        is_num = False
        has_val = False
        for r in sample:
            v = r.get(col)
            if v is not None:
                has_val = True
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    is_num = True
                    break
                try:
                    float(str(v))
                    is_num = True
                    break
                except ValueError:
                    is_num = False
        if has_val and is_num:
            numeric_cols.append(col)
        else:
            categorical_cols.append(col)

    val_col = numeric_cols[-1] if numeric_cols else (columns[-1] if columns else "value")
    cat_col = categorical_cols[0] if categorical_cols else (columns[0] if columns else "category")

    if statistic == "correlation" or (not statistic and "相关" in q_low):
        if len(numeric_cols) != 2:
            raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422, message="请指定两个数值字段计算相关性。")
        c1 = json.dumps(numeric_cols[0], ensure_ascii=False)
        c2 = json.dumps(numeric_cols[1], ensure_ascii=False)
        return "correlation", f"result = pearson_correlation(rows, {c1}, {c2})"

    if not numeric_cols:
        raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422, message="请指定可用于统计的数值指标。")
    if statistic == "quantile" or (not statistic and any(k in q_low for k in ("分位", "中位", "分布", "箱线"))):
        vc = json.dumps(val_col, ensure_ascii=False)
        return "quantile", f"result = quantile_summary(rows, {vc})"

    if cat_col == val_col or len(columns) != 2:
        raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422, message="集中度分析需要一个分组字段和一个数值指标。")
    try:
        values = [float(row[val_col]) for row in rows if row.get(val_col) is not None]
    except (ValueError, TypeError):
        values = []
    if not values or not all(math.isfinite(v) and v >= 0 for v in values) or sum(values) <= 0:
        raise AppError(code=ErrorCode.VALIDATION_ERROR, status_code=422, message="集中度分析要求各组数值非负且合计大于零。")
    cc = json.dumps(cat_col, ensure_ascii=False)
    vc = json.dumps(val_col, ensure_ascii=False)
    return "pareto", f"result = pareto_analysis(rows, {cc}, {vc})"
