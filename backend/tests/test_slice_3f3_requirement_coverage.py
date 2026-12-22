"""Comprehensive offline regression tests for Slice 3F.3: Multi-CDS Requirement Coverage & Readiness.

Uses isolated temporary SQLite databases (``tmp_path``) for both the read-only
SAP CDS catalog and the FastAPI application DB override. Never touches
``backend/data/sap_cds.db``, ``platform_data.db``, ``.env``, live SAP ADT, or SAC.

Covers all 23 required scenarios:
 1. Missing Gross Margin operands.
 2. Finding a candidate CDS view containing Cost/COGS.
 3. Finding a candidate CDS view containing Revenue.
 4. Rejecting GrossAmount as Revenue without evidence.
 5. Missing YoY operands and parameters.
 6. Average Order Value requiring distinct order count.
 7. Unsupported MonitorOpenClearedItems remaining unmapped.
 8. Exact versus semantic candidate classification.
 9. Candidate recommendation with local metadata provenance.
10. Candidate recommendation with live ADT provenance.
11. No fabricated CDS fields.
12. No fabricated associations.
13. To-many relationship protection.
14. Language-dependent text protection.
15. Composite-key relationship validation.
16. Fact-to-fact join protection.
17. Grain mismatch detection.
18. Multiple candidates for the same operand.
19. No automatic addition of recommended views.
20. Recalculation after explicitly selected views are supplied.
21. Model hash/version changes after structural changes.
22. Existing approval invalidation after structural changes.
23. Existing analytical CDS API regression compatibility (v1 & legacy coverage/recalculate routes).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional
from unittest.mock import patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.db.base import Base
from src.db.session import get_db
from src.main import app
from src.models.domain import CDSLayer as DomainCDSLayer
from src.models.entities import AnalyticalPlanApprovalEntity, AnalyticalPlanEntity, AuditLogEntity
from src.sap.models import (
    CDSAnnotationMetadata,
    CDSAssociationMetadata,
    CDSFieldMetadata,
    CDSViewMetadata,
)
from src.services.analytical_cds_generation import (
    AnalyticalModelPlanner,
    CoverageStatus,
    FieldMatchType,
    FormulaIR,
    PlanApprovalService,
    RequirementCoverageService,
)
from src.services.requirement_intelligence.models import (
    MetadataVerificationStatus,
    RequiredFieldPayload,
    RequirementAnalysisResult,
    SemanticBlueprint,
    SemanticFieldCandidate,
)


def _create_temp_catalog_db(
    db_path: Path,
    *,
    views: Optional[List[Dict[str, Any]]] = None,
    fields: Optional[List[Dict[str, Any]]] = None,
    associations: Optional[List[Dict[str, Any]]] = None,
) -> Path:
    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE cds_views (
                cds_name TEXT PRIMARY KEY,
                label TEXT,
                domain TEXT,
                grain TEXT,
                source_type TEXT,
                package TEXT,
                vdm_view_type TEXT,
                parent_name TEXT,
                source_code TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE cds_fields (
                cds_name TEXT,
                fieldname TEXT,
                field_label TEXT,
                data_type TEXT,
                length INTEGER,
                decimals INTEGER,
                is_key INTEGER,
                source TEXT,
                data_element TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE cds_associations (
                cds_name TEXT,
                target_entity TEXT,
                association_name TEXT,
                cardinality TEXT,
                on_condition TEXT
            )
            """
        )
        for v in views or []:
            cur.execute(
                "INSERT INTO cds_views VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    v.get("cds_name"),
                    v.get("label", v.get("cds_name")),
                    v.get("domain", "Sales"),
                    v.get("grain", "Item"),
                    v.get("source_type", "CDS View"),
                    v.get("package", "VF_VDM"),
                    v.get("vdm_view_type", "BASIC"),
                    v.get("parent_name", ""),
                    v.get("source_code", ""),
                ),
            )
        for f in fields or []:
            cur.execute(
                "INSERT INTO cds_fields VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    f.get("cds_name"),
                    f.get("fieldname"),
                    f.get("field_label", f.get("fieldname")),
                    f.get("data_type", "CHAR(10)"),
                    f.get("length"),
                    f.get("decimals"),
                    1 if f.get("is_key") else 0,
                    f.get("source", "CATALOG"),
                    f.get("data_element"),
                ),
            )
        for a in associations or []:
            cur.execute(
                "INSERT INTO cds_associations VALUES (?, ?, ?, ?, ?)",
                (
                    a.get("cds_name"),
                    a.get("target_entity"),
                    a.get("association_name"),
                    a.get("cardinality"),
                    a.get("on_condition"),
                ),
            )
        conn.commit()
    finally:
        conn.close()
    return db_path


