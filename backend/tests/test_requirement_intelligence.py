"""Offline unit & API tests for Requirement Intelligence Slice 1 (Excel/CSV ingestion)."""

from __future__ import annotations

import datetime
import io
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient

from src.services.requirement_intelligence.excel_parser import (
    MAX_UPLOAD_BYTES,
    format_rows_as_requirement_text,
    normalize_header,
    parse_tabular_bytes,
    rows_to_dicts,
    validate_source_type_and_filename,
    validate_upload_extension,
)
from src.services.requirement_intelligence.models import (
    InputSourceType,
    MetadataVerificationStatus,
    RequirementInput,
    SAPMetadataCheckResult,
    SAPMetadataValidationSummary,
    SemanticFieldCandidate,
    SemanticValidationResult,
)
from src.services.requirement_intelligence.requirement_analyzer import RequirementAnalyzer


def _build_xlsx_bytes(sheets: dict[str, list[list[object]]]) -> bytes:
    """Create an in-memory .xlsx workbook with one or more sheets."""
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    first = True
    for title, rows in sheets.items():
        ws = wb.active if first else wb.create_sheet(title=title)
        ws.title = title
        first = False
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


# ==============================================================================
# A. CSV Parsing Tests
# ==============================================================================


class TestCSVParsing:
    def test_valid_csv_multiple_rows_and_header_normalization(self):
        csv_data = (
            "Req ID,Requirement Description,Source System,KPI Metrics,Filter Conditions,Dashboard Pages,Owner\n"
            "REQ-001,Analyze sales order intake,SAP S/4HANA (VBAK/VBAP),Net Amount,Active orders,3,Alice\n"
            "REQ-002,\"Track billing revenue\nby company code\",SAP S/4HANA (VBRP),Revenue,Posted only,2,Bob\n"
        ).encode("utf-8-sig")

        result = parse_tabular_bytes("requirements.csv", csv_data)

        assert result.source_type == "CSV"
        assert result.row_count == 2
        assert result.sheet_names == []
        assert result.selected_sheet is None
        assert "req_number" in result.headers
        assert "req_details" in result.headers
        assert "system_to_get" in result.headers
        assert "kpi_details" in result.headers
        assert "kpi_conditions" in result.headers
        assert "dashboard_count_pages" in result.headers
        assert "sme" in result.headers

        r1, r2 = result.rows
        assert r1.req_number == "REQ-001"
        assert r1.source_requirement_id == "REQ-001"
        assert r1.source_row_number == 2
        assert r1.source_sheet is None
        assert r1.system_to_get == "SAP S/4HANA (VBAK/VBAP)"
        assert r1.dashboard_count_pages == "3"
        assert r1.sme == "Alice"

        assert r2.req_number == "REQ-002"
        assert r2.source_requirement_id == "REQ-002"
        assert r2.source_row_number == 3
        assert "by company code" in r2.req_details

    def test_csv_skips_empty_rows_and_preserves_missing_req_id_as_none(self):
        csv_data = (
            "Req Details,KPI Details,Priority\n"
            ",,,\n"
            "Purchase order spend analysis,Net Order Value,1\n"
            "   ,   ,   \n"
            "Open PO tracking,Open Quantity,true\n"
        ).encode("utf-8")

        result = parse_tabular_bytes("no_ids.csv", csv_data)

        assert result.row_count == 2
        assert result.rows[0].req_number == ""
        assert result.rows[0].source_requirement_id is None
        assert result.rows[0].source_row_number == 3
        assert result.rows[0].extra_columns["priority"] == "1"
        assert result.rows[1].source_row_number == 5
        assert result.rows[1].extra_columns["priority"] == "true"

    def test_format_rows_preserves_numeric_boolean_and_null_values(self):
        text = format_rows_as_requirement_text(
            [
                {
                    "req_number": 101,
                    "req_details": "Revenue reporting",
                    "dashboard_count_pages": 4.0,
                    "kpi_details": None,
                    "kpi_conditions": True,
                }
            ]
        )
        assert "Requirement ID: 101" in text
        assert "Requirement: Revenue reporting" in text
        assert "Dashboard Pages: 4" in text
        assert "KPI Conditions: true" in text
        assert "KPI Details:" not in text

    def test_normalize_header_aliases(self):
        assert normalize_header("Requirement ID") == "req_number"
        assert normalize_header("  Source_System ") == "system_to_get"
        assert normalize_header("Dashboard Count Pages") == "dashboard_count_pages"
        assert normalize_header("Custom Region") == "custom_region"


# ==============================================================================
# B. XLSX Parsing Tests
# ==============================================================================


