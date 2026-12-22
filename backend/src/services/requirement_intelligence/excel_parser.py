"""Excel (.xlsx) and CSV parsing module for Requirement Intelligence.

Scope (Phase 1 / Slice 1):
- Plain ``.csv`` files via Python stdlib ``csv``
- Modern ``.xlsx`` workbooks via lazy ``openpyxl`` import (``read_only=True, data_only=True``)
- Legacy binary ``.xls``, ``.pdf``, and ``.docx`` are explicitly rejected.

Multi-sheet ``.xlsx`` selection behavior:
- If ``sheet_name`` is explicitly provided, that sheet is parsed (raising ``ValueError``
  if it does not exist).
- Otherwise the workbook's active sheet (``wb.active``) is parsed, and a warning is
  included in ``ExcelParseResult.warnings`` when multiple sheets are present.
"""

from __future__ import annotations

import csv
import datetime
import io
import logging
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from src.services.requirement_intelligence.config import ALLOWED_UPLOAD_EXTENSIONS
from src.services.requirement_intelligence.models import (
    ExcelParsedRow,
    ExcelParseResult,
)

logger = logging.getLogger("sap_cds_platform.requirement_intelligence.excel_parser")

# Guard against loading unexpectedly large uploads into memory (10 MB).
MAX_UPLOAD_BYTES: int = 10 * 1024 * 1024

# Canonical header alias map aligned with ADLC routes_excel.py.
HEADER_ALIASES: Dict[str, str] = {
    "req number": "req_number",
    "req_number": "req_number",
    "requirement number": "req_number",
    "requirement id": "req_number",
    "req id": "req_number",
    "req no": "req_number",
    "req #": "req_number",
    "req#": "req_number",
    "#": "req_number",
    "id": "req_number",
    "req details": "req_details",
    "req_details": "req_details",
    "requirement details": "req_details",
    "requirement description": "req_details",
    "details": "req_details",
    "description": "req_details",
    "requirement": "req_details",
    "name": "req_details",
    "system to get": "system_to_get",
    "system_to_get": "system_to_get",
    "source system": "system_to_get",
    "source_system": "system_to_get",
    "system": "system_to_get",
    "source": "system_to_get",
    "target system": "system_to_get",
    "kpi details": "kpi_details",
    "kpi_details": "kpi_details",
    "kpi metrics": "kpi_details",
    "kpi definition": "kpi_details",
    "kpi": "kpi_details",
    "kpis": "kpi_details",
    "metrics": "kpi_details",
    "measures": "kpi_details",
    "kpi conditions": "kpi_conditions",
    "kpi_conditions": "kpi_conditions",
    "conditions": "kpi_conditions",
    "kpi logic": "kpi_conditions",
    "filter conditions": "kpi_conditions",
    "filters": "kpi_conditions",
    "logic": "kpi_conditions",
    "dashboard count pages": "dashboard_count_pages",
    "dashboard count pges": "dashboard_count_pages",
    "dashboard_count_pages": "dashboard_count_pages",
    "dashboard pages": "dashboard_count_pages",
    "story pages": "dashboard_count_pages",
    "pages": "dashboard_count_pages",
    "dashboard count": "dashboard_count_pages",
    "sme": "sme",
    "subject matter expert": "sme",
    "owner": "sme",
    "lead": "sme",
    "contact": "sme",
}

CANONICAL_ROW_KEYS = frozenset(
    {
        "req_number",
        "req_details",
        "system_to_get",
        "kpi_details",
        "kpi_conditions",
        "dashboard_count_pages",
        "sme",
    }
)

# At least one of these canonical columns must be present for a valid requirements sheet.
REQUIRED_ANY_CONTENT_KEYS = frozenset({"req_details", "kpi_details"})


def validate_upload_extension(filename: str) -> str:
    """Validate that an uploaded filename uses a Phase 1 supported extension."""
    ext = Path(filename or "").suffix.lower()
    if ext not in ALLOWED_UPLOAD_EXTENSIONS:
        raise ValueError(
            f"Unsupported file extension '{ext or 'none'}'. "
            "Phase 1 supports only .xlsx and .csv uploads (PDF, DOCX, and legacy .xls are excluded)."
        )
    return ext


