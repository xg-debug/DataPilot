from __future__ import annotations

import csv
import io
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Literal, Optional, Sequence

from fastapi import status
from openpyxl import load_workbook

from app.core.config import Settings, get_settings
from app.core.errors import AppError, ErrorCode

ColumnType = Literal["BOOLEAN", "BIGINT", "DOUBLE", "DATE", "TIMESTAMP", "TEXT"]

_SENSITIVE_PATTERNS = (
    ("phone/mobile", re.compile(r"(?i)(phone|mobile|tel|手机|电话)")),
    ("id_card/identity", re.compile(r"(?i)(id_card|id_no|identity|passport|身份证|护照)")),
    ("email", re.compile(r"(?i)(email|e_mail|邮箱)")),
    ("credential/secret", re.compile(r"(?i)(password|passwd|secret|token|密钥|密码)")),
    ("financial_account", re.compile(r"(?i)(bank_card|card_no|cvv|银行卡|卡号)")),
)

_BOOL_TRUE = {"true", "yes", "是"}
_BOOL_FALSE = {"false", "no", "否"}
_DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d")
_TS_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%Y-%m-%dT%H:%M:%S",
)


@dataclass(frozen=True)
class FileValidationIssue:
    sheet: str
    row_number: Optional[int]
    column: Optional[str]
    raw_value: Optional[str]
    expected_type: Optional[str]
    reason: str
    message: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "sheet": self.sheet,
            "row_number": self.row_number,
            "column": self.column,
            "raw_value": self.raw_value,
            "expected_type": self.expected_type,
            "reason": self.reason,
            "message": self.message,
        }


@dataclass(frozen=True)
class ParsedColumn:
    physical_name: str
    display_name: str
    data_type: ColumnType
    nullable: bool
    sensitive_risk_reason: Optional[str] = None


@dataclass
class ParsedTable:
    logical_name: str
    display_name: str
    object_type: Literal["SHEET", "TABLE"]
    hidden: bool
    columns: List[ParsedColumn]
    rows: List[Dict[str, Any]]
    skipped_empty_rows: int = 0

    @property
    def row_count(self) -> int:
        return len(self.rows)


@dataclass
class SheetPreview:
    name: str
    hidden: bool
    selected_by_default: bool
    row_estimate: int
    column_count: int
    skipped_empty_rows: int
    columns: List[Dict[str, Any]]
    sample_rows: List[Dict[str, Any]]


@dataclass
class FilePreviewResult:
    source_type: Literal["EXCEL", "CSV"]
    detected_encoding: Optional[str]
    sheets: List[SheetPreview]
    issues: List[FileValidationIssue] = field(default_factory=list)


@dataclass
class ParsedFileResult:
    source_type: Literal["EXCEL", "CSV"]
    detected_encoding: Optional[str]
    tables: List[ParsedTable]
    total_rows: int
    skipped_empty_rows: int


def detect_sensitive_reason(column_name: str) -> Optional[str]:
    for reason, pattern in _SENSITIVE_PATTERNS:
        if pattern.search(column_name):
            return f"疑似敏感字段 ({reason})"
    return None


def _is_blank_cell(value: Any) -> bool:
    if value is None:
        return True
    return isinstance(value, str) and value.strip() == ""


def _is_blank_row(row: Sequence[Any]) -> bool:
    return all(_is_blank_cell(cell) for cell in row)