class TestXLSXParsing:
    def test_valid_xlsx_preserves_types_empty_cells_and_provenance(self):
        content = _build_xlsx_bytes(
            {
                "Requirements": [
                    ["Req #", "Req Details", "System to get", "KPI Details", "Dashboard Pages", "Active Flag", "Effective Date"],
                    [None, None, None, None, None, None, None],
                    [1001, "Sales revenue by plant", "SAP S/4HANA", "Net Revenue", 3.0, True, datetime.date(2026, 1, 15)],
                    ["REQ-1002", "PO price variance", "SAP S/4HANA (EKKO/EKPO)", None, 2, False, None],
                ]
            }
        )

        result = parse_tabular_bytes("sales_reqs.xlsx", content)

        assert result.source_type == "XLSX"
        assert result.sheet_names == ["Requirements"]
        assert result.selected_sheet == "Requirements"
        assert result.row_count == 2
        assert result.warnings == []

        first, second = result.rows
        assert first.req_number == "1001"
        assert first.source_requirement_id == "1001"
        assert first.source_sheet == "Requirements"
        assert first.source_row_number == 3
        assert first.dashboard_count_pages == "3"
        assert first.extra_columns["active_flag"] == "true"
        assert first.extra_columns["effective_date"] == "2026-01-15"

        assert second.req_number == "REQ-1002"
        assert second.source_requirement_id == "REQ-1002"
        assert second.source_row_number == 4
        assert second.kpi_details == ""
        assert second.extra_columns["active_flag"] == "false"

    def test_xlsx_multi_sheet_uses_active_sheet_with_warning_and_supports_explicit_sheet(self):
        content = _build_xlsx_bytes(
            {
                "Summary": [
                    ["Req ID", "Req Details"],
                    ["S-1", "Summary requirement"],
                ],
                "Details": [
                    ["Req ID", "Req Details", "KPIs"],
                    ["D-1", "Detailed requirement", "Gross Margin"],
                ],
            }
        )

        default_res = parse_tabular_bytes("multi.xlsx", content)
        assert default_res.sheet_names == ["Summary", "Details"]
        assert default_res.selected_sheet == "Summary"
        assert default_res.row_count == 1
        assert default_res.rows[0].req_number == "S-1"
        assert any("active sheet 'Summary'" in w for w in default_res.warnings)

        explicit_res = parse_tabular_bytes("multi.xlsx", content, sheet_name="Details")
        assert explicit_res.selected_sheet == "Details"
        assert explicit_res.row_count == 1
        assert explicit_res.rows[0].req_number == "D-1"
        assert explicit_res.rows[0].kpi_details == "Gross Margin"

        with pytest.raises(ValueError, match="not found"):
            parse_tabular_bytes("multi.xlsx", content, sheet_name="MissingSheet")

    def test_xlsx_distinguishes_date_only_from_datetime_cells(self):
        content = _build_xlsx_bytes(
            {
                "Dates": [
                    ["Req ID", "Req Details", "Date Only", "Event Timestamp"],
                    [
                        "D-10",
                        "Date handling check",
                        datetime.date(2026, 1, 15),
                        datetime.datetime(2026, 1, 15, 14, 30, 45),
                    ],
                ]
            }
        )
        result = parse_tabular_bytes("dates.xlsx", content)
        assert result.row_count == 1
        row = result.rows[0]
        assert row.extra_columns["date_only"] == "2026-01-15"
        assert row.extra_columns["event_timestamp"] == "2026-01-15T14:30:45"

    def test_provenance_preserved_into_required_field_payload(self):
        cand = SemanticFieldCandidate(
            name="NetAmount",
            concept="Net Amount",
            semantic_type="MEASURE",
            source_requirement_id="REQ-77",
            req_number="REQ-77",
            source_row_number=4,
        )
        analyzer = RequirementAnalyzer()
        sem_res = SemanticValidationResult(validated_measures=[cand])
        meta_res = SAPMetadataValidationSummary(
            catalog_available=False,
            results=[
                SAPMetadataCheckResult(
                    field_name="NetAmount",
                    status=MetadataVerificationStatus.REQUIRES_VALIDATION,
                )
            ],
        )
        with patch(
            "src.services.requirement_intelligence.requirement_analyzer.validate_and_clean_semantics",
            return_value=sem_res,
        ), patch(
            "src.services.requirement_intelligence.requirement_analyzer.validate_candidates_against_metadata",
            return_value=meta_res,
        ):
            res = analyzer.analyze(RequirementInput(requirement="Analyze Net Amount"))

        assert len(res.required_fields) == 1
        rf = res.required_fields[0]
        assert rf.source_requirement_id == "REQ-77"
        assert rf.req_number == "REQ-77"
        assert rf.source_row_number == 4


# ==============================================================================
# C. Validation Tests
# ==============================================================================