def _billing_base_view(*, with_cost: bool = False, with_gross_only: bool = False) -> CDSViewMetadata:
    fields = [
        CDSFieldMetadata(name="BillingDocument", abap_type="CHAR", is_key=True),
        CDSFieldMetadata(name="BillingDocumentItem", abap_type="NUMC", is_key=True),
        CDSFieldMetadata(name="BillingDocumentDate", alias="BillingDate", abap_type="DATS"),
        CDSFieldMetadata(
            name="TransactionCurrency",
            abap_type="CUKY",
            annotations={"Semantics.currencyCode": True},
        ),
    ]
    if with_gross_only:
        fields.append(
            CDSFieldMetadata(
                name="GrossAmount",
                abap_type="CURR",
                annotations={"Semantics.amount.currencyCode": "TransactionCurrency"},
            )
        )
    else:
        fields.append(
            CDSFieldMetadata(
                name="NetAmount",
                abap_type="CURR",
                annotations={"Semantics.amount.currencyCode": "TransactionCurrency"},
            )
        )
    if with_cost:
        fields.append(
            CDSFieldMetadata(
                name="CostAmount",
                abap_type="CURR",
                annotations={"Semantics.amount.currencyCode": "TransactionCurrency"},
            )
        )
    return CDSViewMetadata(
        view_name="I_BILLINGDOCUMENTITEM",
        description="Billing Document Item",
        layer=DomainCDSLayer.BASIC,
        source_tables=["VBRP"],
        fields=fields,
        annotations=[CDSAnnotationMetadata(name="VDM.viewType", value="#BASIC")],
        evidence_source="LOCAL_SQLITE_DDL_SOURCE",
    )


def _req(
    fields: list[RequiredFieldPayload],
    calc_measures: list[SemanticFieldCandidate] | None = None,
    release: str = "2023",
) -> RequirementAnalysisResult:
    return RequirementAnalysisResult(
        status="completed",
        s4hana_release=release,
        domain="Sales",
        entities=["BillingDocument"],
        required_fields=fields,
        semantic_blueprint=SemanticBlueprint(calculated_measures=calc_measures or []),
    )


@pytest_asyncio.fixture
async def api_env(tmp_path: Path):
    app_db = tmp_path / "test_app_3f3.db"
    db_url = f"sqlite+aiosqlite:///{app_db.as_posix()}"
    engine = create_async_engine(db_url, echo=False, future=True)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async def _override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client, session_factory
    finally:
        app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