def _slugify_ascii(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", text.strip().lower()).strip("_")
    if slug and slug[0].isdigit():
        slug = f"c_{slug}"
    return slug[:60]


def normalize_table_slug(name: str, index: int) -> str:
    slug = _slugify_ascii(name)
    return slug or f"sheet_{index + 1}"


def _decode_csv_bytes(raw_bytes: bytes, encoding: Optional[str]) -> tuple[str, str]:
    enc = (encoding or "AUTO").upper()
    if enc == "UTF-8-BOM":
        try:
            return raw_bytes.decode("utf-8-sig", errors="strict"), "UTF-8-BOM"
        except UnicodeDecodeError as exc:
            raise AppError(
                code=ErrorCode.IMPORT_VALIDATION_FAILED,
                message="CSV 文件按 UTF-8-BOM 解码失败，请切换编码后重试。",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                details={"encoding": enc, "offset": exc.start},
            ) from exc
    if enc == "UTF-8":
        try:
            text = raw_bytes.decode("utf-8", errors="strict")
            return text.lstrip("\ufeff"), "UTF-8"
        except UnicodeDecodeError as exc:
            raise AppError(
                code=ErrorCode.IMPORT_VALIDATION_FAILED,
                message="CSV 文件按 UTF-8 解码失败，可能为 GB18030 编码，请切换编码。",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                details={"encoding": enc, "offset": exc.start},
            ) from exc
    if enc == "GB18030":
        try:
            return raw_bytes.decode("gb18030", errors="strict"), "GB18030"
        except UnicodeDecodeError as exc:
            raise AppError(
                code=ErrorCode.IMPORT_VALIDATION_FAILED,
                message="CSV 文件按 GB18030 解码失败，请检查文件编码。",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                details={"encoding": enc, "offset": exc.start},
            ) from exc
    if enc == "AUTO":
        if raw_bytes.startswith(b"\xef\xbb\xbf"):
            try:
                return raw_bytes.decode("utf-8-sig", errors="strict"), "UTF-8-BOM"
            except UnicodeDecodeError:
                pass
        try:
            return raw_bytes.decode("utf-8", errors="strict"), "UTF-8"
        except UnicodeDecodeError:
            try:
                return raw_bytes.decode("gb18030", errors="strict"), "GB18030"
            except UnicodeDecodeError as exc:
                raise AppError(
                    code=ErrorCode.IMPORT_VALIDATION_FAILED,
                    message="CSV 无法按 UTF-8 / UTF-8-BOM / GB18030 严格解码，请检查源文件。",
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    details={"offset": exc.start},
                ) from exc
    raise AppError(
        code=ErrorCode.VALIDATION_ERROR,
        message=f"不支持的 CSV 编码格式: {encoding}",
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
    )


def _try_parse_bool(value: Any) -> tuple[bool, Optional[bool]]:
    if isinstance(value, bool):
        return True, value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in _BOOL_TRUE:
            return True, True
        if low in _BOOL_FALSE:
            return True, False
    return False, None


def _try_parse_bigint(value: Any) -> tuple[bool, Optional[int]]:
    if isinstance(value, bool):
        return False, None
    if isinstance(value, int):
        return True, value
    if isinstance(value, float):
        if value.is_integer():
            return True, int(value)
        return False, None
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if re.fullmatch(r"[+-]?\d+", text):
            try:
                return True, int(text)
            except ValueError:
                return False, None
    return False, None


def _try_parse_double(value: Any) -> tuple[bool, Optional[float]]:
    if isinstance(value, bool):
        return False, None
    if isinstance(value, (int, float)):
        return True, float(value)
    if isinstance(value, Decimal):
        return True, float(value)
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        try:
            num = Decimal(text)
            if num.is_finite():
                return True, float(num)
        except (InvalidOperation, ValueError):
            return False, None
    return False, None


def _try_parse_date(value: Any) -> tuple[bool, Optional[date]]:
    if isinstance(value, datetime):
        if value.hour == 0 and value.minute == 0 and value.second == 0 and value.microsecond == 0:
            return True, value.date()
        return False, None
    if isinstance(value, date):
        return True, value
    if isinstance(value, str):
        text = value.strip()
        for fmt in _DATE_FORMATS:
            try:
                return True, datetime.strptime(text, fmt).date()
            except ValueError:
                continue
    return False, None


def _try_parse_timestamp(value: Any) -> tuple[bool, Optional[datetime]]:
    if isinstance(value, datetime):
        return True, value
    if isinstance(value, date):
        return True, datetime(value.year, value.month, value.day)
    if isinstance(value, str):
        text = value.strip()
        for fmt in _TS_FORMATS:
            try:
                return True, datetime.strptime(text, fmt)
            except ValueError:
                continue
        try:
            return True, datetime.fromisoformat(text)
        except ValueError:
            return False, None
    return False, None


def _coerce_value(value: Any, target_type: ColumnType) -> tuple[bool, Any]:
    if _is_blank_cell(value):
        return True, None
    if target_type == "BOOLEAN":
        return _try_parse_bool(value)
    if target_type == "BIGINT":
        return _try_parse_bigint(value)
    if target_type == "DOUBLE":
        return _try_parse_double(value)
    if target_type == "DATE":
        return _try_parse_date(value)
    if target_type == "TIMESTAMP":
        return _try_parse_timestamp(value)
    return True, str(value).strip() if isinstance(value, str) else str(value)


def _infer_column_type(
    non_empty_values: Sequence[Any],
) -> tuple[ColumnType, Optional[ColumnType]]:
    """Return (inferred_type, dominant_strict_type_if_dirty)."""
    if not non_empty_values:
        return "TEXT", None

    candidates: Sequence[ColumnType] = ("BOOLEAN", "BIGINT", "DOUBLE", "DATE", "TIMESTAMP")
    total = len(non_empty_values)
    best_dirty: Optional[ColumnType] = None
    best_ratio = 0.0

    for cand in candidates:
        matched = sum(1 for val in non_empty_values if _coerce_value(val, cand)[0])
        if matched == total:
            return cand, None
        ratio = matched / total
        if matched >= 2 and ratio >= 0.6 and ratio > best_ratio:
            best_dirty = cand
            best_ratio = ratio

    return "TEXT", best_dirty


def _build_columns_and_validate_headers(
    sheet_name: str,
    header_row: Sequence[Any],
) -> tuple[List[tuple[int, str, str]], List[FileValidationIssue]]:
    issues: List[FileValidationIssue] = []
    seen_raw: Dict[str, int] = {}
    seen_slug: Dict[str, int] = {}
    columns: List[tuple[int, str, str]] = []

    for idx, raw_cell in enumerate(header_row):
        display_name = "" if raw_cell is None else str(raw_cell).strip()
        if not display_name:
            display_name = f"col_{idx + 1}"
        raw_key = display_name.lower()
        if raw_key in seen_raw:
            first_idx = seen_raw[raw_key]
            issues.append(
                FileValidationIssue(
                    sheet=sheet_name,
                    row_number=1,
                    column=display_name,
                    raw_value=display_name,
                    expected_type=None,
                    reason="DUPLICATE_COLUMN",
                    message=(
                        f"Sheet「{sheet_name}」第 {first_idx + 1} 列与第 {idx + 1} 列"
                        f"存在重复列名「{display_name}」。"
                    ),
                )
            )
            continue
        seen_raw[raw_key] = idx

        ascii_slug = _slugify_ascii(display_name)
        if ascii_slug:
            if ascii_slug in seen_slug:
                first_idx = seen_slug[ascii_slug]
                issues.append(
                    FileValidationIssue(
                        sheet=sheet_name,
                        row_number=1,
                        column=display_name,
                        raw_value=display_name,
                        expected_type=None,
                        reason="DUPLICATE_COLUMN",
                        message=(
                            f"Sheet「{sheet_name}」第 {first_idx + 1} 列与第 {idx + 1} 列"
                            f"规范化列名冲突（{ascii_slug}）。"
                        ),
                    )
                )
                continue
            seen_slug[ascii_slug] = idx
            physical_name = ascii_slug
        else:
            physical_name = f"col_{idx + 1}"

        columns.append((idx, physical_name, display_name))
    return columns, issues


def _process_raw_sheet(
    *,
    sheet_name: str,
    logical_name: str,
    object_type: Literal["SHEET", "TABLE"],
    hidden: bool,
    raw_rows: Sequence[Sequence[Any]],
    column_types: Optional[Dict[str, ColumnType]],
    settings: Settings,
    started_at: float,
    running_total_rows: int,
) -> tuple[ParsedTable, List[FileValidationIssue]]:
    issues: List[FileValidationIssue] = []
    if not raw_rows:
        issues.append(
            FileValidationIssue(
                sheet=sheet_name,
                row_number=None,
                column=None,
                raw_value=None,
                expected_type=None,
                reason="EMPTY_SHEET",
                message=f"Sheet「{sheet_name}」没有任何数据。",
            )
        )
        return (
            ParsedTable(
                logical_name=logical_name,
                display_name=sheet_name,
                object_type=object_type,
                hidden=hidden,
                columns=[],
                rows=[],
                skipped_empty_rows=0,
            ),
            issues,
        )

    header_idx: Optional[int] = None
    skipped_empty_rows = 0
    for idx, row in enumerate(raw_rows):
        if _is_blank_row(row):
            skipped_empty_rows += 1
            continue
        header_idx = idx
        break

    if header_idx is None:
        issues.append(
            FileValidationIssue(
                sheet=sheet_name,
                row_number=None,
                column=None,
                raw_value=None,
                expected_type=None,
                reason="EMPTY_SHEET",
                message=f"Sheet「{sheet_name}」仅包含空白行。",
            )
        )
        return (
            ParsedTable(
                logical_name=logical_name,
                display_name=sheet_name,
                object_type=object_type,
                hidden=hidden,
                columns=[],
                rows=[],
                skipped_empty_rows=skipped_empty_rows,
            ),
            issues,
        )

    header_row = raw_rows[header_idx]
    col_defs, header_issues = _build_columns_and_validate_headers(sheet_name, header_row)
    issues.extend(header_issues)

    data_rows: List[tuple[int, Sequence[Any]]] = []
    for offset, row in enumerate(raw_rows[header_idx + 1 :], start=header_idx + 2):
        if time.monotonic() - started_at > settings.import_timeout_seconds:
            raise AppError(
                code=ErrorCode.RESOURCE_LIMIT_EXCEEDED,
                message="文件解析耗时超出系统配置的导入时限。",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                details={"import_timeout_seconds": settings.import_timeout_seconds},
            )
        if _is_blank_row(row):
            skipped_empty_rows += 1
            continue
        data_rows.append((offset, row))
        if len(data_rows) > settings.import_max_rows_per_table:
            raise AppError(
                code=ErrorCode.RESOURCE_LIMIT_EXCEEDED,
                message=(
                    f"表「{sheet_name}」行数超过单表上限（{settings.import_max_rows_per_table} 行），"
                    "已拒绝导入且未截断数据。"
                ),
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                details={
                    "sheet": sheet_name,
                    "import_max_rows_per_table": settings.import_max_rows_per_table,
                },
            )
        if running_total_rows + len(data_rows) > settings.import_max_total_rows:
            raise AppError(
                code=ErrorCode.RESOURCE_LIMIT_EXCEEDED,
                message=(
                    f"导入总行数超过系统上限（{settings.import_max_total_rows} 行），"
                    "已拒绝导入且未截断数据。"
                ),
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                details={"import_max_total_rows": settings.import_max_total_rows},
            )

    parsed_columns: List[ParsedColumn] = []
    col_target_types: List[ColumnType] = []

    for col_idx, physical_name, display_name in col_defs:
        values = [row[col_idx] if col_idx < len(row) else None for _rn, row in data_rows]
        nullable = any(_is_blank_cell(v) for v in values)
        non_empty = [v for v in values if not _is_blank_cell(v)]

        override_type = None
        if column_types:
            override_type = column_types.get(physical_name) or column_types.get(display_name)

        if override_type:
            target_type = override_type
            for row_num, row in data_rows:
                cell_val = row[col_idx] if col_idx < len(row) else None
                if _is_blank_cell(cell_val):
                    continue
                ok, _ = _coerce_value(cell_val, target_type)
                if not ok:
                    issues.append(
                        FileValidationIssue(
                            sheet=sheet_name,
                            row_number=row_num,
                            column=display_name,
                            raw_value=str(cell_val),
                            expected_type=target_type,
                            reason="TYPE_CONVERSION_ERROR",
                            message=(
                                f"Sheet「{sheet_name}」第 {row_num} 行字段「{display_name}」"
                                f"原值 {cell_val!r} 无法转为 {target_type}。"
                            ),
                        )
                    )
        else:
            inferred_type, dirty_candidate = _infer_column_type(non_empty)
            if dirty_candidate is not None:
                target_type = dirty_candidate
                for row_num, row in data_rows:
                    cell_val = row[col_idx] if col_idx < len(row) else None
                    if _is_blank_cell(cell_val):
                        continue
                    ok, _ = _coerce_value(cell_val, dirty_candidate)
                    if not ok:
                        issues.append(
                            FileValidationIssue(
                                sheet=sheet_name,
                                row_number=row_num,
                                column=display_name,
                                raw_value=str(cell_val),
                                expected_type=dirty_candidate,
                                reason="TYPE_CONVERSION_ERROR",
                                message=(
                                    f"Sheet「{sheet_name}」第 {row_num} 行字段「{display_name}」"
                                    f"原值 {cell_val!r} 无法转为 {dirty_candidate}（禁止静默丢弃异常行）。"
                                ),
                            )
                        )
            else:
                target_type = inferred_type

        col_target_types.append(target_type)
        parsed_columns.append(
            ParsedColumn(
                physical_name=physical_name,
                display_name=display_name,
                data_type=target_type,
                nullable=nullable,
                sensitive_risk_reason=detect_sensitive_reason(display_name)
                or detect_sensitive_reason(physical_name),
            )
        )

    coerced_rows: List[Dict[str, Any]] = []
    if not issues:
        for _row_num, row in data_rows:
            record: Dict[str, Any] = {}
            for (col_idx, physical_name, _display), target_type in zip(col_defs, col_target_types):
                raw_val = row[col_idx] if col_idx < len(row) else None
                _ok, converted = _coerce_value(raw_val, target_type)
                record[physical_name] = converted
            coerced_rows.append(record)

    return (
        ParsedTable(
            logical_name=logical_name,
            display_name=sheet_name,
            object_type=object_type,
            hidden=hidden,
            columns=parsed_columns,
            rows=coerced_rows,
            skipped_empty_rows=skipped_empty_rows,
        ),
        issues,
    )


def _check_file_extension_and_size(
    filename: str,
    raw_bytes: bytes,
    settings: Settings,
) -> Literal["EXCEL", "CSV"]:
    if not raw_bytes:
        raise AppError(
            code=ErrorCode.IMPORT_VALIDATION_FAILED,
            message="上传文件不能为空。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    max_bytes = max(1, settings.upload_max_mb) * 1024 * 1024
    if len(raw_bytes) > max_bytes:
        raise AppError(
            code=ErrorCode.RESOURCE_LIMIT_EXCEEDED,
            message=f"上传文件超过大小上限（{settings.upload_max_mb} MB），已拒绝导入。",
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            details={"upload_max_mb": settings.upload_max_mb, "size_bytes": len(raw_bytes)},
        )

    lower = (filename or "").lower().strip()
    if lower.endswith(".xlsx"):
        return "EXCEL"
    if lower.endswith(".csv"):
        return "CSV"
    if lower.endswith(".xls"):
        raise AppError(
            code=ErrorCode.IMPORT_VALIDATION_FAILED,
            message="仅支持新版 .xlsx 格式工作簿，不支持旧版 .xls 文件（P-02）。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    raise AppError(
        code=ErrorCode.IMPORT_VALIDATION_FAILED,
        message="不支持的文件格式，仅接收 .xlsx 或 .csv 文件。",
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
    )


def _load_raw_sheets(
    *,
    source_type: Literal["EXCEL", "CSV"],
    filename: str,
    raw_bytes: bytes,
    csv_encoding: Optional[str],
    selected_sheets: Optional[List[str]],
    settings: Settings,
    include_unselected_metadata: bool,
) -> tuple[Optional[str], List[tuple[str, bool, bool, List[List[Any]]]]]:
    if source_type == "CSV":
        text, detected = _decode_csv_bytes(raw_bytes, csv_encoding)
        reader = csv.reader(io.StringIO(text))
        rows = [list(row) for row in reader]
        sheet_title = re.sub(r"\.csv$", "", filename.rsplit("/", 1)[-1], flags=re.IGNORECASE) or "csv_data"
        return detected, [(sheet_title, False, True, rows)]

    try:
        wb = load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    except Exception as exc:
        raise AppError(
            code=ErrorCode.IMPORT_VALIDATION_FAILED,
            message="Excel (.xlsx) 文件损坏或无法解析。",
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            details={"error": type(exc).__name__},
        ) from exc

    try:
        chosen_set = set(selected_sheets) if selected_sheets is not None else None
        if chosen_set is not None:
            available_titles = set(wb.sheetnames)
            missing = sorted(chosen_set - available_titles)
            if missing:
                raise AppError(
                    code=ErrorCode.IMPORT_VALIDATION_FAILED,
                    message=f"选择的 Sheet 不存在: {', '.join(missing)}",
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    details={"missing_sheets": missing},
                )

        result: List[tuple[str, bool, bool, List[List[Any]]]] = []
        selected_count = 0
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            hidden = ws.sheet_state != "visible"
            is_selected = (sheet_name in chosen_set) if chosen_set is not None else (not hidden)
            if is_selected:
                selected_count += 1
            if not is_selected and not include_unselected_metadata:
                continue
            rows = [list(row) for row in ws.iter_rows(values_only=True)]
            result.append((sheet_name, hidden, is_selected, rows))

        if selected_count > settings.import_max_sheets:
            raise AppError(
                code=ErrorCode.RESOURCE_LIMIT_EXCEEDED,
                message=f"选择的 Sheet 数量超过上限（最多 {settings.import_max_sheets} 个）。",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                details={
                    "selected_sheets": selected_count,
                    "import_max_sheets": settings.import_max_sheets,
                },
            )
        if not include_unselected_metadata and selected_count == 0:
            raise AppError(
                code=ErrorCode.IMPORT_VALIDATION_FAILED,
                message="请至少选择一个可见或显式勾选的 Sheet 进行导入（AC-45）。",
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        return None, result
    finally:
        wb.close()


def preview_file(
    *,
    filename: str,
    raw_bytes: bytes,
    csv_encoding: Optional[str] = None,
    selected_sheets: Optional[List[str]] = None,
    column_types: Optional[Dict[str, ColumnType]] = None,
    settings: Optional[Settings] = None,
) -> FilePreviewResult:
    """Preview sheets, encoding, inferred types, skipped empty rows, and strict issues."""
    cfg = settings or get_settings()
    started_at = time.monotonic()
    source_type = _check_file_extension_and_size(filename, raw_bytes, cfg)
    detected_encoding, loaded_sheets = _load_raw_sheets(
        source_type=source_type,
        filename=filename,
        raw_bytes=raw_bytes,
        csv_encoding=csv_encoding,
        selected_sheets=selected_sheets,
        settings=cfg,
        include_unselected_metadata=True,
    )

    previews: List[SheetPreview] = []
    all_issues: List[FileValidationIssue] = []
    total_rows = 0

    for idx, (sheet_name, hidden, is_selected, raw_rows) in enumerate(loaded_sheets):
        parsed_tbl, issues = _process_raw_sheet(
            sheet_name=sheet_name,
            logical_name=normalize_table_slug(sheet_name, idx),
            object_type="SHEET" if source_type == "EXCEL" else "TABLE",
            hidden=hidden,
            raw_rows=raw_rows,
            column_types=column_types,
            settings=cfg,
            started_at=started_at,
            running_total_rows=total_rows,
        )
        if is_selected:
            all_issues.extend(issues)
            total_rows += parsed_tbl.row_count
        sample_rows = [
            {
                col.physical_name: (
                    str(val) if isinstance(val, (date, datetime)) else val
                )
                for col, val in zip(
                    parsed_tbl.columns,
                    [row.get(col.physical_name) for col in parsed_tbl.columns],
                )
            }
            for row in parsed_tbl.rows[:10]
        ]
        previews.append(
            SheetPreview(
                name=sheet_name,
                hidden=hidden,
                selected_by_default=not hidden,
                row_estimate=len(parsed_tbl.rows),
                column_count=len(parsed_tbl.columns),
                skipped_empty_rows=parsed_tbl.skipped_empty_rows,
                columns=[
                    {
                        "physical_name": c.physical_name,
                        "display_name": c.display_name,
                        "data_type": c.data_type,
                        "nullable": c.nullable,
                        "sensitive_risk_reason": c.sensitive_risk_reason,
                    }
                    for c in parsed_tbl.columns
                ],
                sample_rows=sample_rows,
            )
        )

    return FilePreviewResult(
        source_type=source_type,
        detected_encoding=detected_encoding,
        sheets=previews,
        issues=all_issues,
    )


def parse_file_strict(
    *,
    filename: str,
    raw_bytes: bytes,
    csv_encoding: Optional[str] = None,
    selected_sheets: Optional[List[str]] = None,
    column_types: Optional[Dict[str, ColumnType]] = None,
    settings: Optional[Settings] = None,
) -> ParsedFileResult:
    """Strictly parse and validate Excel/CSV; raise IMPORT_VALIDATION_FAILED on any error."""
    cfg = settings or get_settings()
    started_at = time.monotonic()
    source_type = _check_file_extension_and_size(filename, raw_bytes, cfg)
    detected_encoding, loaded_sheets = _load_raw_sheets(
        source_type=source_type,
        filename=filename,
        raw_bytes=raw_bytes,
        csv_encoding=csv_encoding,
        selected_sheets=selected_sheets,
        settings=cfg,
        include_unselected_metadata=False,
    )

    tables: List[ParsedTable] = []
    all_issues: List[FileValidationIssue] = []
    total_rows = 0
    total_skipped = 0

    for idx, (sheet_name, hidden, _is_selected, raw_rows) in enumerate(loaded_sheets):
        parsed_tbl, issues = _process_raw_sheet(
            sheet_name=sheet_name,
            logical_name=normalize_table_slug(sheet_name, idx),
            object_type="SHEET" if source_type == "EXCEL" else "TABLE",
            hidden=hidden,
            raw_rows=raw_rows,
            column_types=column_types,
            settings=cfg,
            started_at=started_at,
            running_total_rows=total_rows,
        )
        all_issues.extend(issues)
        total_rows += parsed_tbl.row_count
        total_skipped += parsed_tbl.skipped_empty_rows
        tables.append(parsed_tbl)

    if all_issues:
        raise AppError(
            code=ErrorCode.IMPORT_VALIDATION_FAILED,
            message=all_issues[0].message,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            details={
                "issue_count": len(all_issues),
                "skipped_empty_rows": total_skipped,
                "issues": [issue.to_dict() for issue in all_issues[:50]],
            },
        )

    return ParsedFileResult(
        source_type=source_type,
        detected_encoding=detected_encoding,
        tables=tables,
        total_rows=total_rows,
        skipped_empty_rows=total_skipped,
    )