class TestTabularValidation:
    @pytest.mark.parametrize("bad_name", ["spec.pdf", "spec.docx", "legacy.xls", "notes.txt", "noext"])
    def test_unsupported_extensions_rejected(self, bad_name):
        with pytest.raises(ValueError, match="Unsupported file extension"):
            validate_upload_extension(bad_name)
        with pytest.raises(ValueError, match="Unsupported file extension"):
            parse_tabular_bytes(bad_name, b"data")

    def test_empty_file_rejected(self):
        with pytest.raises(ValueError, match="empty"):
            parse_tabular_bytes("empty.csv", b"")

    def test_oversized_file_rejected(self):
        with pytest.raises(ValueError, match="size limit"):
            parse_tabular_bytes("huge.csv", b"a" * (MAX_UPLOAD_BYTES + 1))

    def test_invalid_xlsx_content_rejected(self):
        with pytest.raises(ValueError, match="Invalid .xlsx"):
            parse_tabular_bytes("corrupt.xlsx", b"not a zip file")

    def test_binary_csv_content_rejected(self):
        with pytest.raises(ValueError, match="binary"):
            parse_tabular_bytes("binary.csv", b"PK\x03\x04\x00\x00binary")

    def test_missing_required_headers_rejected(self):
        csv_data = b"Foo,Bar,Owner\n1,2,Alice\n"
        with pytest.raises(ValueError, match="Missing required column header"):
            parse_tabular_bytes("missing_headers.csv", csv_data)

    def test_blank_header_row_rejected(self):
        csv_data = b",,\n,,\n"
        with pytest.raises(ValueError, match="empty rows|blank header"):
            parse_tabular_bytes("blank.csv", csv_data)

    def test_source_type_filename_mismatch_rejected(self):
        with pytest.raises(ValueError, match="does not match"):
            validate_source_type_and_filename("XLSX", "reqs.csv")
        with pytest.raises(ValueError, match="does not match"):
            validate_source_type_and_filename("CSV", "reqs.xlsx")
        assert validate_source_type_and_filename("CSV", "reqs.csv") == ".csv"
        assert validate_source_type_and_filename("XLSX", "reqs.xlsx") == ".xlsx"


# ==============================================================================
# D. API Tests
# ==============================================================================