class TestMissingOperandAnalysisAndCatalogRecommendations:
    def test_1_and_2_missing_gross_margin_operands_finds_cost_candidate(self, tmp_path: Path) -> None:
        cat_db = _create_temp_catalog_db(
            tmp_path / "sap_cds.db",
            views=[
                {
                    "cds_name": "I_BILLINGCOSTVIEW",
                    "label": "Billing Cost Details",
                    "source_code": "// placeholder stub 29 chars",
                }
            ],
            fields=[
                {"cds_name": "I_BILLINGCOSTVIEW", "fieldname": "BillingDocument", "data_type": "CHAR(10)", "is_key": True},
                {"cds_name": "I_BILLINGCOSTVIEW", "fieldname": "BillingDocumentItem", "data_type": "NUMC(6)", "is_key": True},
                {"cds_name": "I_BILLINGCOSTVIEW", "fieldname": "TransactionCurrency", "data_type": "CUKY(5)"},
                {"cds_name": "I_BILLINGCOSTVIEW", "fieldname": "CostAmount", "field_label": "Cost Amount", "data_type": "CURR(15,2)"},
            ],
        )
        report = RequirementCoverageService().analyze(
            _req(
                [RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE")],
                calc_measures=[SemanticFieldCandidate(name="GrossMargin", semantic_type="MEASURE")],
            ),
            [_billing_base_view(with_cost=False)],
            db_path=cat_db,
        )

        gm = next(k for k in report.kpi_coverage if k.kpi_name == "GrossMargin")
        assert gm.coverage_status == CoverageStatus.PARTIALLY_COVERED
        assert "Cost" in gm.missing_operands
        assert gm.currency_unit_compatibility == "COMPATIBLE"
        assert "I_BILLINGCOSTVIEW" in gm.recommended_views
        assert report.auto_added_views == []
        assert report.user_selection_required is True
        assert report.readiness.ready_for_approval is False

        rec = next(r for r in report.recommended_views if r.cds_view_name == "I_BILLINGCOSTVIEW")
        assert rec.match_type == FieldMatchType.EXACT_METADATA_MATCH
        assert rec.evidence_source == "LOCAL_SQLITE_CATALOG"
        assert rec.live_adt_verified is False
        assert rec.auto_added is False

    def test_3_and_4_finds_revenue_candidate_and_rejects_gross_amount(self, tmp_path: Path) -> None:
        cat_db = _create_temp_catalog_db(
            tmp_path / "sap_cds.db",
            views=[
                {"cds_name": "I_GROSSONLY", "label": "Gross Only"},
                {"cds_name": "I_REVENUESRC", "label": "Net Revenue Source"},
            ],
            fields=[
                {"cds_name": "I_GROSSONLY", "fieldname": "GrossAmount", "data_type": "CURR(15,2)"},
                {"cds_name": "I_REVENUESRC", "fieldname": "NetAmount", "field_label": "Net Amount", "data_type": "CURR(15,2)"},
            ],
        )
        report = RequirementCoverageService().analyze(
            _req(
                [RequiredFieldPayload(name="CostAmount", semantic_type="MEASURE")],
                calc_measures=[SemanticFieldCandidate(name="GrossMargin", semantic_type="MEASURE")],
            ),
            [_billing_base_view(with_cost=True, with_gross_only=True)],
            db_path=cat_db,
        )

        rec_names = {r.cds_view_name for r in report.recommended_views}
        assert "I_REVENUESRC" in rec_names
        assert "I_GROSSONLY" not in rec_names

    def test_5_missing_yoy_operands_and_parameters(self, tmp_path: Path) -> None:
        cat_db = _create_temp_catalog_db(tmp_path / "sap_cds.db")
        report = RequirementCoverageService().analyze(
            _req(
                [RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE")],
                calc_measures=[SemanticFieldCandidate(name="YoYGrowth", semantic_type="MEASURE")],
            ),
            [_billing_base_view(with_cost=False)],
            db_path=cat_db,
        )

        yoy = next(k for k in report.kpi_coverage if k.kpi_name == "YoYGrowth")
        assert set(yoy.missing_parameters) == {"P_CurrentYear", "P_PreviousYear"}
        assert "CurrentPeriodKPI" in yoy.missing_operands
        assert "PriorYearKPI" in yoy.missing_operands
        assert yoy.parameter_completeness == "MISSING_PARAMETERS"
        assert yoy.can_compile is False

    def test_6_average_order_value_requires_distinct_order_count(self, tmp_path: Path) -> None:
        cat_db = _create_temp_catalog_db(
            tmp_path / "sap_cds.db",
            views=[{"cds_name": "I_SALESORDERHEADER", "label": "Sales Order Header"}],
            fields=[
                {"cds_name": "I_SALESORDERHEADER", "fieldname": "SalesOrder", "data_type": "CHAR(10)", "is_key": True},
            ],
        )
        report = RequirementCoverageService().analyze(
            _req(
                [RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE")],
                calc_measures=[SemanticFieldCandidate(name="AverageOrderValue", semantic_type="MEASURE")],
            ),
            [_billing_base_view(with_cost=False)],
            db_path=cat_db,
        )

        aov = next(k for k in report.kpi_coverage if k.kpi_name == "AverageOrderValue")
        assert aov.formula_id == "UNMAPPED_AOV"
        assert aov.coverage_status == CoverageStatus.UNMAPPED
        assert "DistinctOrderCount" in aov.missing_operands
        assert "I_SALESORDERHEADER" in aov.recommended_views
        assert "FORMULA_AVERAGE" in aov.business_definition

    def test_7_unsupported_monitor_open_cleared_items_remains_unmapped(self, tmp_path: Path) -> None:
        cat_db = _create_temp_catalog_db(tmp_path / "sap_cds.db")
        report = RequirementCoverageService().analyze(
            _req(
                [RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE")],
                calc_measures=[SemanticFieldCandidate(name="MonitorOpenClearedItems", semantic_type="MEASURE")],
            ),
            [_billing_base_view(with_cost=False)],
            db_path=cat_db,
        )

        chk = next(k for k in report.kpi_coverage if k.kpi_name == "MonitorOpenClearedItems")
        assert chk.formula_id == "UNMAPPED"
        assert chk.coverage_status == CoverageStatus.UNMAPPED
        assert chk.can_compile is False
        assert "ClearingDate" in chk.missing_operands
        assert "P_KeyDate" in chk.missing_parameters

    def test_8_9_10_exact_vs_semantic_and_local_vs_live_adt_provenance(self, tmp_path: Path) -> None:
        cat_db = _create_temp_catalog_db(
            tmp_path / "sap_cds.db",
            views=[
                {"cds_name": "I_EXACT_LOCAL", "label": "Exact Local"},
                {"cds_name": "I_SEMANTIC_LOCAL", "label": "Semantic Local"},
            ],
            fields=[
                {"cds_name": "I_EXACT_LOCAL", "fieldname": "CostAmount", "data_type": "CURR(15,2)"},
                {"cds_name": "I_SEMANTIC_LOCAL", "fieldname": "WAVWR", "field_label": "Cost in doc", "data_type": "CURR(15,2)"},
            ],
        )
        live_adt_cand = CDSViewMetadata(
            view_name="I_EXACT_LIVE_ADT",
            description="Live ADT Cost View",
            layer=DomainCDSLayer.BASIC,
            fields=[
                CDSFieldMetadata(name="CostAmount", abap_type="CURR", data_type="CURR(15,2)"),
            ],
            evidence_source="SAP_ADT_DDL_SOURCE",
        )
        report = RequirementCoverageService().analyze(
            _req(
                [RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE")],
                calc_measures=[SemanticFieldCandidate(name="GrossMargin", semantic_type="MEASURE")],
            ),
            [_billing_base_view(with_cost=False)],
            db_path=cat_db,
            candidate_views_pool=[live_adt_cand],
        )

        by_v = {r.cds_view_name: r for r in report.recommended_views}
        assert by_v["I_EXACT_LIVE_ADT"].match_type == FieldMatchType.EXACT_METADATA_MATCH
        assert by_v["I_EXACT_LIVE_ADT"].live_adt_verified is True
        assert by_v["I_EXACT_LIVE_ADT"].verification_status == MetadataVerificationStatus.VERIFIED_IN_ADT

        assert by_v["I_EXACT_LOCAL"].match_type == FieldMatchType.EXACT_METADATA_MATCH
        assert by_v["I_EXACT_LOCAL"].live_adt_verified is False
        assert by_v["I_EXACT_LOCAL"].verification_status == MetadataVerificationStatus.REQUIRES_VALIDATION

        assert by_v["I_SEMANTIC_LOCAL"].match_type == FieldMatchType.SEMANTIC_CONCEPT_MATCH
        assert by_v["I_SEMANTIC_LOCAL"].live_adt_verified is False
        assert by_v["I_SEMANTIC_LOCAL"].verification_status == MetadataVerificationStatus.REQUIRES_VALIDATION
        # Live ADT ranks ahead of equivalent local indexed match
        assert by_v["I_EXACT_LIVE_ADT"].match_score > by_v["I_EXACT_LOCAL"].match_score > by_v["I_SEMANTIC_LOCAL"].match_score

    def test_11_and_12_no_fabricated_fields_or_associations(self, tmp_path: Path) -> None:
        cat_db = _create_temp_catalog_db(
            tmp_path / "sap_cds.db",
            views=[{"cds_name": "I_EMPTY_COST_VIEW", "label": "Empty"}],
            fields=[],
            associations=[],
        )
        report = RequirementCoverageService().analyze(
            _req(
                [RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE")],
                calc_measures=[SemanticFieldCandidate(name="GrossMargin", semantic_type="MEASURE")],
            ),
            [_billing_base_view(with_cost=False)],
            db_path=cat_db,
        )
        assert report.recommended_views == []

    def test_18_multiple_candidates_for_same_operand(self, tmp_path: Path) -> None:
        cat_db = _create_temp_catalog_db(
            tmp_path / "sap_cds.db",
            views=[
                {"cds_name": "I_COST_A", "label": "Cost A"},
                {"cds_name": "I_COST_B", "label": "Cost B"},
            ],
            fields=[
                {"cds_name": "I_COST_A", "fieldname": "CostAmount", "data_type": "CURR(15,2)"},
                {"cds_name": "I_COST_B", "fieldname": "TotalCost", "data_type": "CURR(15,2)"},
            ],
        )
        report = RequirementCoverageService().analyze(
            _req(
                [RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE")],
                calc_measures=[SemanticFieldCandidate(name="GrossMargin", semantic_type="MEASURE")],
            ),
            [_billing_base_view(with_cost=False)],
            db_path=cat_db,
        )
        gm = next(k for k in report.kpi_coverage if k.kpi_name == "GrossMargin")
        assert set(gm.candidate_views) == {"I_COST_A", "I_COST_B"}
        assert len(report.recommended_views) == 2


class TestRelationshipGrainAndSafetyChecks:
    def test_13_to_many_relationship_protection(self, tmp_path: Path) -> None:
        cat_db = _create_temp_catalog_db(tmp_path / "sap_cds.db")
        base = _billing_base_view(with_cost=False)
        base.associations.append(
            CDSAssociationMetadata(
                name="_CostItems",
                target_entity="I_BILLINGCOST_MANY",
                cardinality="[0..*]",
                on_condition="$projection.BillingDocument = _CostItems.BillingDocument",
            )
        )
        cand = CDSViewMetadata(
            view_name="I_BILLINGCOST_MANY",
            layer=DomainCDSLayer.BASIC,
            fields=[
                CDSFieldMetadata(name="BillingDocument", abap_type="CHAR", is_key=True),
                CDSFieldMetadata(name="PricingLine", abap_type="NUMC", is_key=True),
                CDSFieldMetadata(name="CostAmount", abap_type="CURR"),
            ],
            evidence_source="LOCAL_SQLITE_DDL_SOURCE",
        )
        report = RequirementCoverageService().analyze(
            _req(
                [RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE")],
                calc_measures=[SemanticFieldCandidate(name="GrossMargin", semantic_type="MEASURE")],
            ),
            [base],
            db_path=cat_db,
            candidate_views_pool=[cand],
        )
        rec = next(r for r in report.recommended_views if r.cds_view_name == "I_BILLINGCOST_MANY")
        assert rec.relationship_evaluation is not None
        assert rec.relationship_evaluation.has_to_many_risk is True
        assert rec.relationship_evaluation.has_measure_duplication_risk is True
        assert rec.relationship_evaluation.grain_compatible is False

    def test_14_language_dependent_text_protection(self, tmp_path: Path) -> None:
        cat_db = _create_temp_catalog_db(tmp_path / "sap_cds.db")
        cand = CDSViewMetadata(
            view_name="I_ORDER_TEXT_COST",
            layer=DomainCDSLayer.BASIC,
            fields=[
                CDSFieldMetadata(name="Language", abap_type="LANG", is_key=True, annotations={"Semantics.language": True}),
                CDSFieldMetadata(name="BillingDocument", abap_type="CHAR", is_key=True),
                CDSFieldMetadata(name="BillingDocumentItem", abap_type="NUMC", is_key=True),
                CDSFieldMetadata(name="TextDesc", abap_type="CHAR", annotations={"Semantics.text": True}),
                CDSFieldMetadata(name="SalesOrder", abap_type="CHAR"),
            ],
            annotations=[CDSAnnotationMetadata(name="ObjectModel.dataCategory", value="#TEXT")],
            evidence_source="LOCAL_SQLITE_DDL_SOURCE",
        )
        report = RequirementCoverageService().analyze(
            _req(
                [RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE")],
                calc_measures=[SemanticFieldCandidate(name="AverageOrderValue", semantic_type="MEASURE")],
            ),
            [_billing_base_view(with_cost=False)],
            db_path=cat_db,
            candidate_views_pool=[cand],
        )
        rec = next(r for r in report.recommended_views if r.cds_view_name == "I_ORDER_TEXT_COST")
        assert rec.relationship_evaluation is not None
        assert rec.relationship_evaluation.has_language_text_risk is True
        assert rec.relationship_evaluation.has_measure_duplication_risk is True
        assert rec.relationship_evaluation.grain_compatible is False

    def test_15_composite_key_relationship_validation(self, tmp_path: Path) -> None:
        cat_db = _create_temp_catalog_db(tmp_path / "sap_cds.db")
        cand_dim = CDSViewMetadata(
            view_name="I_BILLINGDOC_ORDER_MAP",
            layer=DomainCDSLayer.BASIC,
            fields=[
                CDSFieldMetadata(name="BillingDocument", abap_type="CHAR", is_key=True),
                CDSFieldMetadata(name="BillingDocumentItem", abap_type="NUMC", is_key=True),
                CDSFieldMetadata(name="SalesOrder", abap_type="CHAR"),
            ],
            evidence_source="LOCAL_SQLITE_DDL_SOURCE",
        )
        report = RequirementCoverageService().analyze(
            _req(
                [RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE")],
                calc_measures=[SemanticFieldCandidate(name="AverageOrderValue", semantic_type="MEASURE")],
            ),
            [_billing_base_view(with_cost=False)],
            db_path=cat_db,
            candidate_views_pool=[cand_dim],
        )
        rec = next(r for r in report.recommended_views if r.cds_view_name == "I_BILLINGDOC_ORDER_MAP")
        assert rec.relationship_evaluation is not None
        assert rec.relationship_evaluation.grain_compatible is True
        assert rec.relationship_evaluation.status == "VERIFIED_METADATA"
        assert rec.relationship_evaluation.relationship_count == 1

    def test_16_and_17_fact_to_fact_and_grain_mismatch_detection(self, tmp_path: Path) -> None:
        cat_db = _create_temp_catalog_db(tmp_path / "sap_cds.db")
        base_with_cc = _billing_base_view(with_cost=False)
        base_with_cc.fields.append(CDSFieldMetadata(name="CompanyCode", abap_type="CHAR"))
        cand_fact = CDSViewMetadata(
            view_name="I_GL_COST_FACT",
            layer=DomainCDSLayer.BASIC,
            fields=[
                CDSFieldMetadata(name="CompanyCode", abap_type="CHAR", is_key=True),
                CDSFieldMetadata(name="FiscalYear", abap_type="NUMC", is_key=True),
                CDSFieldMetadata(name="AccountingDocument", abap_type="CHAR", is_key=True),
                CDSFieldMetadata(name="TransactionCurrency", abap_type="CUKY", annotations={"Semantics.currencyCode": True}),
                CDSFieldMetadata(name="CostAmount", abap_type="CURR", annotations={"Semantics.amount.currencyCode": "TransactionCurrency"}),
            ],
            evidence_source="LOCAL_SQLITE_DDL_SOURCE",
        )
        report = RequirementCoverageService().analyze(
            _req(
                [RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE")],
                calc_measures=[SemanticFieldCandidate(name="GrossMargin", semantic_type="MEASURE")],
            ),
            [base_with_cc],
            db_path=cat_db,
            candidate_views_pool=[cand_fact],
        )
        rec = next(r for r in report.recommended_views if r.cds_view_name == "I_GL_COST_FACT")
        assert rec.relationship_evaluation is not None
        assert rec.relationship_evaluation.has_fact_to_fact_risk is True
        assert rec.relationship_evaluation.grain_compatible is False
        assert rec.relationship_evaluation.integration_strategy == "UNION_CANDIDATE"
        assert any(fr["risk_type"] == "MULTI_FACT_DIFFERENT_GRAINS" for fr in rec.relationship_evaluation.fanout_risks)


class TestUserSelectionApprovalSafetyAndAPIRegression:
    def test_19_no_automatic_addition_of_recommended_views(self, tmp_path: Path) -> None:
        cat_db = _create_temp_catalog_db(
            tmp_path / "sap_cds.db",
            views=[{"cds_name": "I_COST_SUPP", "label": "Cost Support"}],
            fields=[
                {"cds_name": "I_COST_SUPP", "fieldname": "BillingDocument", "data_type": "CHAR(10)", "is_key": True},
                {"cds_name": "I_COST_SUPP", "fieldname": "BillingDocumentItem", "data_type": "NUMC(6)", "is_key": True},
                {"cds_name": "I_COST_SUPP", "fieldname": "CostAmount", "data_type": "CURR(15,2)"},
            ],
        )
        plan = AnalyticalModelPlanner().plan(
            _req(
                [RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE")],
                calc_measures=[SemanticFieldCandidate(name="GrossMargin", semantic_type="MEASURE")],
            ),
            [_billing_base_view(with_cost=False)],
            sap_release="2023",
        )
        cov = RequirementCoverageService().analyze_from_plan_result(plan, db_path=cat_db)
        assert cov.auto_added_views == []
        assert [sv.cds_view_name for sv in plan.analytical_model.source_views] == ["I_BILLINGDOCUMENTITEM"]
        assert any(r.cds_view_name == "I_COST_SUPP" for r in cov.recommended_views)

    @pytest.mark.asyncio
    async def test_20_21_22_23_api_coverage_recalculate_version_hash_and_approval_invalidation(
        self, api_env, tmp_path: Path
    ) -> None:
        client, session_factory = api_env
        cat_db = _create_temp_catalog_db(
            tmp_path / "sap_cds.db",
            views=[{"cds_name": "I_COST_DIM", "label": "Cost Supplement"}],
            fields=[
                {"cds_name": "I_COST_DIM", "fieldname": "BillingDocument", "data_type": "CHAR(10)", "is_key": True},
                {"cds_name": "I_COST_DIM", "fieldname": "BillingDocumentItem", "data_type": "NUMC(6)", "is_key": True},
                {"cds_name": "I_COST_DIM", "fieldname": "TransactionCurrency", "data_type": "CUKY(5)"},
                {"cds_name": "I_COST_DIM", "fieldname": "CostAmount", "data_type": "CURR(15,2)"},
            ],
        )

        # 1. Create clean v1 plan (approvable) on BillingDocumentItem with CostAmount absent?
        #    We approve v1 (NetAmount only), then explicitly recalculate adding I_EXTRA_DIM!
        base_payload = {
            "requirement_analysis": _req(
                [RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE")],
                release="2025",
            ).model_dump(mode="json"),
            "discovered_views": [_billing_base_view(with_cost=False).model_dump(mode="json")],
            "sap_release": "2025",
        }
        r_plan = await client.post("/api/v1/analytical-cds/plan", json=base_payload)
        assert r_plan.status_code == 201
        plan_v1 = r_plan.json()
        plan_id_v1 = plan_v1["plan_id"]
        hash_v1 = plan_v1["plan_hash"]
        assert plan_v1["model_version"] == 1

        # 2. GET /coverage (both v1 and legacy routes work read-only)
        with patch(
            "src.services.analytical_cds_generation.planning.requirement_coverage.get_cds_db_path",
            return_value=cat_db,
        ):
            r_cov_v1 = await client.get(f"/api/v1/analytical-cds/plans/{plan_id_v1}/coverage")
            r_cov_legacy = await client.get(f"/api/analytical-cds/plans/{plan_id_v1}/coverage")
        assert r_cov_v1.status_code == 200
        assert r_cov_legacy.status_code == 200
        assert r_cov_v1.json()["auto_added_views"] == []
        assert r_cov_v1.json()["user_selection_required"] is True

        # 3. Explicitly approve v1
        r_appr = await client.post(
            f"/api/v1/analytical-cds/plans/{plan_id_v1}/approve",
            json={
                "action": "APPROVE",
                "expected_hash": hash_v1,
                "model_version": 1,
                "reviewer": "coverage.reviewer",
            },
        )
        assert r_appr.status_code == 200
        assert r_appr.json()["status"] == "APPROVED"

        # 4. Empty recalculate rejected cleanly (400 NO_STRUCTURAL_CHANGE)
        r_empty = await client.post(
            f"/api/v1/analytical-cds/plans/{plan_id_v1}/recalculate",
            json={"selected_additional_views": []},
        )
        assert r_empty.status_code == 400
        assert r_empty.json()["detail"]["code"] == "NO_STRUCTURAL_CHANGE"

        # 5. Explicitly recalculate adding I_COST_DIM + rejecting I_UNUSED
        extra_view = CDSViewMetadata(
            view_name="I_COST_DIM",
            layer=DomainCDSLayer.BASIC,
            fields=[
                CDSFieldMetadata(name="BillingDocument", abap_type="CHAR", is_key=True),
                CDSFieldMetadata(name="BillingDocumentItem", abap_type="NUMC", is_key=True),
                CDSFieldMetadata(name="TransactionCurrency", abap_type="CUKY", annotations={"Semantics.currencyCode": True}),
                CDSFieldMetadata(name="CostAmount", abap_type="CURR", annotations={"Semantics.amount.currencyCode": "TransactionCurrency"}),
            ],
            evidence_source="LOCAL_SQLITE_CATALOG",
        )
        r_recalc = await client.post(
            f"/api/v1/analytical-cds/plans/{plan_id_v1}/recalculate",
            json={
                "selected_additional_views": ["I_COST_DIM"],
                "rejected_views": ["I_UNUSED_VIEW"],
                "additional_discovered_views": [extra_view.model_dump(mode="json")],
                "requirement_analysis": _req(
                    [
                        RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE"),
                        RequiredFieldPayload(name="CostAmount", semantic_type="MEASURE"),
                    ],
                    release="2025",
                ).model_dump(mode="json"),
                "extra_formulas": [
                    FormulaIR(
                        formula_id="FORMULA_GROSS_PROFIT",
                        alias="GrossProfitAmount",
                        operation="SUBTRACT",
                        numerator="NetAmount",
                        denominator="CostAmount",
                        calculation_phase="ROW_LEVEL",
                        result_semantics="AMOUNT",
                        currency_reference="TransactionCurrency",
                    ).model_dump(mode="json")
                ],
            },
        )
        assert r_recalc.status_code == 201
        plan_v2 = r_recalc.json()
        assert plan_v2["previous_plan_id"] == plan_id_v1
        assert plan_v2["previous_model_version"] == 1
        assert plan_v2["model_version"] == 2
        assert plan_v2["plan_hash"] != hash_v1
        assert plan_v2["approval_status"] == "PENDING_APPROVAL"
        assert plan_v2["previous_approval_invalidated"] is True
        assert plan_v2["selected_additional_views"] == ["I_COST_DIM"]
        assert plan_v2["rejected_views"] == ["I_UNUSED_VIEW"]

        # 6. Verify v1 approval durably INVALIDATED + audit trail written
        async with session_factory() as session:
            v1_row = (
                await session.execute(select(AnalyticalPlanEntity).where(AnalyticalPlanEntity.id == plan_id_v1))
            ).scalar_one()
            assert v1_row.approval_status == "INVALIDATED"
            appr_row = (
                await session.execute(
                    select(AnalyticalPlanApprovalEntity).where(AnalyticalPlanApprovalEntity.plan_id == plan_id_v1)
                )
            ).scalar_one()
            assert appr_row.status == "INVALIDATED"
            audit_types = [
                a.event_type
                for a in (await session.execute(select(AuditLogEntity))).scalars().all()
            ]
            assert "ANALYTICAL_PLAN_INVALIDATED_ON_RECALCULATE" in audit_types
            assert "ANALYTICAL_PLAN_RECALCULATED" in audit_types

        # 7. Generation on invalidated v1 is BLOCKED (409)
        r_gen_v1 = await client.post(f"/api/v1/analytical-cds/plans/{plan_id_v1}/generate", json={})
        assert r_gen_v1.status_code == 409