def validate_source_type_and_filename(source_type: str, filename: Optional[str]) -> Optional[str]:
    """Validate extension and ensure ``source_type`` matches ``source_filename`` when given."""
    if not filename:
        return None
    ext = validate_upload_extension(filename)
    expected_source = "CSV" if ext == ".csv" else "XLSX"
    actual_source = str(source_type or "").strip().upper()
    if actual_source and actual_source != expected_source:
        raise ValueError(
            f"source_type '{actual_source}' does not match file extension '{ext}' "
            f"(expected '{expected_source}')."
        )
    return ext


def normalize_header(raw_header: Any) -> str:
    """Normalize a spreadsheet header string into its canonical key."""
    cleaned = str(raw_header if raw_header is not None else "").strip().lower().replace("_", " ")
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return ""
    return HEADER_ALIASES.get(cleaned, cleaned.replace(" ", "_"))


def _cell_to_str(value: Any) -> str:
    """Safely convert a spreadsheet/JSON cell value to a clean string without losing meaning."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return str(value)
    if isinstance(value, datetime.datetime):
        if value.time() == datetime.time(0, 0):
            return value.date().isoformat()
        return value.isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    return str(value).strip()


def _build_parsed_row(
    headers: List[str],
    raw_values: Iterable[Any],
    *,
    source_row_number: int,
    source_sheet: Optional[str] = None,
) -> Optional[ExcelParsedRow]:
    """Convert one raw row into ``ExcelParsedRow`` or ``None`` if completely empty."""
    values = [_cell_to_str(v) for v in raw_values]
    if not any(values):
        return None

    canonical: Dict[str, str] = {}
    extra: Dict[str, str] = {}

    for idx, key in enumerate(headers):
        val = values[idx] if idx < len(values) else ""
        if not key:
            if val:
                extra[f"col_{idx + 1}"] = val
            continue
        if key in CANONICAL_ROW_KEYS:
            if key not in canonical:
                canonical[key] = val
            elif val:
                # Preserve duplicate-header values without overwriting existing data.
                extra[f"{key}_{idx + 1}"] = val
        else:
            extra_key = key if key not in extra else f"{key}_{idx + 1}"
            extra[extra_key] = val

    # Handle trailing values beyond header width so data is not silently dropped.
    if len(values) > len(headers):
        for idx in range(len(headers), len(values)):
            if values[idx]:
                extra[f"col_{idx + 1}"] = values[idx]

    if not any(canonical.values()) and not any(extra.values()):
        return None

    req_number = canonical.get("req_number", "")
    # Never fabricate requirement IDs when absent.
    source_req_id = req_number if req_number else None

    return ExcelParsedRow(
        req_number=req_number,
        req_details=canonical.get("req_details", ""),
        system_to_get=canonical.get("system_to_get", ""),
        kpi_details=canonical.get("kpi_details", ""),
        kpi_conditions=canonical.get("kpi_conditions", ""),
        dashboard_count_pages=canonical.get("dashboard_count_pages", ""),
        sme=canonical.get("sme", ""),
        source_requirement_id=source_req_id,
        source_sheet=source_sheet,
        source_row_number=source_row_number,
        extra_columns=extra,
    )


def _validate_headers(raw_headers: List[Any]) -> List[str]:
    """Normalize headers and enforce non-blank header + minimum required requirement column."""
    normalized = [normalize_header(h) for h in raw_headers]
    if not any(normalized):
        raise ValueError("Uploaded file has an empty or blank header row.")
    if not (set(normalized) & REQUIRED_ANY_CONTENT_KEYS):
        raise ValueError(
            "Missing required column header. Include at least one of "
            "'req_details' (e.g. Req Details / Requirement / Description) or "
            "'kpi_details' (e.g. KPI Details / KPIs / Metrics)."
        )
    return normalized


def _parse_csv_bytes(content: bytes, filename: str) -> ExcelParseResult:
    """Parse UTF-8 (or latin-1 fallback) CSV bytes using Python's standard ``csv`` module."""
    # Reject obvious binary payloads masquerading as CSV.
    if b"\x00" in content[:4096]:
        raise ValueError("File content appears to be binary rather than valid CSV text.")

    warnings: List[str] = []
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("latin-1")
        warnings.append("CSV was not valid UTF-8; decoded using latin-1 fallback.")

    try:
        reader = csv.reader(io.StringIO(text, newline=""))
        raw_rows = list(reader)
    except csv.Error as exc:
        raise ValueError(f"Malformed CSV content: {exc}") from exc

    if not raw_rows:
        raise ValueError("CSV file contains no rows.")

    header_idx: Optional[int] = None
    for idx, row in enumerate(raw_rows):
        if any(_cell_to_str(cell) for cell in row):
            header_idx = idx
            break
    if header_idx is None:
        raise ValueError("CSV file contains only empty rows.")

    headers = _validate_headers(raw_rows[header_idx])
    parsed_rows: List[ExcelParsedRow] = []
    for offset, raw_row in enumerate(raw_rows[header_idx + 1 :], start=header_idx + 2):
        record = _build_parsed_row(headers, raw_row, source_row_number=offset, source_sheet=None)
        if record is not None:
            parsed_rows.append(record)

    return ExcelParseResult(
        filename=filename,
        source_type="CSV",
        headers=[h for h in headers if h],
        sheet_names=[],
        selected_sheet=None,
        rows=parsed_rows,
        row_count=len(parsed_rows),
        warnings=warnings,
    )


