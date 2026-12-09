from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from scripts.eval.failure_attribution import CANONICAL_SEVEN_NODES
from scripts.eval.trace_models import EvalRunReport


@dataclass(frozen=True)
class AblationProfileConfig:
    name: str
    label: str
    enable_semantic_rules: bool
    enable_confirmed_metrics: bool
    enable_hybrid_retrieval: bool
    enable_attribution_decomposition: bool
    enable_sandbox: bool


ABLATION_PROFILES: dict[str, AblationProfileConfig] = {
    "baseline": AblationProfileConfig(
        name="baseline",
        label="Baseline（纯底层表结构）",
        enable_semantic_rules=False,
        enable_confirmed_metrics=False,
        enable_hybrid_retrieval=False,
        enable_attribution_decomposition=False,
        enable_sandbox=False,
    ),
    "semantics_rules": AblationProfileConfig(
        name="semantics_rules",
        label="+ 语义指标与表级规则库",
        enable_semantic_rules=True,
        enable_confirmed_metrics=True,
        enable_hybrid_retrieval=False,
        enable_attribution_decomposition=False,
        enable_sandbox=False,
    ),
    "hybrid_retrieval": AblationProfileConfig(
        name="hybrid_retrieval",
        label="+ 混合检索（Schema Linking 剪枝）",
        enable_semantic_rules=True,
        enable_confirmed_metrics=True,
        enable_hybrid_retrieval=True,
        enable_attribution_decomposition=False,
        enable_sandbox=False,
    ),
    "full_v15": AblationProfileConfig(
        name="full_v15",
        label="完整 V1.5（+ 归因引擎 + 统计沙箱）",
        enable_semantic_rules=True,
        enable_confirmed_metrics=True,
        enable_hybrid_retrieval=True,
        enable_attribution_decomposition=True,
        enable_sandbox=True,
    ),
}

CANONICAL_PROFILE_ORDER: Sequence[str] = (
    "baseline",
    "semantics_rules",
    "hybrid_retrieval",
    "full_v15",
)


def compare_reports(old: EvalRunReport, new: EvalRunReport) -> dict[str, Any]:
    """Compute quantitative deltas between two evaluation runs (AC-68 --compare)."""
    dim_deltas = {
        dim: round(new.avg_dimensions.get(dim, 0.0) - old.avg_dimensions.get(dim, 0.0), 2)
        for dim in ("D1", "D2", "D3", "D4", "D5", "D6")
    }
    node_deltas = {
        node: new.node_failure_counts.get(node, 0) - old.node_failure_counts.get(node, 0)
        for node in CANONICAL_SEVEN_NODES
    }
    old_by_id = {r.case_id: r for r in old.results}
    regressions: list[dict[str, Any]] = []
    improvements: list[dict[str, Any]] = []
    for nr in new.results:
        orr = old_by_id.get(nr.case_id)
        if orr is None:
            continue
        delta = round(nr.weighted_score - orr.weighted_score, 2)
        if orr.passed and not nr.passed:
            regressions.append({"case_id": nr.case_id, "old_score": orr.weighted_score, "new_score": nr.weighted_score})
        elif not orr.passed and nr.passed or delta >= 15.0:
            improvements.append({"case_id": nr.case_id, "old_score": orr.weighted_score, "new_score": nr.weighted_score})

    old_tokens = old.total_fast_tokens + old.total_strong_tokens
    new_tokens = new.total_fast_tokens + new.total_strong_tokens
    return {
        "old_profile": old.profile,
        "new_profile": new.profile,
        "suite_name": new.suite_name,
        "score_delta": round(new.avg_weighted_score - old.avg_weighted_score, 2),
        "pass_rate_delta": round(new.pass_rate - old.pass_rate, 2),
        "dimension_deltas": dim_deltas,
        "p50_duration_delta_ms": new.p50_duration_ms - old.p50_duration_ms,
        "p95_duration_delta_ms": new.p95_duration_ms - old.p95_duration_ms,
        "token_delta": new_tokens - old_tokens,
        "node_failure_deltas": node_deltas,
        "regressions": regressions,
        "improvements": improvements,
    }


