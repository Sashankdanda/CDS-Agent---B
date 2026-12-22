"""Offline regression tests for S4HANA_Dashboard_Requirements.xlsx semantic classification fixes.

Uses the EXACT cell values from ``S4HANA_Dashboard_Requirements.xlsx`` (strictly offline;
zero touches to ``backend/data/sap_cds.db``, ``.env``, SAP credentials, or ADLC) to verify
all 8 audit defects (D1-D8):
- D1: AnalyzeActiveCustomersOnly is a Filter/AnalyticalRequirement (not Measure/Dimension),
      and generic "Structured KPI condition" evidence never promotes conditions to measures.
- D2: "segment by region/channel/customer group" yields Region, Channel, and CustomerGroup
      independently (not via formula-division parsing).
- D3: "Filter by company code, plant, vendor, category and period" yields Category and Period
      separately (never CategoryAndPeriod).
- D4: "Aging buckets 0-30,31-60,61-90,90+ days; monitor open/cleared items; filter by customer
      and company code" preserves AgingBuckets, intervals, Days, OpenClearedStatus,
      MonitorOpenClearedItems, Customer, and CompanyCode with no invented physical SAP fields.
- D5: Analytical requirements reach MultiCDSAdapter and AnalyticalModelPlanner distinctly from
      physical CDS fields with explicit REQUIRES_VALIDATION status.
- D6: Cross-requirement provenance (source_requirement_ids) is preserved on shared fields
      (CompanyCode, SalesOrder, FilterByCompanyCode).
- D7: CurrentVsPriorPeriod is canonicalized across all variants and kept separate from YoYGrowth.
- D8: All 4 Excel rows, all 14 KPIs, SME exclusion, domain_counts, and formula integrity pass.
"""

from __future__ import annotations

from pathlib import Path

from src.sap.models import CDSFieldMetadata, CDSLayer, CDSViewMetadata
from src.services.analytical_cds_generation.adapters.multi_cds_adapter import MultiCDSAdapter
from src.services.analytical_cds_generation.planning.analytical_model_planner import (
    AnalyticalModelPlanner,
)
from src.services.requirement_intelligence.config import RequirementIntelligenceConfig
from src.services.requirement_intelligence.models import (
    InputSourceType,
    MetadataVerificationStatus,
    RequirementInput,
    SemanticCategory,
)
from src.services.requirement_intelligence.requirement_analyzer import RequirementAnalyzer
from src.services.requirement_intelligence.sap_semantic_mapper import (
    canonicalize_analytical_requirement_name,
)
from src.services.requirement_intelligence.semantic_validator import classify_eleven_way


def _analyzer(tmp_path: Path) -> RequirementAnalyzer:
    cfg = RequirementIntelligenceConfig(
        cds_db_path=tmp_path / "absent_sap_cds.db",
        s4hana_release="2025",
        s4core_release="109",
        sap_connector_enabled=False,
        sap_connector_type="stub",
        sap_live_read_only=True,
        llm_configured=False,
    )
    return RequirementAnalyzer(config=cfg)