def _parse_xlsx_bytes(
    content: bytes,
    filename: str,
    sheet_name: Optional[str] = None,
) -> ExcelParseResult:
    """Parse modern ``.xlsx`` workbook bytes using lazy ``openpyxl`` import."""
    if len(content) < 4 or content[:2] != b"PK":
        raise ValueError("Invalid .xlsx file content (expected OOXML zip container).")

    try:
        import openpyxl
        from openpyxl.utils.exceptions import InvalidFileException
    except ImportError as exc:
        raise RuntimeError(
            "openpyxl is required for .xlsx parsing. Install it with: pip install openpyxl"
        ) from exc

    import zipfile

    warnings: List[str] = []
    try:
        wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except (InvalidFileException, zipfile.BadZipFile, ValueError, KeyError, OSError) as exc:
        raise ValueError(f"Invalid or corrupted .xlsx workbook: {exc}") from exc

    try:
        sheet_names = list(wb.sheetnames)
        if not sheet_names:
            raise ValueError("Workbook contains no worksheets.")

        if sheet_name is not None and sheet_name.strip():
            requested = sheet_name.strip()
            if requested not in sheet_names:
                raise ValueError(
                    f"Worksheet '{requested}' not found. Available sheets: {', '.join(sheet_names)}."
                )
            ws = wb[requested]
            selected_sheet = requested
        else:
            ws = wb.active
            selected_sheet = ws.title
            if len(sheet_names) > 1:
                warnings.append(
                    f"Workbook contains {len(sheet_names)} sheets ({', '.join(sheet_names)}); "
                    f"parsed active sheet '{selected_sheet}'."
                )

        headers: Optional[List[str]] = None
        parsed_rows: List[ExcelParsedRow] = []

        for row_num, raw_row in enumerate(ws.iter_rows(values_only=True), start=1):
            row_vals = list(raw_row) if raw_row is not None else []
            if headers is None:
                if any(_cell_to_str(cell) for cell in row_vals):
                    headers = _validate_headers(row_vals)
                continue
            record = _build_parsed_row(
                headers,
                row_vals,
                source_row_number=row_num,
                source_sheet=selected_sheet,
            )
            if record is not None:
                parsed_rows.append(record)

        if headers is None:
            raise ValueError(f"Worksheet '{selected_sheet}' contains no header or data rows.")

        return ExcelParseResult(
            filename=filename,
            source_type="XLSX",
            headers=[h for h in headers if h],
            sheet_names=sheet_names,
            selected_sheet=selected_sheet,
            rows=parsed_rows,
            row_count=len(parsed_rows),
            warnings=warnings,
        )
    finally:
        wb.close()