class TestImportExcelAPI:
    @pytest.mark.asyncio
    async def test_import_csv_upload_success(self, async_client: AsyncClient):
        csv_bytes = (
            "Req Number,Req Details,System To Get,KPI Details,Dashboard Pages\n"
            "REQ-10,Sales orders by region,SAP S/4HANA,Net Amount,2\n"
        ).encode("utf-8")

        resp = await async_client.post(
            "/api/v1/requirements/import-excel",
            files={"file": ("reqs.csv", csv_bytes, "text/csv")},
            data={"business_domains": "Sales,Finance"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["filename"] == "reqs.csv"
        assert body["source_type"] == "CSV"
        assert body["row_count"] == 1
        assert body["rows"][0]["source_requirement_id"] == "REQ-10"
        assert body["analysis"]["source_type"] == "CSV"
        assert body["analysis"]["domains"] == ["Sales", "Finance"]
        assert "stages" in body["analysis"]

    @pytest.mark.asyncio
    async def test_import_xlsx_upload_success_and_legacy_prefix(self, async_client: AsyncClient):
        xlsx_bytes = _build_xlsx_bytes(
            {
                "ReqSheet": [
                    ["Req ID", "Requirement Details", "KPI Details"],
                    ["REQ-20", "Inventory turnover by plant", "Stock Value"],
                ]
            }
        )

        resp = await async_client.post(
            "/api/requirements/import-excel",
            files={
                "file": (
                    "reqs.xlsx",
                    xlsx_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["source_type"] == "XLSX"
        assert body["selected_sheet"] == "ReqSheet"
        assert body["row_count"] == 1
        assert body["rows"][0]["req_number"] == "REQ-20"

    @pytest.mark.asyncio
    async def test_import_excel_rejects_unsupported_extension(self, async_client: AsyncClient):
        resp = await async_client.post(
            "/api/v1/requirements/import-excel",
            files={"file": ("reqs.pdf", b"%PDF-1.4", "application/pdf")},
        )
        assert resp.status_code == 415

    @pytest.mark.asyncio
    async def test_import_excel_rejects_empty_file(self, async_client: AsyncClient):
        resp = await async_client.post(
            "/api/v1/requirements/import-excel",
            files={"file": ("empty.csv", b"", "text/csv")},
        )
        assert resp.status_code == 400

    @pytest.mark.asyncio
    async def test_import_excel_rejects_corrupt_xlsx(self, async_client: AsyncClient):
        resp = await async_client.post(
            "/api/v1/requirements/import-excel",
            files={
                "file": (
                    "broken.xlsx",
                    b"not-a-zip",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert resp.status_code == 422

    @pytest.mark.asyncio
    async def test_import_excel_rejects_missing_required_headers(self, async_client: AsyncClient):
        resp = await async_client.post(
            "/api/v1/requirements/import-excel",
            files={"file": ("bad_headers.csv", b"Alpha,Beta\n1,2\n", "text/csv")},
        )
        assert resp.status_code == 422


# ==============================================================================
# E. Regression Tests
# ==============================================================================


class TestRequirementEndpointsRegression:
    @pytest.mark.asyncio
    async def test_analyze_accepts_plain_text_and_typed_json_rows(self, async_client: AsyncClient):
        resp_text = await async_client.post(
            "/api/v1/requirements/analyze",
            json={
                "requirement": "Track sales order value by company code",
                "business_domains": ["Sales"],
                "source_type": "PLAIN_TEXT",
            },
        )
        assert resp_text.status_code == 200
        text_body = resp_text.json()
        assert text_body["status"] in {"completed", "partial"}
        assert any(s["stage"] == "document_analysis" and s["status"] == "completed" for s in text_body["stages"])
        assert any(s["stage"] == "sap_semantic_mapping" and s["status"] == "completed" for s in text_body["stages"])

        resp_rows = await async_client.post(
            "/api/v1/requirements/analyze",
            json={
                "source_type": "XLSX",
                "source_filename": "batch.xlsx",
                "tabular_rows": [
                    {
                        "req_number": 500,
                        "req_details": "Monitor invoice revenue",
                        "dashboard_count_pages": 2,
                        "active": True,
                        "notes": None,
                    }
                ],
            },
        )
        assert resp_rows.status_code == 200
        assert resp_rows.json()["source_type"] == "XLSX"

    @pytest.mark.asyncio
    async def test_analyze_rejects_source_type_filename_mismatch(self, async_client: AsyncClient):
        resp = await async_client.post(
            "/api/v1/requirements/analyze",
            json={
                "requirement": "Analyze purchase orders",
                "source_type": "XLSX",
                "source_filename": "po.csv",
            },
        )
        assert resp.status_code == 400
        assert "does not match" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_extract_fields_endpoint_remains_backward_compatible(self, async_client: AsyncClient):
        mock_result = {
            "enabled": True,
            "result": {
                "domain": "Sales",
                "fields": [{"name": "SalesOrder", "field_type": "DIRECT", "variants": ["SalesOrder", "VBELN"]}],
            },
        }
        with patch(
            "src.api.routes.requirements.gemini_svc.extract_fields_and_variants",
            new=AsyncMock(return_value=mock_result),
        ):
            resp = await async_client.post(
                "/api/v1/requirements/extract-fields",
                json={"requirement": "Show sales orders", "business_domains": ["Sales"]},
            )
        assert resp.status_code == 200
        assert resp.json() == mock_result

    def test_rows_to_dicts_keeps_provenance_keys(self):
        parsed = parse_tabular_bytes(
            "prov.csv",
            b"Req Number,Req Details\nREQ-9,Check billing\n",
        )
        dicts = rows_to_dicts(parsed.rows)
        assert dicts[0]["req_number"] == "REQ-9"
        assert dicts[0]["source_requirement_id"] == "REQ-9"
        assert dicts[0]["source_row_number"] == 2
        assert dicts[0]["source_sheet"] is None


# ==============================================================================
# F. Slice 2 Offline Tests (Excel-to-Paragraph, Understanding, Mapping, Gate)
# ==============================================================================


class TestSlice2ExcelToParagraphParity:
    def test_format_row_as_paragraph_matches_adlc_labels(self):
        from src.services.requirement_intelligence.excel_parser import format_row_as_paragraph

        para = format_row_as_paragraph(
            {
                "req_number": "REQ-01",
                "req_details": "Sales order and billing overview",
                "system_to_get": "SAP S/4HANA (VBAK/VBAP, VBRP)",
                "kpi_details": "Revenue, Order Intake",
                "kpi_conditions": "Exclude cancelled billing",
                "dashboard_count_pages": 3,
                "sme": "Jane Doe",
                "source_sheet": "Sheet1",
                "source_row_number": 2,
            }
        )
        assert para["name"] == "REQ-01: Sales order and billing overview"
        assert para["details"] == (
            "Requirement: Sales order and billing overview\n"
            "Source System: SAP S/4HANA (VBAK/VBAP, VBRP)\n"
            "KPI Metrics: Revenue, Order Intake\n"
            "KPI Conditions: Exclude cancelled billing\n"
            "Dashboard Pages: 3\n"
            "SME / Owner: Jane Doe"
        )
        assert "Requirement ID: REQ-01" in para["text"]
        assert "KPI Metrics: Revenue, Order Intake" in para["text"]
        assert "SME / Owner: Jane Doe" in para["text"]

    def test_missing_excel_values_omit_blank_labels_and_never_fabricate_id(self):
        from src.services.requirement_intelligence.excel_parser import format_row_as_paragraph

        para = format_row_as_paragraph(
            {
                "req_number": "",
                "req_details": "PO spend tracking",
                "system_to_get": "",
                "kpi_details": None,
                "kpi_conditions": "   ",
                "dashboard_count_pages": "",
                "sme": None,
            }
        )
        assert para["source_requirement_id"] is None
        assert para["req_number"] == ""
        assert para["name"] == "PO spend tracking"
        assert "Requirement ID:" not in para["text"]
        assert "Source System:" not in para["text"]
        assert "KPI Metrics:" not in para["text"]
        assert "SME / Owner:" not in para["text"]

    def test_multiple_excel_rows_analyzed_independently_with_provenance(self):
        from src.services.requirement_intelligence.config import RequirementIntelligenceConfig
        from pathlib import Path

        cfg = RequirementIntelligenceConfig(
            cds_db_path=Path("nonexistent_test_catalog.db"),
            s4hana_release="2023",
            s4core_release="108",
            sap_connector_enabled=False,
            sap_connector_type="stub",
            sap_live_read_only=True,
            llm_configured=False,
        )
        analyzer = RequirementAnalyzer(config=cfg)
        res = analyzer.analyze(
            RequirementInput(
                source_type=InputSourceType.XLSX,
                tabular_rows=[
                    {
                        "req_number": "REQ-S1",
                        "req_details": "Analyze Sales Orders by Company Code",
                        "system_to_get": "SAP S/4HANA (VBAK/VBAP)",
                        "kpi_details": "Order Intake",
                        "dashboard_count_pages": 2,
                        "source_sheet": "Reqs",
                        "source_row_number": 2,
                    },
                    {
                        "req_number": "REQ-P1",
                        "req_details": "Analyze Purchase Orders by Supplier",
                        "system_to_get": "SAP S/4HANA (EKKO/EKPO)",
                        "kpi_details": "Net Price, Order Quantity",
                        "dashboard_count_pages": 4,
                        "source_sheet": "Reqs",
                        "source_row_number": 3,
                    },
                ],
            )
        )
        assert len(res.requirement_results) == 2
        r_sales, r_proc = res.requirement_results
        assert r_sales["source_requirement_id"] == "REQ-S1"
        assert r_sales["source_sheet"] == "Reqs"
        assert r_sales["source_row_number"] == 2
        assert "VBAK" in r_sales["detected_tables"]
        assert "EKKO" not in r_sales["detected_tables"]

        assert r_proc["source_requirement_id"] == "REQ-P1"
        assert r_proc["source_row_number"] == 3
        assert "EKKO" in r_proc["detected_tables"]
        assert "VBAK" not in r_proc["detected_tables"]
        assert "2; 4" == res.dashboard_pages

        # Provenance preserved on required_fields
        by_name = {rf.name: rf for rf in res.required_fields}
        assert by_name["OrderIntake"].source_requirement_id == "REQ-S1"
        assert by_name["OrderIntake"].source_sheet == "Reqs"
        assert by_name["OrderIntake"].source_row_number == 2


class TestSlice2UnderstandingAndMapping:
    def _offline_analyzer(self, db_path=None) -> RequirementAnalyzer:
        from pathlib import Path
        from src.services.requirement_intelligence.config import RequirementIntelligenceConfig

        cfg = RequirementIntelligenceConfig(
            cds_db_path=Path(db_path) if db_path else Path("nonexistent_test_catalog.db"),
            s4hana_release="2025",
            s4core_release="109",
            sap_connector_enabled=False,
            sap_connector_type="stub",
            sap_live_read_only=True,
            llm_configured=False,
        )
        return RequirementAnalyzer(config=cfg)

    def test_plain_english_and_out_of_scope_exclusion(self):
        prompt = (
            "1. Functional Scope:\n"
            "Analyze Sales Orders using the KPIs Order Intake and Revenue by Company Code and Sales Organization.\n"
            "Avg Invoice Value\n"
            "Gross sales / number of invoices, with the % change vs the previous year.\n"
            "2. Out of Scope:\n"
            "Legacy ECC payroll extraction and third-party CRM forecasting.\n"
        )
        res = self._offline_analyzer().analyze(RequirementInput(requirement=prompt))
        names = {rf.name for rf in res.required_fields}
        assert "Sales" in res.domain
        assert "Sales Orders" in res.entities
        assert "OrderIntake" in names
        assert "Revenue" in names
        assert "CompanyCode" in names
        assert any("payroll" in o.lower() for o in res.out_of_scope)
        assert not any("payroll" in n.lower() for n in names)

    def test_kpi_catalog_and_measure_dimension_classification(self):
        prompt = (
            "## KPI Catalog\n"
            "| KPI ID | KPI Name | Formula | SAP Field | Grain |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| KPI-01 | Gross Margin | (Revenue - COGS) / Revenue * 100 | VBRP.NETWR, VBRP.WAVWR | Billing Item |\n"
            "| KPI-02 | Net Amount | SUM(NETWR) | VBRP.NETWR | Billing Item |\n"
            "Required fields: Company Code, Billing Date, Product.\n"
        )
        res = self._offline_analyzer().analyze(RequirementInput(requirement=prompt))
        by_name = {rf.name: rf for rf in res.required_fields}
        assert by_name["GrossMargin"].semantic_type == "MEASURE"
        assert by_name["GrossMargin"].field_type.value == "CALCULATED"
        assert by_name["NetAmount"].semantic_type == "MEASURE"
        assert by_name["CompanyCode"].semantic_type == "DIMENSION"
        assert by_name["BillingDate"].classification == "Time Dimension"
        assert len(res.kpi_catalog_details) == 2

        # DiscoveryFieldType contract keys preserved
        rf_dump = by_name["GrossMargin"].model_dump()
        for key in ("name", "variants", "field_type", "underlying_concepts", "calculation_approach"):
            assert key in rf_dump

    def test_ambiguous_mappings_remain_requires_validation(self):
        prompt = "Track Revenue, Gross Margin, and Period for Sales Orders and Billing Documents (VBRP, ACDOCA)."
        res = self._offline_analyzer().analyze(RequirementInput(requirement=prompt))
        by_name = {rf.name: rf for rf in res.required_fields}
        for amb in ("Revenue", "GrossMargin", "Period"):
            assert amb in by_name
            assert by_name[amb].verification_status == MetadataVerificationStatus.REQUIRES_VALIDATION
            assert by_name[amb].validation_note

    def test_duplicate_consolidation_preserves_distinct_partner_roles(self):
        prompt = (
            "Required fields: Supplier, Vendor, LIFNR, Purchasing Org, Purchasing Organization, "
            "Sold-to Party, Ship-to Party, Payer.\n"
            "Source System: SAP S/4HANA (EKKO, EKPO, VBAK)\n"
        )
        res = self._offline_analyzer().analyze(RequirementInput(requirement=prompt))
        dim_names = {rf.name for rf in res.required_fields if rf.semantic_type == "DIMENSION"}
        assert "Supplier" in dim_names
        assert "Vendor" not in dim_names
        assert "PurchasingOrganization" in dim_names
        assert "SoldToParty" in dim_names or "Customer" in dim_names
        assert "ShipToParty" in dim_names
        assert "Payer" in dim_names
        assert len(res.semantic_validation.merged_duplicates) >= 1

    def test_procurement_domain_excludes_sales_only_defaults_and_unknown_domain_warns(self):
        from src.services.requirement_intelligence.models import SemanticFieldCandidate
        from src.services.requirement_intelligence.sap_semantic_mapper import build_sap_technical_blueprint
        from src.services.requirement_intelligence.semantic_validator import validate_and_clean_semantics
        from src.services.requirement_intelligence.models import DocumentStructure

        bp = build_sap_technical_blueprint(
            entities=["Purchase Orders"],
            detected_tables=["EKKO", "EKPO"],
            extracted_fields=[
                SemanticFieldCandidate(name="OrderIntake", concept="Order Intake", semantic_type="MEASURE"),
                SemanticFieldCandidate(name="NetAmount", concept="Net Amount", semantic_type="MEASURE"),
            ],
            domain="Sourcing & Procurement (MM-PUR)",
        )
        oi = next(m for m in bp.measures if m.name == "OrderIntake")
        assert oi.suggested_sap_table is None  # Sales-only mapping blocked in Procurement!

        sem = validate_and_clean_semantics(
            domain="Sourcing & Procurement (MM-PUR)",
            entities=["Purchase Orders"],
            detected_tables=["EKKO", "EKPO"],
            measure_candidates=bp.measures + bp.calculated_measures,
            dimension_candidates=bp.dimensions + bp.time_dimensions,
            document_structure=DocumentStructure(in_scope_text="Purchase orders EKKO EKPO"),
        )
        assert not any(m.name == "OrderIntake" for m in sem.validated_measures)
        assert any(r["name"] == "OrderIntake" for r in sem.removed_invalid_items)

        unknown = self._offline_analyzer().analyze(
            RequirementInput(
                requirement="Track Custom Metric Alpha",
                business_domains=["Quantum Widgets"],
            )
        )
        assert any("not a standard SAP module" in w for w in unknown.warnings)

    def test_readonly_metadata_validator_verifies_temp_sqlite_catalog(self, tmp_path):
        import sqlite3
        from src.services.requirement_intelligence.sap_metadata_validator import (
            validate_candidates_against_metadata,
        )
        from src.services.requirement_intelligence.config import RequirementIntelligenceConfig

        db_file = tmp_path / "mini_sap_cds.db"
        conn = sqlite3.connect(str(db_file))
        conn.execute("CREATE TABLE cds_views (cds_name TEXT PRIMARY KEY, vdm_view_type TEXT)")
        conn.execute("CREATE TABLE cds_fields (cds_name TEXT, fieldname TEXT)")
        conn.execute("INSERT INTO cds_views VALUES ('I_SalesOrder', NULL)")
        conn.execute("INSERT INTO cds_fields VALUES ('I_SalesOrder', 'SalesOrder')")
        conn.commit()
        conn.close()

        cfg = RequirementIntelligenceConfig(
            cds_db_path=db_file,
            s4hana_release="2023",
            s4core_release="108",
            sap_connector_enabled=False,
            sap_connector_type="stub",
            sap_live_read_only=True,
            llm_configured=False,
        )
        summary = validate_candidates_against_metadata(
            [
                SemanticFieldCandidate(
                    name="SalesOrder",
                    suggested_cds_view="I_SalesOrder",
                    suggested_cds_field="SalesOrder",
                ),
                SemanticFieldCandidate(
                    name="MissingField",
                    suggested_cds_view="I_SalesOrder",
                    suggested_cds_field="NoSuchField",
                ),
                SemanticFieldCandidate(
                    name="GuessedField",
                    suggested_cds_view=None,
                    suggested_cds_field=None,
                    origin="llm_proposed",
                ),
            ],
            config=cfg,
        )
        assert summary.catalog_available is True
        assert summary.verified_count == 1
        assert summary.partial_count == 1
        assert summary.requires_validation_count == 1
        assert summary.results[0].status == MetadataVerificationStatus.VERIFIED_IN_CATALOG
        assert "vdm_view_type=NULL" in summary.results[0].note
        assert summary.results[1].status == MetadataVerificationStatus.PARTIAL
        assert summary.results[2].status == MetadataVerificationStatus.REQUIRES_VALIDATION

    @pytest.mark.asyncio
    async def test_optional_gemini_enrichment_mocked_and_never_auto_verified(self):
        mock_gemini = AsyncMock()
        mock_gemini.extract_fields_and_variants.return_value = {
            "enabled": True,
            "result": {
                "domain": "Finance",
                "fields": [
                    {
                        "name": "WorkingCapitalRatio",
                        "field_type": "CALCULATED",
                        "variants": ["WorkingCapitalRatio", "WCRatio"],
                        "underlying_concepts": ["CurrentAssets", "CurrentLiabilities"],
                        "calculation_approach": "CurrentAssets / CurrentLiabilities",
                    }
                ],
            },
        }
        analyzer = self._offline_analyzer()
        res = await analyzer.analyze_async(
            RequirementInput(requirement="Show executive health overview.", use_llm_enrichment=True),
            gemini_service=mock_gemini,
        )
        assert res.llm_enrichment_used is True
        mock_gemini.extract_fields_and_variants.assert_awaited_once()
        by_name = {rf.name: rf for rf in res.required_fields}
        assert "WorkingCapitalRatio" in by_name
        assert by_name["WorkingCapitalRatio"].origin == "llm_proposed"
        assert by_name["WorkingCapitalRatio"].verification_status == MetadataVerificationStatus.REQUIRES_VALIDATION


class TestSlice2RevenueExtractionRegressions:
    def _offline_analyzer(self, db_path=None) -> RequirementAnalyzer:
        from pathlib import Path
        from src.services.requirement_intelligence.config import RequirementIntelligenceConfig

        cfg = RequirementIntelligenceConfig(
            cds_db_path=Path(db_path) if db_path else Path("nonexistent_test_catalog.db"),
            s4hana_release="2023",
            s4core_release="108",
            sap_connector_enabled=False,
            sap_connector_type="stub",
            sap_live_read_only=True,
            llm_configured=False,
        )
        return RequirementAnalyzer(config=cfg)

    def test_revenue_alone_recognized_as_business_measure(self):
        res = self._offline_analyzer().analyze(
            RequirementInput(requirement="Revenue", business_domains=["Sales & Distribution (SD)"])
        )
        by_name = {rf.name: rf for rf in res.required_fields}
        assert "Revenue" in by_name
        rev = by_name["Revenue"]
        assert rev.semantic_type == "MEASURE"
        assert rev.classification == "Measure"
        assert rev.verification_status == MetadataVerificationStatus.REQUIRES_VALIDATION
        assert "VBRP.NETWR" in (rev.suggested_sap_field or "")
        assert "ACDOCA.HSL" in (rev.suggested_sap_field or "")

    def test_revenue_preserved_alongside_gross_margin_formula_reference(self):
        prompt = (
            "## KPI Catalog\n"
            "| KPI ID | KPI Name | Formula | Grain |\n"
            "| --- | --- | --- | --- |\n"
            "| KPI-01 | Gross Margin | (Revenue - COGS) / Revenue * 100 | Billing Item |\n"
            "Track Revenue and Gross Margin for Billing Documents (VBRP, ACDOCA).\n"
        )
        res = self._offline_analyzer().analyze(RequirementInput(requirement=prompt))
        by_name = {rf.name: rf for rf in res.required_fields}
        assert "Revenue" in by_name
        assert "GrossMargin" in by_name
        assert by_name["Revenue"].semantic_type == "MEASURE"
        assert by_name["Revenue"].classification == "Measure"
        assert by_name["GrossMargin"].semantic_type == "MEASURE"
        assert by_name["GrossMargin"].classification == "Calculated Measure"
        assert by_name["GrossMargin"].field_type.value == "CALCULATED"

    def test_revenue_with_sales_orders_and_billing_documents_preserves_sales_context(self):
        prompt = "Track Revenue, Gross Margin, and Period for Sales Orders and Billing Documents (VBRP, ACDOCA)."
        res = self._offline_analyzer().analyze(RequirementInput(requirement=prompt))
        by_name = {rf.name: rf for rf in res.required_fields}
        assert "Sales" in res.domain
        assert "Sales Orders" in res.entities
        assert "Billing Documents" in res.entities
        assert "VBRP" in res.detected_tables
        assert "ACDOCA" in res.detected_tables
        # Source tables remain table context, never replacement required fields
        assert "VBRP" not in by_name
        assert "ACDOCA" not in by_name
        assert "Revenue" in by_name
        assert "GrossMargin" in by_name
        assert "Period" in by_name

    def test_revenue_alternative_sources_stay_requires_validation_even_with_catalog(self, tmp_path):
        import sqlite3

        db_file = tmp_path / "mini_revenue_catalog.db"
        conn = sqlite3.connect(str(db_file))
        conn.execute("CREATE TABLE cds_views (cds_name TEXT PRIMARY KEY, vdm_view_type TEXT)")
        conn.execute("CREATE TABLE cds_fields (cds_name TEXT, fieldname TEXT)")
        conn.execute("INSERT INTO cds_views VALUES ('I_BillingDocumentItem', 'BASIC')")
        conn.execute("INSERT INTO cds_fields VALUES ('I_BillingDocumentItem', 'NetAmount')")
        conn.commit()
        conn.close()

        prompt = "Track Revenue, Gross Margin, and Period for Sales Orders and Billing Documents (VBRP, ACDOCA)."
        res = self._offline_analyzer(db_path=db_file).analyze(RequirementInput(requirement=prompt))
        by_name = {rf.name: rf for rf in res.required_fields}
        rev = by_name["Revenue"]
        assert rev.suggested_sap_table == "VBRP / ACDOCA"
        assert rev.suggested_sap_field == "VBRP.NETWR / ACDOCA.HSL"
        assert rev.verification_status == MetadataVerificationStatus.REQUIRES_VALIDATION
        assert rev.verified_cds_view is None
        assert rev.verified_cds_field is None
        assert "ambiguous" in rev.validation_note.lower()

    def test_revenue_gross_margin_and_period_classifications(self):
        prompt = "Track Revenue, Gross Margin, and Period for Sales Orders and Billing Documents (VBRP, ACDOCA)."
        res = self._offline_analyzer().analyze(RequirementInput(requirement=prompt))
        by_name = {rf.name: rf for rf in res.required_fields}
        assert by_name["Revenue"].semantic_type == "MEASURE"
        assert by_name["Revenue"].classification == "Measure"
        assert by_name["GrossMargin"].semantic_type == "MEASURE"
        assert by_name["GrossMargin"].classification == "Calculated Measure"
        assert by_name["GrossMargin"].field_type.value == "CALCULATED"
        assert by_name["Period"].semantic_type == "DIMENSION"
        assert by_name["Period"].classification == "Time Dimension"
        assert by_name["Period"].verification_status == MetadataVerificationStatus.REQUIRES_VALIDATION