def _actual_workbook_rows() -> list[dict]:
    """Exact cell contents from S4HANA_Dashboard_Requirements.xlsx (Sheet1 A1:G5)."""
    return [
        {
            "req_number": "1_Sales",
            "source_requirement_id": "1_Sales",
            "source_sheet": "Sheet1",
            "source_row_number": 2,
            "req_details": "Sales Analysis Dashboard",
            "system_to_get": "SAP S/4HANA (ACDOCA, VBRP, VBAK/VBAP, Material Ledger)",
            "kpi_details": "Revenue, Sales Volume, Gross Margin %, Order Intake, YoY Growth, Top Products, Top Customers",
            "kpi_conditions": "Filter by Company Code, Sales Org, Product, Customer, Period; drill-down from summary to invoice level",
            "dashboard_count_pages": "2",
            "sme": "Sales Controller / OTC SME",
        },
        {
            "req_number": "2_Sales",
            "source_requirement_id": "2_Sales",
            "source_sheet": "Sheet1",
            "source_row_number": 3,
            "req_details": "Customer Performance Dashboard",
            "system_to_get": "SAP S/4HANA (Business Partner, SD Billing, Sales Orders)",
            "kpi_details": "Customer Revenue, Profitability, Average Order Value, Repeat Purchase %, Customer Ranking, Open Orders",
            "kpi_conditions": "Analyze active customers only; compare current vs prior periods; segment by region/channel/customer group",
            "dashboard_count_pages": "2",
            "sme": "Sales & Customer Analytics SME",
        },
        {
            "req_number": "3_procurement",
            "source_requirement_id": "3_procurement",
            "source_sheet": "Sheet1",
            "source_row_number": 4,
            "req_details": "Spend Analysis Dashboard",
            "system_to_get": "SAP S/4HANA (MM, FI, Purchasing Documents, ACDOCA)",
            "kpi_details": "Total Spend, Spend by Vendor, Spend by Category, Maverick Spend %, PO Compliance %, Top Vendors",
            "kpi_conditions": "Filter by company code, plant, vendor, category and period",
            "dashboard_count_pages": "4",
            "sme": "Procurement / Source-to-Pay SME",
        },
        {
            "req_number": "4_Finance",
            "source_requirement_id": "4_Finance",
            "source_sheet": "Sheet1",
            "source_row_number": 5,
            "req_details": "Accounts Receivable Dashboard",
            "system_to_get": "SAP S/4HANA (FI-AR, Universal Journal ACDOCA, Customer Line Items)",
            "kpi_details": "Outstanding AR, Aging Bucket Analysis",
            "kpi_conditions": "Aging buckets 0-30,31-60,61-90,90+ days; monitor open/cleared items; filter by customer and company code",
            "dashboard_count_pages": "3",
            "sme": "Finance AR SME",
        },
    ]


def _minimal_sales_view() -> CDSViewMetadata:
    return CDSViewMetadata(
        view_name="I_BILLINGDOCUMENTITEM",
        description="Billing Document Item",
        layer=CDSLayer.BASIC,
        source_type="view_entity",
        source_tables=["VBRP"],
        evidence_source="LOCAL_SQLITE_INDEX",
        fields=[
            CDSFieldMetadata(name="BillingDocument", alias="BillingDocument", abap_type="CHAR", is_key=True),
            CDSFieldMetadata(name="BillingDocumentItem", alias="BillingDocumentItem", abap_type="NUMC", is_key=True),
            CDSFieldMetadata(name="CompanyCode", alias="CompanyCode", abap_type="CHAR", is_key=False),
            CDSFieldMetadata(name="SalesOrganization", alias="SalesOrganization", abap_type="CHAR", is_key=False),
            CDSFieldMetadata(name="SoldToParty", alias="Customer", abap_type="CHAR", is_key=False),
            CDSFieldMetadata(
                name="NetAmount",
                alias="NetAmount",
                abap_type="CURR",
                is_key=False,
                annotations={"Semantics.amount.currencyCode": "TransactionCurrency"},
            ),
            CDSFieldMetadata(
                name="TransactionCurrency",
                alias="TransactionCurrency",
                abap_type="CUKY",
                is_key=False,
            ),
        ],
    )