def parse_tabular_bytes(
    filename: str,
    content: bytes,
    *,
    sheet_name: Optional[str] = None,
) -> ExcelParseResult:
    """Parse ``.xlsx`` or ``.csv`` requirement bytes into structured ``ExcelParseResult``."""
    ext = validate_upload_extension(filename)
    if not content:
        raise ValueError("Uploaded file is empty.")
    if len(content) > MAX_UPLOAD_BYTES:
        raise ValueError(
            f"Uploaded file exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB size limit."
        )

    source_type = "CSV" if ext == ".csv" else "XLSX"
    logger.info("Parsing uploaded requirements file '%s' (%s, %d bytes)", filename, source_type, len(content))

    if ext == ".csv":
        if sheet_name:
            logger.debug("Ignoring sheet_name='%s' for CSV input '%s'", sheet_name, filename)
        result = _parse_csv_bytes(content, filename)
    else:
        result = _parse_xlsx_bytes(content, filename, sheet_name=sheet_name)

    logger.info(
        "Parsed %d requirement row(s) from '%s' (sheet=%s)",
        result.row_count,
        filename,
        result.selected_sheet or "N/A",
    )
    return result


def rows_to_dicts(rows: List[ExcelParsedRow]) -> List[Dict[str, Any]]:
    """Serialize parsed rows into dictionaries preserving requirement provenance."""
    serialized: List[Dict[str, Any]] = []
    for row in rows:
        record: Dict[str, Any] = {
            "req_number": row.req_number,
            "req_details": row.req_details,
            "system_to_get": row.system_to_get,
            "kpi_details": row.kpi_details,
            "kpi_conditions": row.kpi_conditions,
            "dashboard_count_pages": row.dashboard_count_pages,
            "sme": row.sme,
            "source_requirement_id": row.source_requirement_id,
            "source_sheet": row.source_sheet,
            "source_row_number": row.source_row_number,
        }
        if row.extra_columns:
            record.update(row.extra_columns)
        serialized.append(record)
    return serialized


def format_row_as_paragraph(row: Dict[str, Any]) -> Dict[str, Any]:
    """Convert one spreadsheet row into ADLC-equivalent requirement paragraph structure.

    Mirrors ADLC ``NewProjectPage.jsx::confirmExcelRows()`` field labels:
      - ``Requirement:``
      - ``Source System:``
      - ``KPI Metrics:``
      - ``KPI Conditions:``
      - ``Dashboard Pages:``
      - ``SME / Owner:``

    Preserves ``req_number`` / ``source_requirement_id`` exactly when provided,
    omits empty cells without emitting blank labels, and NEVER fabricates a
    requirement ID when absent.
    """
    if not isinstance(row, dict):
        return {
            "name": "",
            "details": "",
            "text": "",
            "req_number": "",
            "source_requirement_id": None,
            "source_sheet": None,
            "source_row_number": None,
        }

    req_number = _cell_to_str(row.get("req_number"))
    source_req_id_raw = _cell_to_str(row.get("source_requirement_id"))
    effective_id = source_req_id_raw or req_number or None
    req_details = _cell_to_str(row.get("req_details"))
    source_sheet_val = _cell_to_str(row.get("source_sheet")) or None
    raw_row_num = row.get("source_row_number")
    source_row_number = raw_row_num if isinstance(raw_row_num, int) and not isinstance(raw_row_num, bool) else None

    detail_lines: List[str] = []
    for label, key in (
        ("Requirement", "req_details"),
        ("Source System", "system_to_get"),
        ("KPI Metrics", "kpi_details"),
        ("KPI Conditions", "kpi_conditions"),
        ("Dashboard Pages", "dashboard_count_pages"),
        ("SME / Owner", "sme"),
    ):
        val = _cell_to_str(row.get(key))
        if val:
            detail_lines.append(f"{label}: {val}")

    details = "\n".join(detail_lines)

    if effective_id and req_details:
        name = f"{effective_id}: {req_details}".strip()
    elif effective_id:
        name = effective_id
    else:
        name = req_details

    text_lines: List[str] = []
    if effective_id:
        text_lines.append(f"Requirement ID: {effective_id}")
    if details:
        text_lines.append(details)
    text = "\n".join(text_lines)

    return {
        "name": name,
        "details": details,
        "text": text,
        "req_number": req_number or (effective_id or ""),
        "source_requirement_id": effective_id,
        "source_sheet": source_sheet_val,
        "source_row_number": source_row_number,
    }


def format_rows_as_requirement_text(rows: List[Dict[str, Any]]) -> str:
    """Format canonicalized spreadsheet rows into ADLC-equivalent paragraph blocks."""
    blocks: List[str] = []
    for row in rows:
        para = format_row_as_paragraph(row)
        if para["text"]:
            blocks.append(para["text"])
    return "\n\n".join(blocks)