def render_compare_markdown(old: EvalRunReport, new: EvalRunReport) -> str:
    diff = compare_reports(old, new)
    lines = [
        f"# DataPilot 评测版本对比报告（`{old.profile}` -> `{new.profile}`）",
        "",
        f"- 评测集：`{new.suite_name}`（样本数 {new.total_cases}）",
        f"- 数据来源：{new.dataset_source}",
        "",
        "## 1. 核心指标对比",
        "",
        "| 指标 | 旧版本 (`" + old.profile + "`) | 新版本 (`" + new.profile + "`) | 变化 |",
        "|---|---|---|---|",
        f"| 综合 6D 均分 | {old.avg_weighted_score:.2f} | {new.avg_weighted_score:.2f} | {diff['score_delta']:+.2f} |",
        f"| 用例通过率 | {old.pass_rate:.1f}% | {new.pass_rate:.1f}% | {diff['pass_rate_delta']:+.1f}% |",
        f"| P50 延迟 (ms) | {old.p50_duration_ms} | {new.p50_duration_ms} | {diff['p50_duration_delta_ms']:+d} |",
        f"| P95 延迟 (ms) | {old.p95_duration_ms} | {new.p95_duration_ms} | {diff['p95_duration_delta_ms']:+d} |",
        f"| 总 Token 消耗 (Fast/Strong) | {old.total_fast_tokens}/{old.total_strong_tokens} | {new.total_fast_tokens}/{new.total_strong_tokens} | {diff['token_delta']:+d} |",
        "",
        "## 2. 六维明细变化",
        "",
        "| 维度 | 旧版本 | 新版本 | 变化 |",
        "|---|---|---|---|",
    ]
    for dim in ("D1", "D2", "D3", "D4", "D5", "D6"):
        ov = old.avg_dimensions.get(dim, 0.0)
        nv = new.avg_dimensions.get(dim, 0.0)
        lines.append(f"| {dim} | {ov:.2f} | {nv:.2f} | {diff['dimension_deltas'][dim]:+.2f} |")

    lines.extend(
        [
            "",
            "## 3. 7 节点失败分布对比",
            "",
            "| 节点 | 旧版本失败数 | 新版本失败数 | 变化 |",
            "|---|---|---|---|",
        ]
    )
    for node in CANONICAL_SEVEN_NODES:
        oc = old.node_failure_counts.get(node, 0)
        nc = new.node_failure_counts.get(node, 0)
        lines.append(f"| `{node}` | {oc} | {nc} | {diff['node_failure_deltas'][node]:+d} |")

    lines.extend(["", f"- 新增提升样本：{len(diff['improvements'])} 个；退化样本：{len(diff['regressions'])} 个"])
    if diff["regressions"]:
        lines.append("- 退化清单：" + ", ".join(r["case_id"] for r in diff["regressions"]))
    return "\n".join(lines) + "\n"


def render_ablation_matrix_markdown(reports: Sequence[EvalRunReport]) -> str:
    lines = [
        "# DataPilot V1.5 四组消融对照实验报告",
        "",
        f"- 数据来源：{reports[0].dataset_source if reports else 'N/A'}",
        f"- 每组评测样本数：{reports[0].total_cases if reports else 0}",
        "",
        "| 实验组 | 6D 均分 | 通过率 | D1 因子 | D2 诊断树 | D3 工具 | D5 SQL | D6 忠实度 | P50 (ms) | Fast/Strong Tokens |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for rep in reports:
        label = ABLATION_PROFILES[rep.profile].label if rep.profile in ABLATION_PROFILES else rep.profile
        d = rep.avg_dimensions
        lines.append(
            f"| {label} | {rep.avg_weighted_score:.2f} | {rep.pass_rate:.1f}% | "
            f"{d.get('D1', 0.0):.1f} | {d.get('D2', 0.0):.1f} | {d.get('D3', 0.0):.1f} | "
            f"{d.get('D5', 0.0):.1f} | {d.get('D6', 0.0):.1f} | {rep.p50_duration_ms} | "
            f"{rep.total_fast_tokens}/{rep.total_strong_tokens} |"
        )
    lines.extend(
        [
            "",
            "## 7 节点失败分布矩阵",
            "",
            "| 实验组 | intent | retrieval | plan | sql_guard | execution | attribution | synthesis |",
            "|---|---|---|---|---|---|---|---|",
        ]
    )
    for rep in reports:
        c = rep.node_failure_counts
        lines.append(
            f"| `{rep.profile}` | {c.get('intent', 0)} | {c.get('retrieval', 0)} | {c.get('plan', 0)} | "
            f"{c.get('sql_guard', 0)} | {c.get('execution', 0)} | {c.get('attribution', 0)} | {c.get('synthesis', 0)} |"
        )
    return "\n".join(lines) + "\n"