class TestExcelSemanticClassificationFixes:
    def test_actual_workbook_end_to_end_reconciliation(self, tmp_path: Path) -> None:
        res = _analyzer(tmp_path).analyze(
            RequirementInput(
                source_type=InputSourceType.XLSX,
                business_domains=["Sales"],  # Simulates single-domain UI default
                tabular_rows=_actual_workbook_rows(),
            )
        )

        # All 4 requirement IDs and domains preserved independently
        req_ids = [r["source_requirement_id"] for r in res.requirement_results]
        assert req_ids == ["1_Sales", "2_Sales", "3_procurement", "4_Finance"]
        assert res.domain == "Multiple Domains"
        assert res.domain_counts == {
            "Sales & Distribution (SD)": 2,
            "Sourcing & Procurement (MM-PUR)": 1,
            "Financial Accounting (FI)": 1,
        }
        assert res.completeness_validation["domain_counts"] == res.domain_counts

        measures_by_name = {m.name: m for m in res.semantic_validation.validated_measures}
        dims_by_name = {d.name: d for d in res.semantic_validation.validated_dimensions}
        ar_by_name = {a["name"]: a for a in res.semantic_validation.analytical_requirements}
        rf_by_name = {rf.name: rf for rf in res.required_fields}

        # SME metadata excluded from measures, dimensions, and required_fields
        for sme_tok in (
            "SalesController",
            "OTCSME",
            "SalesControllerOTCSME",
            "SalesCustomerAnalyticsSME",
            "ProcurementSourceToPaySME",
            "FinanceARSME",
        ):
            assert sme_tok not in measures_by_name
            assert sme_tok not in dims_by_name
            assert sme_tok not in rf_by_name
        assert res.requirement_results[0]["sme"] == "Sales Controller / OTC SME"
        assert res.requirement_results[1]["sme"] == "Sales & Customer Analytics SME"
        assert res.requirement_results[2]["sme"] == "Procurement / Source-to-Pay SME"
        assert res.requirement_results[3]["sme"] == "Finance AR SME"

        # All 14 requested KPIs / measures retained
        expected_kpis = {
            "Revenue",
            "SalesVolume",
            "OrderIntake",
            "GrossMargin",
            "YoYGrowth",
            "CustomerRevenue",
            "Profitability",
            "AverageOrderValue",
            "RepeatPurchase",
            "OpenOrders",
            "TotalSpend",
            "MaverickSpend",
            "POCompliance",
            "OutstandingAR",
        }
        assert expected_kpis.issubset(set(measures_by_name.keys()))

        # Exactly one YoYGrowth entry (separate from CurrentVsPriorPeriod)
        yoy_entries = [m for m in res.semantic_validation.validated_measures if m.name == "YoYGrowth"]
        assert len(yoy_entries) == 1
        assert yoy_entries[0].source_requirement_id == "1_Sales"
        assert yoy_entries[0].primary_category == SemanticCategory.CALCULATED_MEASURE
        assert yoy_entries[0].formula is not None

        # D1: AnalyzeActiveCustomersOnly is Filter/AnalyticalRequirement, NEVER Measure or Dimension
        assert "AnalyzeActiveCustomersOnly" not in measures_by_name
        assert "AnalyzeActiveCustomersOnly" not in dims_by_name
        assert "AnalyzeActiveCustomersOnly" not in rf_by_name
        assert "AnalyzeActiveCustomersOnly" in ar_by_name
        assert ar_by_name["AnalyzeActiveCustomersOnly"]["source_requirement_id"] == "2_Sales"
        assert ar_by_name["AnalyzeActiveCustomersOnly"]["requirement_type"] == "Filter"

        # D1: Post-validation requirement_results consistency with consolidated fields
        rr_by_id = {r["source_requirement_id"]: r for r in res.requirement_results}
        assert "AnalyzeActiveCustomersOnly" not in rr_by_id["2_Sales"]["measures"]
        assert "AnalyzeActiveCustomersOnly" not in rr_by_id["2_Sales"]["dimensions"]
        assert "AnalyzeActiveCustomersOnly" in rr_by_id["2_Sales"]["analytical_requirements"]
        assert "SalesOrganization" in rr_by_id["1_Sales"]["dimensions"]
        assert "SalesOrg" not in rr_by_id["1_Sales"]["dimensions"]
        assert "Supplier" in rr_by_id["3_procurement"]["dimensions"]
        assert "Vendor" not in rr_by_id["3_procurement"]["dimensions"]

        # D2: Region, Channel, CustomerGroup extracted independently (not squashed compound string)
        assert "Region" in dims_by_name
        assert "Channel" in dims_by_name
        assert "CustomerGroup" in dims_by_name
        assert "SegmentByRegionChannelCustomerGroup" not in dims_by_name
        assert "Channel" not in measures_by_name
        assert "Region" not in measures_by_name
        assert "CustomerGroup" not in measures_by_name
        assert "Region" in rr_by_id["2_Sales"]["dimensions"]
        assert "Channel" in rr_by_id["2_Sales"]["dimensions"]
        assert "CustomerGroup" in rr_by_id["2_Sales"]["dimensions"]

        # D3: Category and Period extracted independently (never CategoryAndPeriod)
        assert "Category" in dims_by_name
        assert "Period" in dims_by_name
        assert "CategoryAndPeriod" not in dims_by_name
        assert "Category" in rr_by_id["3_procurement"]["dimensions"]
        assert "Period" in rr_by_id["3_procurement"]["dimensions"]
        assert "Plant" in rr_by_id["3_procurement"]["dimensions"]

        # D4: Aging buckets, intervals, Days, OpenClearedStatus, MonitorOpenClearedItems preserved honestly
        expected_intervals = ["0-30", "31-60", "61-90", "90+ days"]
        assert "AgingBuckets" in dims_by_name
        assert dims_by_name["AgingBuckets"].metadata.get("aging_intervals") == expected_intervals
        assert dims_by_name["AgingBuckets"].suggested_sap_field is None
        assert dims_by_name["AgingBuckets"].verification_status == MetadataVerificationStatus.REQUIRES_VALIDATION
        assert "AgingBuckets030" not in dims_by_name
        assert "Days" in dims_by_name
        assert "Days" not in measures_by_name
        assert dims_by_name["Days"].primary_category == SemanticCategory.TIME_DIMENSION
        assert dims_by_name["Days"].suggested_sap_field is None
        assert "OpenClearedStatus" in dims_by_name
        assert "OpenClearedStatus" not in measures_by_name
        assert dims_by_name["OpenClearedStatus"].suggested_sap_field is None
        assert "AgingBucketAnalysis" in ar_by_name
        assert ar_by_name["AgingBucketAnalysis"]["aging_intervals"] == expected_intervals
        assert "MonitorOpenClearedItems" in ar_by_name
        assert "Customer" in rr_by_id["4_Finance"]["dimensions"]
        assert "CompanyCode" in rr_by_id["4_Finance"]["dimensions"]

        # D7: CurrentVsPriorPeriod canonicalized & separate from YoYGrowth
        assert "CurrentVsPriorPeriod" in ar_by_name
        assert "CompareCurrentVsPriorPeriods" not in ar_by_name
        assert ar_by_name["CurrentVsPriorPeriod"]["requirement_type"] == "Period Comparison"
        assert ar_by_name["CurrentVsPriorPeriod"]["source_requirement_id"] == "2_Sales"

        # Analytical requirements retained (not forced into measures)
        for ar_name in (
            "TopProducts",
            "TopCustomers",
            "SpendByVendor",
            "SpendByCategory",
            "AgingBucketAnalysis",
            "MonitorOpenClearedItems",
            "CurrentVsPriorPeriod",
            "FilterByCompanyCode",
            "FilterByCustomerAndCompanyCode",
            "DrillDownFromSummaryToInvoiceLevel",
        ):
            assert ar_name in ar_by_name, f"Missing analytical requirement: {ar_name}"
            assert ar_name not in measures_by_name

        # D6: Cross-requirement provenance preserved
        assert dims_by_name["CompanyCode"].source_requirement_id == "1_Sales"
        assert dims_by_name["CompanyCode"].source_requirement_ids == ["1_Sales", "3_procurement", "4_Finance"]
        assert rf_by_name["CompanyCode"].source_requirement_ids == ["1_Sales", "3_procurement", "4_Finance"]
        assert dims_by_name["SalesOrder"].source_requirement_ids == ["1_Sales", "2_Sales"]
        assert ar_by_name["FilterByCompanyCode"]["source_requirement_ids"] == ["1_Sales", "3_procurement"]
        assert dims_by_name["Customer"].source_requirement_ids == ["1_Sales", "4_Finance"]
        assert dims_by_name["Period"].source_requirement_ids == ["1_Sales", "3_procurement"]

        # Formula integrity: no invented physical operands or formulas
        assert measures_by_name["Revenue"].primary_category == SemanticCategory.BUSINESS_MEASURE
        assert measures_by_name["Revenue"].verification_status == MetadataVerificationStatus.REQUIRES_VALIDATION
        assert measures_by_name["GrossMargin"].primary_category == SemanticCategory.CALCULATED_MEASURE
        assert measures_by_name["GrossMargin"].verification_status == MetadataVerificationStatus.REQUIRES_VALIDATION
        assert measures_by_name["Profitability"].primary_category == SemanticCategory.CALCULATED_MEASURE
        assert measures_by_name["Profitability"].suggested_sap_field is None
        assert measures_by_name["Profitability"].formula is None
        assert measures_by_name["AverageOrderValue"].primary_category == SemanticCategory.CALCULATED_MEASURE
        assert measures_by_name["AverageOrderValue"].suggested_sap_field is None
        assert measures_by_name["RepeatPurchase"].primary_category == SemanticCategory.CALCULATED_MEASURE
        assert measures_by_name["RepeatPurchase"].suggested_sap_field is None
        assert measures_by_name["RepeatPurchase"].formula is None
        assert measures_by_name["POCompliance"].primary_category == SemanticCategory.CALCULATED_MEASURE
        assert measures_by_name["POCompliance"].suggested_sap_field is None
        assert measures_by_name["POCompliance"].formula is None

        # D5: Analytical requirements reach MultiCDSAdapter and AnalyticalModelPlanner
        bundle = MultiCDSAdapter.adapt(res, [_minimal_sales_view()], sap_release="2025")
        bundle_ar_names = {ar.name for ar in bundle.analytical_requirements}
        for ar_name in (
            "TopProducts",
            "TopCustomers",
            "SpendByVendor",
            "SpendByCategory",
            "AgingBucketAnalysis",
            "MonitorOpenClearedItems",
            "CurrentVsPriorPeriod",
            "AnalyzeActiveCustomersOnly",
        ):
            assert ar_name in bundle_ar_names
        assert set(["1_Sales", "2_Sales", "3_procurement", "4_Finance"]).issubset(
            set(bundle.source_requirement_ids)
        )
        # Analytical requirements remain separate from physical CDS field mappings
        mapped_names = {fm.requested_field for fm in bundle.field_mappings}
        assert "AnalyzeActiveCustomersOnly" not in mapped_names
        assert "AgingBucketAnalysis" not in mapped_names
        assert "MonitorOpenClearedItems" not in mapped_names

        plan_res = AnalyticalModelPlanner().plan(
            res,
            [_minimal_sales_view()],
            sap_release="2025",
        )
        plan_ar_by_name = {ar.name: ar for ar in plan_res.analytical_requirements}
        assert "CurrentVsPriorPeriod" in plan_ar_by_name
        assert plan_ar_by_name["AgingBucketAnalysis"].aging_intervals == expected_intervals
        assert plan_ar_by_name["AnalyzeActiveCustomersOnly"].status == "REQUIRES_VALIDATION"
        assert plan_res.analytical_model is not None
        model_ar_names = {ar["name"] for ar in plan_res.analytical_model.analytical_requirements}
        assert "TopProducts" in model_ar_names
        assert "MonitorOpenClearedItems" in model_ar_names

    def test_kpi_evidence_guard_and_current_vs_prior_canonicalization(self) -> None:
        # "Structured KPI condition" must NOT promote an unknown condition into BusinessMeasure
        cat_cond, _ = classify_eleven_way(
            "AnalyzeActiveCustomersOnly",
            current_role="Dimension",
            evidence="Structured KPI condition",
        )
        assert cat_cond == "AnalyticalRequirement"

        cat_generic_cond, _ = classify_eleven_way(
            "CustomBusinessScopeRule",
            current_role="Dimension",
            evidence="Structured KPI condition",
        )
        assert cat_generic_cond != "BusinessMeasure"

        # Genuine "Structured KPI metrics" evidence continues to classify measures
        cat_kpi, _ = classify_eleven_way(
            "CustomBookingIndex",
            current_role="Measure",
            evidence="Structured KPI metrics",
        )
        assert cat_kpi == "BusinessMeasure"

        # All CurrentVsPriorPeriod variants canonicalize identically; YoYGrowth remains separate
        for variant in (
            "CurrentVsPriorPeriod",
            "CompareCurrentVsPriorPeriods",
            "Current vs Prior Period",
            "Compare Current vs Prior Period",
        ):
            assert canonicalize_analytical_requirement_name(variant) == "CurrentVsPriorPeriod"
        assert canonicalize_analytical_requirement_name("YoYGrowth") == "YoYGrowth"
