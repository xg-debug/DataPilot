from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List, Literal, Optional

from fastapi import status
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.errors import AppError, ErrorCode


class MetricFactorSpec(BaseModel):
    """Atomic column or ratio factor within a declarative metric decomposition."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=64)
    label: str = Field(..., min_length=1, max_length=120)
    kind: Literal["column", "ratio"] = "column"
    column_field_id: Optional[str] = Field(default=None, max_length=64)
    numerator_field_id: Optional[str] = Field(default=None, max_length=64)
    denominator_field_id: Optional[str] = Field(default=None, max_length=64)


class MetricDecompositionSpec(BaseModel):
    """Declarative decomposition structure for MULTIPLICATIVE / ADDITIVE / RATIO metrics."""

    model_config = ConfigDict(extra="forbid")

    total_field_id: str = Field(..., min_length=1, max_length=64)
    factors: List[MetricFactorSpec] = Field(default_factory=list)


class AttributionDimensionSpec(BaseModel):
    """Authorized categorical dimension used for recursive fluctuation drill-down."""

    model_config = ConfigDict(extra="forbid")

    field_id: str = Field(..., min_length=1, max_length=64)
    label: str = Field(..., min_length=1, max_length=120)
    perspective: Literal["goods", "place", "user", "business", "other"] = "business"


def extract_decomposition_field_ids(
    decomposition: Optional[Dict[str, Any]],
    attribution_dimensions: Optional[List[Dict[str, Any]]],
) -> set[str]:
    """Collect all DatasetField IDs referenced by formula decomposition or attribution dims."""
    ids: set[str] = set()
    if isinstance(decomposition, dict):
        if decomposition.get("total_field_id"):
            ids.add(str(decomposition["total_field_id"]))
        for factor in decomposition.get("factors") or []:
            if not isinstance(factor, dict):
                continue
            for key in ("column_field_id", "numerator_field_id", "denominator_field_id"):
                if factor.get(key):
                    ids.add(str(factor[key]))
    for dim in attribution_dimensions or []:
        if isinstance(dim, dict) and dim.get("field_id"):
            ids.add(str(dim["field_id"]))
    return ids


def _check_field_ref(
    field_id: Optional[str],
    *,
    table_fields_by_id: Dict[str, Any],
    target_status: str,
    context_label: str,
) -> str:
    fid = str(field_id or "").strip()
    fld = table_fields_by_id.get(fid)
    if fld is None:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message=f"{context_label}引用的字段不属于当前指标所属数据表或已停用。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    allowed = fld.is_query_allowed if hasattr(fld, "is_query_allowed") else bool(fld.get("is_query_allowed", True))
    phys = fld.physical_name if hasattr(fld, "physical_name") else str(fld.get("physical_name") or fid)
    if target_status == "ACTIVE" and not allowed:
        raise AppError(
            code=ErrorCode.FORBIDDEN,
            message=f"{context_label}引用了禁止问数字段「{phys}」，无法启用。",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    return fid


def validate_metric_decomposition(
    *,
    formula_type: str,
    metric_field_id: Optional[str],
    decomposition: Optional[Dict[str, Any]],
    attribution_dimensions: List[Dict[str, Any]],
    table_fields_by_id: Dict[str, Any],
    target_status: str,
) -> tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """Validate declarative metric decomposition and enforce multiplicative symbolic identity (AC-64)."""
    normalized_dims: List[Dict[str, Any]] = []
    seen_dims: set[str] = set()
    for raw_dim in attribution_dimensions or []:
        try:
            dim = AttributionDimensionSpec.model_validate(raw_dim)
        except ValidationError as exc:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                message=f"归因维度定义格式不合法: {exc}",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            ) from exc
        fid = _check_field_ref(
            dim.field_id,
            table_fields_by_id=table_fields_by_id,
            target_status=target_status,
            context_label=f"归因维度「{dim.label}」",
        )
        if fid not in seen_dims:
            seen_dims.add(fid)
            normalized_dims.append(dim.model_dump())

    if formula_type == "SIMPLE":
        if decomposition is None:
            return None, normalized_dims
        try:
            decomp = MetricDecompositionSpec.model_validate(decomposition)
        except ValidationError as exc:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                message=f"指标拆解结构格式不合法: {exc}",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            ) from exc
        _check_field_ref(
            decomp.total_field_id,
            table_fields_by_id=table_fields_by_id,
            target_status=target_status,
            context_label="拆解主指标字段",
        )
        return decomp.model_dump(), normalized_dims

    if decomposition is None:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message=f"公式类型 {formula_type} 必须提供 decomposition 拆解定义。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    try:
        decomp = MetricDecompositionSpec.model_validate(decomposition)
    except ValidationError as exc:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message=f"指标拆解结构格式不合法: {exc}",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        ) from exc

    total_fid = _check_field_ref(
        decomp.total_field_id,
        table_fields_by_id=table_fields_by_id,
        target_status=target_status,
        context_label="拆解主指标字段",
    )
    if metric_field_id and total_fid != str(metric_field_id):
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="拆解主指标字段 total_field_id 必须与指标聚合字段保持一致。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    if formula_type == "ADDITIVE":
        if not normalized_dims:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                message="加法拆解（ADDITIVE）至少需要配置 1 个归因维度。",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        return decomp.model_dump(), normalized_dims

    if formula_type == "RATIO":
        ratio_factors = [f for f in decomp.factors if f.kind == "ratio"]
        if len(decomp.factors) != 1 or not ratio_factors:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                message="比率指标（RATIO）必须包含恰好 1 个 ratio 因子（分子/分母）。",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        rf = ratio_factors[0]
        num_fid = _check_field_ref(
            rf.numerator_field_id,
            table_fields_by_id=table_fields_by_id,
            target_status=target_status,
            context_label=f"因子「{rf.label}」分子",
        )
        den_fid = _check_field_ref(
            rf.denominator_field_id,
            table_fields_by_id=table_fields_by_id,
            target_status=target_status,
            context_label=f"因子「{rf.label}」分母",
        )
        if num_fid == den_fid:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                message="比率因子的分子与分母不能为同一字段。",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        return decomp.model_dump(), normalized_dims

    # MULTIPLICATIVE: enforce symbolic numerator/denominator cancellation == total_field_id
    if len(decomp.factors) < 2:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="乘法漏斗拆解（MULTIPLICATIVE）至少需要 2 个因子。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    num_counts: Counter[str] = Counter()
    den_counts: Counter[str] = Counter()
    for factor in decomp.factors:
        if factor.kind == "column":
            col_fid = _check_field_ref(
                factor.column_field_id,
                table_fields_by_id=table_fields_by_id,
                target_status=target_status,
                context_label=f"乘法因子「{factor.label}」字段",
            )
            num_counts[col_fid] += 1
        else:
            num_fid = _check_field_ref(
                factor.numerator_field_id,
                table_fields_by_id=table_fields_by_id,
                target_status=target_status,
                context_label=f"乘法因子「{factor.label}」分子",
            )
            den_fid = _check_field_ref(
                factor.denominator_field_id,
                table_fields_by_id=table_fields_by_id,
                target_status=target_status,
                context_label=f"乘法因子「{factor.label}」分母",
            )
            if num_fid == den_fid:
                raise AppError(
                    code=ErrorCode.VALIDATION_ERROR,
                    message=f"乘法因子「{factor.label}」的分子与分母不能相同。",
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                )
            num_counts[num_fid] += 1
            den_counts[den_fid] += 1

    # Symbolic cancellation across numerators and denominators
    for fid in list(num_counts.keys() & den_counts.keys()):
        cancelled = min(num_counts[fid], den_counts[fid])
        num_counts[fid] -= cancelled
        den_counts[fid] -= cancelled
        if num_counts[fid] == 0:
            del num_counts[fid]
        if den_counts[fid] == 0:
            del den_counts[fid]

    if den_counts or num_counts != Counter({total_fid: 1}):
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="乘法拆解公式未通过恒等式校验：各因子连乘约分结果必须严格等于主指标字段。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    return decomp.model_dump(), normalized_dims


def draft_metric_formula_heuristic(
    *,
    table_id: str,
    table_fields: List[Dict[str, Any]],
    metric_name: str = "",
    total_field_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Draft a validated DRAFT metric decomposition formula & orthogonal dimensions from table fields."""
    allowed = [f for f in table_fields if f.get("is_query_allowed", True)]
    if not allowed:
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            message="当前数据表没有可用于公式草拟的允许问数字段。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    def _find_field(hints: tuple[str, ...]) -> Optional[Dict[str, Any]]:
        for fld in allowed:
            hay = f"{fld.get('physical_name', '')} {fld.get('display_name', '')}".lower()
            if any(h in hay for h in hints):
                return fld
        return None

    numeric_types = ("INT", "BIGINT", "DECIMAL", "NUMERIC", "FLOAT", "DOUBLE")
    numeric_fields = [
        f for f in allowed if any(nt in str(f.get("data_type") or "").upper() for nt in numeric_types)
    ]
    dim_fields = [
        f
        for f in allowed
        if not any(nt in str(f.get("data_type") or "").upper() for nt in numeric_types)
        and not any(
            k in str(f.get("physical_name") or "").lower()
            for k in ("date", "time", "month", "period", "_at", "_id")
        )
    ]

    uv_field = _find_field(("ipv_uv", "uv", "visitor", "visits", "曝光", "访客"))
    ord_field = _find_field(("ord_cnt", "order_cnt", "orders", "下单", "订单数"))
    amt_field = (
        next((f for f in allowed if str(f["id"]) == str(total_field_id)), None)
        if total_field_id
        else _find_field(("pay_amt", "gmv", "amount", "revenue", "交易额", "销售额", "金额"))
    )

    dims = [
        {
            "field_id": str(f["id"]),
            "label": str(f.get("display_name") or f["physical_name"]),
            "perspective": (
                "goods"
                if any(k in str(f.get("physical_name") or "").lower() for k in ("cat", "prod", "item", "品类", "商品"))
                else "place"
                if any(k in str(f.get("physical_name") or "").lower() for k in ("channel", "region", "area", "渠道", "地区"))
                else "business"
            ),
        }
        for f in dim_fields[:4]
    ]

    if amt_field and uv_field and ord_field and len(
        {str(amt_field["id"]), str(uv_field["id"]), str(ord_field["id"])}
    ) == 3:
        formula_type = "MULTIPLICATIVE"
        decomposition = {
            "total_field_id": str(amt_field["id"]),
            "factors": [
                {
                    "name": "UV",
                    "label": "访客数",
                    "kind": "column",
                    "column_field_id": str(uv_field["id"]),
                },
                {
                    "name": "CVR",
                    "label": "转化率",
                    "kind": "ratio",
                    "numerator_field_id": str(ord_field["id"]),
                    "denominator_field_id": str(uv_field["id"]),
                },
                {
                    "name": "AOV",
                    "label": "客单价",
                    "kind": "ratio",
                    "numerator_field_id": str(amt_field["id"]),
                    "denominator_field_id": str(ord_field["id"]),
                },
            ],
        }
        total_fid = str(amt_field["id"])
    else:
        target_num = amt_field or (numeric_fields[0] if numeric_fields else allowed[0])
        total_fid = str(target_num["id"])
        if not dims:
            fallback_dim = next((f for f in allowed if str(f["id"]) != total_fid), allowed[0])
            dims = [
                {
                    "field_id": str(fallback_dim["id"]),
                    "label": str(fallback_dim.get("display_name") or fallback_dim["physical_name"]),
                    "perspective": "business",
                }
            ]
        formula_type = "ADDITIVE"
        decomposition = {"total_field_id": total_fid, "factors": []}

    table_map = {str(f["id"]): f for f in allowed}
    validated_decomp, validated_dims = validate_metric_decomposition(
        formula_type=formula_type,
        metric_field_id=total_fid,
        decomposition=decomposition,
        attribution_dimensions=dims,
        table_fields_by_id=table_map,
        target_status="DRAFT",
    )
    return {
        "table_id": table_id,
        "metric_name": metric_name or "草稿指标",
        "field_id": total_fid,
        "aggregation": "SUM",
        "formula_type": formula_type,
        "decomposition": validated_decomp,
        "attribution_dimensions": validated_dims,
        "status": "DRAFT",
    }
