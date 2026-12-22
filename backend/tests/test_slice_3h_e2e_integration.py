"""Slice 3H: Offline End-to-End Workflow Integration Test.

Exercises the complete standalone workflow strictly offline using isolated
temporary SQLite databases (``tmp_path``):
  1. Requirement Analysis (``RequirementAnalyzer``)
  2. CDS Metadata Resolution (``GET /api/v1/discovery/view-metadata/{view}``)
  3. Analytical Model Planning (``POST /api/v1/analytical-cds/plan``)
  4. Requirement Coverage & Recommendations (``GET /api/v1/analytical-cds/plans/{id}/coverage``)
  5. Explicit Approval on v1 (``POST /api/v1/analytical-cds/plans/{id}/approve``)
  6. User-Controlled Recalculation (``POST /api/v1/analytical-cds/plans/{id}/recalculate``)
     — verifying ``extra_formulas`` survival, new version/hash, and v1 invalidation
  7. Fresh Approval on v2 (old v1 hash rejected; v1 generation blocked)
  8. Cube & Consumption CDS Generation (``POST /api/v1/analytical-cds/plans/{id}/generate``)
  9. Artifact Retrieval (``GET /api/v1/analytical-cds/plans/{id}/artifacts``)

Zero live SAP connections, zero writes to ``backend/data/sap_cds.db`` or ``platform_data.db``.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.config import Settings
from src.db.base import Base
from src.db.session import get_db
from src.main import app
from src.models.entities import AnalyticalPlanApprovalEntity, AnalyticalPlanEntity
from src.services.analytical_cds_generation import CoverageStatus, FormulaIR, FormulaRegistry
from src.services.requirement_intelligence.config import RequirementIntelligenceConfig
from src.services.requirement_intelligence.models import (
    RequiredFieldPayload,
    RequirementInput,
    SemanticBlueprint,
    SemanticFieldCandidate,
)
from src.services.requirement_intelligence.requirement_analyzer import RequirementAnalyzer


BILLING_DDL = """@AbapCatalog.sqlViewName: 'ISDBILLDOCITM'
@AccessControl.authorizationCheck: #CHECK
@VDM.viewType: #BASIC
@EndUserText.label: 'Billing Document Item'
define view I_BillingDocumentItem
  as select from vbrp
{
  key vbrp.vbeln as BillingDocument,
  key vbrp.posnr as BillingDocumentItem,
      @Semantics.currencyCode: true
      vbrp.waerk as TransactionCurrency,
      @Semantics.amount.currencyCode: 'TransactionCurrency'
      cast( vbrp.netwr as abap.curr(15,2) ) as NetAmount,
      @Semantics.unitOfMeasure: true
      vbrp.vrkme as BillingQuantityUnit,
      @Semantics.quantity.unitOfMeasure: 'BillingQuantityUnit'
      cast( vbrp.fkimg as abap.quan(13,3) ) as BillingQuantity
}
"""

COST_DIM_DDL = """@AbapCatalog.sqlViewName: 'ISDBILLCOST'
@AccessControl.authorizationCheck: #CHECK
@VDM.viewType: #BASIC
@EndUserText.label: 'Billing Document Item Cost'
define view I_BillingItemCost
  as select from vbrp
{
  key vbrp.vbeln as BillingDocument,
  key vbrp.posnr as BillingDocumentItem,
      @Semantics.currencyCode: true
      vbrp.waerk as TransactionCurrency,
      @Semantics.amount.currencyCode: 'TransactionCurrency'
      cast( vbrp.wavwr as abap.curr(15,2) ) as CostAmount
}
"""

CUSTOMER_DIM_DDL = """@AbapCatalog.sqlViewName: 'ISDCUSTDIM'
@AccessControl.authorizationCheck: #CHECK
@VDM.viewType: #BASIC
@Analytics.dataCategory: #DIMENSION
@EndUserText.label: 'Billing Customer Dimension'
define view I_BillingCustDim
  as select from vbrp
{
  key vbrp.vbeln as BillingDocument,
  key vbrp.posnr as BillingDocumentItem,
      vbrp.kunag as Customer
}
"""


def _create_catalog_db(db_path: Path) -> Path:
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
        cur.execute(
            "INSERT INTO cds_views VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("I_BILLINGDOCUMENTITEM", "Billing Document Item", "Sales", "Item", "CDS View", "VF_VDM", "BASIC", "VBRP", BILLING_DDL),
        )
        cur.execute(
            "INSERT INTO cds_views VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("I_BILLINGITEMCOST", "Billing Document Item Cost", "Sales", "Item", "CDS View", "VF_VDM", "BASIC", "VBRP", COST_DIM_DDL),
        )
        cur.execute(
            "INSERT INTO cds_views VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("I_BILLINGCUSTDIM", "Billing Customer Dimension", "Sales", "Item", "CDS View", "VF_VDM", "BASIC", "VBRP", CUSTOMER_DIM_DDL),
        )
        for vname, fld, lbl, dt, is_key in [
            ("I_BILLINGDOCUMENTITEM", "BillingDocument", "Billing Document", "CHAR(10)", 1),
            ("I_BILLINGDOCUMENTITEM", "BillingDocumentItem", "Billing Item", "NUMC(6)", 1),
            ("I_BILLINGDOCUMENTITEM", "TransactionCurrency", "Currency", "CUKY(5)", 0),
            ("I_BILLINGDOCUMENTITEM", "NetAmount", "Net Amount", "CURR(15,2)", 0),
            ("I_BILLINGDOCUMENTITEM", "BillingQuantityUnit", "Unit", "UNIT(3)", 0),
            ("I_BILLINGDOCUMENTITEM", "BillingQuantity", "Quantity", "QUAN(13,3)", 0),
            ("I_BILLINGITEMCOST", "BillingDocument", "Billing Document", "CHAR(10)", 1),
            ("I_BILLINGITEMCOST", "BillingDocumentItem", "Billing Item", "NUMC(6)", 1),
            ("I_BILLINGITEMCOST", "TransactionCurrency", "Currency", "CUKY(5)", 0),
            ("I_BILLINGITEMCOST", "CostAmount", "Cost Amount", "CURR(15,2)", 0),
            ("I_BILLINGCUSTDIM", "BillingDocument", "Billing Document", "CHAR(10)", 1),
            ("I_BILLINGCUSTDIM", "BillingDocumentItem", "Billing Item", "NUMC(6)", 1),
            ("I_BILLINGCUSTDIM", "Customer", "Customer", "CHAR(10)", 0),
        ]:
            cur.execute(
                "INSERT INTO cds_fields VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (vname, fld, lbl, dt, None, None, is_key, "CATALOG", None),
            )
        conn.commit()
    finally:
        conn.close()
    return db_path


@pytest_asyncio.fixture
async def e2e_env(tmp_path: Path):
    app_db = tmp_path / "test_e2e_3h.db"
    catalog_db = _create_catalog_db(tmp_path / "sap_cds.db")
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

    offline_settings = Settings(_env_file=None, SAP_CONNECTOR_ENABLED=False, SAP_CONNECTOR_TYPE="mock")
    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app)
    try:
        with patch("src.services.cds_metadata_resolver.get_cds_db_path", return_value=catalog_db), patch(
            "src.services.cds_metadata_resolver.get_settings", return_value=offline_settings
        ), patch(
            "src.services.analytical_cds_generation.planning.requirement_coverage.get_cds_db_path",
            return_value=catalog_db,
        ):
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                yield client, session_factory, catalog_db
    finally:
        app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


class TestSlice3HEndToEndIntegration:
    @pytest.mark.asyncio
    async def test_complete_e2e_workflow_and_extra_formula_preservation(self, e2e_env, tmp_path: Path) -> None:
        client, session_factory, catalog_db = e2e_env

        # 1. Requirement Analysis (real RequirementAnalyzer, isolated read-only DB)
        ri_cfg = RequirementIntelligenceConfig(
            cds_db_path=catalog_db,
            s4hana_release="2025",
            s4core_release="109",
            sap_connector_enabled=False,
            sap_connector_type="stub",
            sap_live_read_only=True,
            llm_configured=False,
        )
        req_analysis = RequirementAnalyzer(config=ri_cfg).analyze(
            RequirementInput(
                requirement=(
                    "Sales Billing analytics.\n"
                    "Required fields: BillingDocument, BillingDocumentItem, NetAmount, BillingQuantity."
                ),
                business_domains=["Sales"],
            )
        )
        assert {"BillingDocument", "BillingDocumentItem", "NetAmount", "BillingQuantity"}.issubset(
            {f.name for f in req_analysis.required_fields}
        )

        # 2. CDS Metadata Resolution (local DDL source, honest non-live flag)
        r_meta = await client.get("/api/v1/discovery/view-metadata/I_BILLINGDOCUMENTITEM")
        assert r_meta.status_code == 200
        meta_body = r_meta.json()
        assert meta_body["resolution_source"] == "LOCAL_DDL_SOURCE"
        assert meta_body["verified_against_live_adt"] is False
        billing_meta = meta_body["metadata"]

        # 3. Analytical Model Planning with explicit extra_formulas (AvgSellingPrice)
        asp_formula = FormulaIR(
            formula_id="FORMULA_AVG_SELLING_PRICE",
            alias="AvgSellingPrice",
            operation="RATIO",
            numerator="NetAmount",
            denominator="BillingQuantity",
            calculation_phase="POST_AGGREGATION",
            result_semantics="QUANTITY",
            numerator_is_currency=True,
        )
        r_plan = await client.post(
            "/api/v1/analytical-cds/plan",
            json={
                "requirement_analysis": req_analysis.model_dump(mode="json"),
                "discovered_views": [billing_meta],
                "sap_release": "2025",
                "desired_cube_name": "ZI_E2E_3H_CUBE",
                "desired_query_name": "ZC_E2E_3H_Q",
                "extra_formulas": [asp_formula.model_dump(mode="json")],
            },
        )
        assert r_plan.status_code == 201
        v1 = r_plan.json()
        assert v1["model_version"] == 1
        assert v1["evidence_summary"]["all_live_adt_verified"] is False
        assert v1["evidence_summary"]["uses_local_metadata"] is True
        assert any(
            f["alias"] == "AvgSellingPrice"
            for f in v1["analytical_model"]["consumption_query"]["kpi_formulas"]
        )

        # 4. Requirement Coverage (read-only, offloaded via asyncio.to_thread, zero auto-add)
        r_cov = await client.get(f"/api/v1/analytical-cds/plans/{v1['plan_id']}/coverage")
        assert r_cov.status_code == 200
        cov = r_cov.json()
        assert cov["auto_added_views"] == []
        assert cov["user_selection_required"] is True
        assert cov["readiness"]["total_kpis"] >= 1
        asp_cov = next(k for k in cov["kpi_coverage"] if k["kpi_name"] == "AvgSellingPrice")
        assert asp_cov["coverage_status"] == CoverageStatus.COMPLETE.value

        # 5. Approve v1 explicitly
        r_appr_v1 = await client.post(
            f"/api/v1/analytical-cds/plans/{v1['plan_id']}/approve",
            json={
                "action": "APPROVE",
                "expected_hash": v1["plan_hash"],
                "model_version": 1,
                "reviewer": "e2e.reviewer",
            },
        )
        assert r_appr_v1.status_code == 200
        assert r_appr_v1.json()["reviewer_identity_verified"] is False

        # 6. Recalculate adding I_BILLINGCUSTDIM WITHOUT resending extra_formulas
        #    -> AvgSellingPrice MUST survive, v1 MUST be invalidated!
        r_recalc = await client.post(
            f"/api/v1/analytical-cds/plans/{v1['plan_id']}/recalculate",
            json={
                "selected_additional_views": ["I_BILLINGCUSTDIM"],
            },
        )
        assert r_recalc.status_code == 201
        v2 = r_recalc.json()
        assert v2["previous_plan_id"] == v1["plan_id"]
        assert v2["model_version"] == 2
        assert v2["plan_hash"] != v1["plan_hash"]
        assert v2["approval_status"] == "PENDING_APPROVAL"
        assert v2["previous_approval_invalidated"] is True
        # Crucial Slice 3H defect regression assertion: explicit extra_formula survived!
        assert any(
            f["alias"] == "AvgSellingPrice"
            for f in v2["analytical_model"]["consumption_query"]["kpi_formulas"]
        )
        assert any(
            sv["cds_view_name"] == "I_BILLINGCUSTDIM"
            for sv in v2["analytical_model"]["source_views"]
        )

        # Confirm v1 approval is INVALIDATED and v1 generation is BLOCKED
        async with session_factory() as session:
            v1_row = (
                await session.execute(select(AnalyticalPlanEntity).where(AnalyticalPlanEntity.id == v1["plan_id"]))
            ).scalar_one()
            assert v1_row.approval_status == "INVALIDATED"
            appr_v1_row = (
                await session.execute(
                    select(AnalyticalPlanApprovalEntity).where(AnalyticalPlanApprovalEntity.plan_id == v1["plan_id"])
                )
            ).scalar_one()
            assert appr_v1_row.status == "INVALIDATED"

        assert (await client.post(f"/api/v1/analytical-cds/plans/{v1['plan_id']}/generate", json={})).status_code == 409
        assert (await client.post(f"/api/v1/analytical-cds/plans/{v2['plan_id']}/generate", json={})).status_code == 409

        # 7. Old v1 hash rejected for v2; fresh approval on v2 succeeds
        r_bad_appr = await client.post(
            f"/api/v1/analytical-cds/plans/{v2['plan_id']}/approve",
            json={
                "action": "APPROVE",
                "expected_hash": v1["plan_hash"],
                "model_version": 2,
                "reviewer": "e2e.reviewer",
            },
        )
        assert r_bad_appr.status_code == 409

        r_appr_v2 = await client.post(
            f"/api/v1/analytical-cds/plans/{v2['plan_id']}/approve",
            json={
                "action": "APPROVE",
                "expected_hash": v2["plan_hash"],
                "model_version": 2,
                "reviewer": "e2e.reviewer",
            },
        )
        assert r_appr_v2.status_code == 200
        assert r_appr_v2.json()["status"] == "APPROVED"

        # 8. Generate Cube & Consumption CDS on approved v2
        r_gen = await client.post(f"/api/v1/analytical-cds/plans/{v2['plan_id']}/generate", json={})
        assert r_gen.status_code == 200
        gen = r_gen.json()
        assert gen["generation_status"] in ("GENERATED", "GENERATED_WITH_WARNINGS")
        assert gen["validation_status"] == "STATIC_VALIDATION_PASSED"
        assert gen["checks_performed"] == 18
        assert gen["activation_status"] == "NOT_PERFORMED"
        assert gen["sap_adt_syntax_check_performed"] is False
        assert gen["sac_connection_tested"] is False
        assert gen["cube_cds_name"] == "ZI_E2E_3H_CUBE"
        assert gen["consumption_cds_name"] == "ZC_E2E_3H_Q"

        # 9. Retrieve ALL / CUBE / CONSUMPTION artifacts
        r_art_all = await client.get(f"/api/v1/analytical-cds/plans/{v2['plan_id']}/artifacts?layer=ALL")
        assert r_art_all.status_code == 200
        art_all = r_art_all.json()
        assert "define view entity ZI_E2E_3H_CUBE" in art_all["cube_ddl_source"]
        assert "as projection on ZI_E2E_3H_CUBE" in art_all["consumption_ddl_source"]
        assert "AvgSellingPrice" in art_all["consumption_ddl_source"]
        assert art_all["activation_status"] == "NOT_PERFORMED"
        assert art_all["sac_connection_tested"] is False

        r_art_cube = await client.get(f"/api/v1/analytical-cds/plans/{v2['plan_id']}/artifacts?layer=CUBE")
        assert r_art_cube.status_code == 200
        assert r_art_cube.json()["consumption_ddl_source"] is None

        r_art_cons = await client.get(f"/api/v1/analytical-cds/plans/{v2['plan_id']}/artifacts?layer=CONSUMPTION")
        assert r_art_cons.status_code == 200
        assert r_art_cons.json()["cube_ddl_source"] is None

    @pytest.mark.asyncio
    async def test_coverage_excludes_already_selected_view_and_finds_cost_candidate(self, e2e_env) -> None:
        client, _sf, _cat = e2e_env
        r_meta = await client.get("/api/v1/discovery/view-metadata/I_BILLINGDOCUMENTITEM")
        assert r_meta.status_code == 200
        billing_meta = r_meta.json()["metadata"]

        req = {
            "status": "completed",
            "s4hana_release": "2025",
            "domain": "Sales",
            "required_fields": [
                RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE").model_dump(mode="json")
            ],
            "semantic_blueprint": SemanticBlueprint(
                calculated_measures=[
                    SemanticFieldCandidate(name="GrossMargin", semantic_type="MEASURE"),
                    SemanticFieldCandidate(name="AverageOrderValue", semantic_type="MEASURE"),
                    SemanticFieldCandidate(name="MonitorOpenClearedItems", semantic_type="MEASURE"),
                ]
            ).model_dump(mode="json"),
        }
        r_plan = await client.post(
            "/api/v1/analytical-cds/plan",
            json={"requirement_analysis": req, "discovered_views": [billing_meta], "sap_release": "2025"},
        )
        assert r_plan.status_code == 201
        plan_id = r_plan.json()["plan_id"]

        r_cov = await client.get(f"/api/v1/analytical-cds/plans/{plan_id}/coverage")
        assert r_cov.status_code == 200
        cov = r_cov.json()
        rec_names = {r["cds_view_name"] for r in cov["recommended_views"]}
        assert "I_BILLINGITEMCOST" in rec_names
        assert "I_BILLINGDOCUMENTITEM" not in rec_names

        by_kpi = {k["kpi_name"]: k for k in cov["kpi_coverage"]}
        assert by_kpi["GrossMargin"]["coverage_status"] == CoverageStatus.PARTIALLY_COVERED.value
        assert by_kpi["AverageOrderValue"]["formula_id"] == "UNMAPPED_AOV"
        assert by_kpi["MonitorOpenClearedItems"]["formula_id"] == "UNMAPPED"
        assert FormulaRegistry().recommend_for_kpi("AverageOrderValue") is None
