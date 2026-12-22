"""Comprehensive offline integration tests for Slice 3D Analytical CDS API routes.

Uses an isolated per-test SQLite database (``tmp_path``) via FastAPI dependency
override on ``get_db``. Never touches ``platform_data.db``, ``backend/data/sap_cds.db``,
``.env``, live SAP ADT, or SAC.
"""

from __future__ import annotations

from typing import AsyncGenerator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.db.base import Base
from src.db.session import get_db
from src.main import app
from src.models.entities import (
    AnalyticalPlanApprovalEntity,
    AnalyticalPlanEntity,
    AuditLogEntity,
    RequirementEntity,
)
from src.services.analytical_cds_generation import AnalyticalModel, FormulaIR, PlanApprovalService


# ==============================================================================
# Isolated Durable SQLite Test Fixture
# ==============================================================================


@pytest_asyncio.fixture
async def api_env(tmp_path):
    """Yield ``(client, session_factory, db_path)`` backed by an isolated temp SQLite file."""
    db_path = tmp_path / "test_analytical_cds.db"
    db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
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
            yield client, session_factory, db_path
    finally:
        app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


def _billing_view_payload(*, with_cost: bool = True, params: list[dict] | None = None) -> dict:
    fields = [
        {"name": "BillingDocument", "abap_type": "CHAR", "is_key": True},
        {"name": "BillingDocumentItem", "abap_type": "NUMC", "is_key": True},
        {
            "name": "SoldToParty",
            "alias": "Customer",
            "abap_type": "CHAR",
            "annotations": {"ObjectModel.foreignKey.association": "_Customer"},
        },
        {
            "name": "TransactionCurrency",
            "abap_type": "CUKY",
            "annotations": {"Semantics.currencyCode": True},
        },
        {
            "name": "BillingQuantityUnit",
            "abap_type": "UNIT",
            "annotations": {"Semantics.unitOfMeasure": True},
        },
        {
            "name": "NetAmount",
            "abap_type": "CURR",
            "annotations": {"Semantics.amount.currencyCode": "TransactionCurrency"},
        },
        {
            "name": "BillingQuantity",
            "abap_type": "QUAN",
            "annotations": {"Semantics.quantity.unitOfMeasure": "BillingQuantityUnit"},
        },
    ]
    if with_cost:
        fields.append(
            {
                "name": "CostAmount",
                "abap_type": "CURR",
                "annotations": {"Semantics.amount.currencyCode": "TransactionCurrency"},
            }
        )
    return {
        "view_name": "I_BILLINGDOCUMENTITEM",
        "description": "Billing Document Item",
        "layer": "BASIC",
        "source_tables": ["VBRP"],
        "parameters": params or [],
        "fields": fields,
        "associations": [
            {
                "name": "_Customer",
                "target_entity": "I_CUSTOMER",
                "cardinality": "[0..1]",
                "on_condition": "$projection.Customer = _Customer.Customer",
            }
        ],
        "annotations": [{"name": "VDM.viewType", "value": "#BASIC", "scope": "HEADER"}],
        "evidence_source": "LOCAL_TEST_CATALOG",
    }


def _customer_view_payload() -> dict:
    return {
        "view_name": "I_CUSTOMER",
        "description": "Customer Master",
        "layer": "BASIC",
        "source_tables": ["KNA1"],
        "fields": [
            {"name": "Customer", "abap_type": "CHAR", "is_key": True},
            {"name": "CustomerName", "abap_type": "CHAR"},
        ],
        "annotations": [{"name": "Analytics.dataCategory", "value": "#DIMENSION", "scope": "HEADER"}],
        "evidence_source": "LOCAL_TEST_CATALOG",
    }


def _sales_req_analysis(*, release: str = "2025") -> dict:
    return {
        "status": "completed",
        "s4hana_release": release,
        "domain": "Sales",
        "entities": ["BillingDocument", "Customer"],
        "required_fields": [
            {"name": "Customer", "semantic_type": "DIMENSION", "source_requirement_id": "REQ-1"},
            {"name": "CustomerName", "semantic_type": "DIMENSION", "source_requirement_id": "REQ-1"},
            {"name": "NetAmount", "semantic_type": "MEASURE", "source_requirement_id": "REQ-1"},
            {"name": "CostAmount", "semantic_type": "MEASURE", "source_requirement_id": "REQ-1"},
            {"name": "BillingQuantity", "semantic_type": "MEASURE", "source_requirement_id": "REQ-1"},
        ],
    }


def _sales_formulas() -> list[dict]:
    return [
        {
            "formula_id": "FORMULA_GROSS_PROFIT",
            "alias": "GrossProfitAmount",
            "operation": "SUBTRACT",
            "numerator": "NetAmount",
            "denominator": "CostAmount",
            "calculation_phase": "ROW_LEVEL",
            "result_semantics": "AMOUNT",
            "currency_reference": "TransactionCurrency",
        },
        {
            "formula_id": "FORMULA_GROSS_MARGIN_PCT",
            "alias": "GrossMarginPct",
            "operation": "PERCENTAGE",
            "numerator": "GrossProfitAmount",
            "denominator": "NetAmount",
            "calculation_phase": "POST_AGGREGATION",
            "result_semantics": "DIMENSIONLESS",
            "numerator_is_currency": True,
            "denominator_is_currency": True,
        },
    ]


async def _create_sample_plan(
    client: AsyncClient,
    *,
    multi_cds: bool = True,
    with_params: bool = True,
    extra_formulas: list[dict] | None = None,
) -> dict:
    views = [
        _billing_view_payload(
            params=[{"name": "P_DisplayCurrency", "data_type": "vdm_v_display_currency"}] if with_params else []
        )
    ]
    if multi_cds:
        views.append(_customer_view_payload())
    resp = await client.post(
        "/api/v1/analytical-cds/plan",
        json={
            "requirement_analysis": _sales_req_analysis(),
            "discovered_views": views,
            "sap_release": "2025",
            "desired_cube_name": "ZI_API_SALES_CUBE",
            "desired_query_name": "ZC_API_SALES_Q",
            "extra_formulas": _sales_formulas() if extra_formulas is None else extra_formulas,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


# ==============================================================================
# A. Planning Tests
# ==============================================================================


class TestAnalyticalPlanningAPI:
    @pytest.mark.asyncio
    async def test_plan_multi_cds_and_legacy_alias(self, api_env):
        client, _, _ = api_env
        plan = await _create_sample_plan(client, multi_cds=True, with_params=True)
        assert plan["plan_id"].startswith("ap-")
        assert plan["model_version"] == 1
        assert len(plan["plan_hash"]) == 64
        assert plan["approval_status"] == "PENDING_APPROVAL"
        assert plan["requires_human_approval"] is True
        assert plan["analytical_model"]["cube_name"] == "ZI_API_SALES_CUBE"
        assert plan["analytical_model"]["source_views"][0]["parameter_types"] == {
            "P_DisplayCurrency": "vdm_v_display_currency"
        }
        assert len(plan["analytical_model"]["source_views"]) == 2
        assert plan["formula_checks"]
        assert all(fc["compatible"] for fc in plan["formula_checks"])

        # Legacy /api prefix alias exposes the exact same persisted plan
        alias_resp = await client.get(f"/api/analytical-cds/plans/{plan['plan_id']}")
        assert alias_resp.status_code == 200
        assert alias_resp.json()["plan_hash"] == plan["plan_hash"]

    @pytest.mark.asyncio
    async def test_plan_validation_errors(self, api_env):
        client, _, _ = api_env
        # Missing requirement analysis & requirement_id -> 400
        r_no_req = await client.post(
            "/api/v1/analytical-cds/plan",
            json={"discovered_views": [_billing_view_payload()]},
        )
        assert r_no_req.status_code == 400

        # Missing discovery results -> 400
        r_no_views = await client.post(
            "/api/v1/analytical-cds/plan",
            json={"requirement_analysis": _sales_req_analysis(), "discovered_views": []},
        )
        assert r_no_views.status_code == 400

        # Invalid CDSViewMetadata payload -> 422
        r_bad_meta = await client.post(
            "/api/v1/analytical-cds/plan",
            json={
                "requirement_analysis": _sales_req_analysis(),
                "discovered_views": [{"layer": "BASIC"}],  # missing required view_name
            },
        )
        assert r_bad_meta.status_code == 422

        # Nonexistent requirement_id -> 404
        r_missing_rid = await client.post(
            "/api/v1/analytical-cds/plan",
            json={
                "requirement_id": "req-does-not-exist",
                "discovered_views": [_billing_view_payload()],
            },
        )
        assert r_missing_rid.status_code == 404

        # Unsupported SAP release -> 422 BLOCKED
        r_bad_rel = await client.post(
            "/api/v1/analytical-cds/plan",
            json={
                "requirement_analysis": _sales_req_analysis(release="2020"),
                "discovered_views": [_billing_view_payload()],
                "sap_release": "2020",
            },
        )
        assert r_bad_rel.status_code == 422
        assert r_bad_rel.json()["detail"]["code"] == "ANALYTICAL_PLAN_BLOCKED"

    @pytest.mark.asyncio
    async def test_plan_from_persisted_requirement_entity(self, api_env):
        client, session_factory, _ = api_env
        async with session_factory() as session:
            req_ent = RequirementEntity(
                id="req-persisted-01",
                title="Sales Billing",
                description="Track customer revenue",
                business_domain="Sales",
                required_fields=["Customer", "NetAmount"],
            )
            session.add(req_ent)
            await session.commit()

        resp = await client.post(
            "/api/v1/analytical-cds/plan",
            json={
                "requirement_id": "req-persisted-01",
                "discovered_views": [_billing_view_payload(with_cost=False)],
                "sap_release": "2025",
            },
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["requirement_id"] == "req-persisted-01"
        assert body["approval_status"] == "PENDING_APPROVAL"


# ==============================================================================
# B & C. Retrieval & Human Approval API Tests
# ==============================================================================


class TestRetrievalAndApprovalAPI:
    @pytest.mark.asyncio
    async def test_get_plan_existing_and_missing(self, api_env):
        client, _, _ = api_env
        created = await _create_sample_plan(client)
        got = await client.get(f"/api/v1/analytical-cds/plans/{created['plan_id']}")
        assert got.status_code == 200
        body = got.json()
        assert body["plan_id"] == created["plan_id"]
        assert body["plan_hash"] == created["plan_hash"]
        assert body["model_version"] == created["model_version"]
        assert body["analytical_model"] == created["analytical_model"]
        assert body["approval_status"] == "PENDING_APPROVAL"

        missing = await client.get("/api/v1/analytical-cds/plans/ap-missing")
        assert missing.status_code == 404

    @pytest.mark.asyncio
    async def test_approve_plan_preserves_honest_identity_and_blocks_conflicts(self, api_env):
        client, session_factory, _ = api_env
        plan = await _create_sample_plan(client)
        pid = plan["plan_id"]

        # Missing plan -> 404
        r_404 = await client.post(
            "/api/v1/analytical-cds/plans/ap-none/approve",
            json={
                "action": "APPROVE",
                "expected_hash": plan["plan_hash"],
                "model_version": 1,
                "reviewer": "alice.architect",
            },
        )
        assert r_404.status_code == 404

        # Blank reviewer -> 400 (never fabricates reviewer identity)
        r_blank = await client.post(
            f"/api/v1/analytical-cds/plans/{pid}/approve",
            json={
                "action": "APPROVE",
                "expected_hash": plan["plan_hash"],
                "model_version": 1,
                "reviewer": "   ",
            },
        )
        assert r_blank.status_code == 400

        # Stale hash -> 409
        r_stale = await client.post(
            f"/api/v1/analytical-cds/plans/{pid}/approve",
            json={
                "action": "APPROVE",
                "expected_hash": "0" * 64,
                "model_version": 1,
                "reviewer": "alice.architect",
            },
        )
        assert r_stale.status_code == 409

        # Wrong version -> 409
        r_ver = await client.post(
            f"/api/v1/analytical-cds/plans/{pid}/approve",
            json={
                "action": "APPROVE",
                "expected_hash": plan["plan_hash"],
                "model_version": 2,
                "reviewer": "alice.architect",
            },
        )
        assert r_ver.status_code == 409

        # Valid explicit approval -> 200 (identity explicitly flagged unverified)
        r_ok = await client.post(
            f"/api/v1/analytical-cds/plans/{pid}/approve",
            json={
                "action": "APPROVE",
                "expected_hash": plan["plan_hash"],
                "model_version": 1,
                "reviewer": "alice.architect",
                "comment": "Reviewed grain, formulas, and params.",
            },
        )
        assert r_ok.status_code == 200
        appr = r_ok.json()
        assert appr["status"] == "APPROVED"
        assert appr["reviewer"] == "alice.architect"
        assert appr["reviewer_identity_verified"] is False
        assert appr["identity_source"] == "REQUEST_DECLARED_NO_AUTH_MIDDLEWARE"

        # Duplicate approval -> 409
        r_dup = await client.post(
            f"/api/v1/analytical-cds/plans/{pid}/approve",
            json={
                "action": "APPROVE",
                "expected_hash": plan["plan_hash"],
                "model_version": 1,
                "reviewer": "bob.architect",
            },
        )
        assert r_dup.status_code == 409

        # Conflicting rejection after approval -> 409
        r_conf = await client.post(
            f"/api/v1/analytical-cds/plans/{pid}/approve",
            json={
                "action": "REJECT",
                "expected_hash": plan["plan_hash"],
                "model_version": 1,
                "reviewer": "bob.architect",
                "reason": "Changed mind",
            },
        )
        assert r_conf.status_code == 409

        # Immutable audit trail rows recorded
        async with session_factory() as session:
            logs = (await session.execute(select(AuditLogEntity))).scalars().all()
            event_types = {l.event_type for l in logs}
            assert "ANALYTICAL_PLAN_CREATED" in event_types
            assert "ANALYTICAL_PLAN_APPROVED" in event_types

    @pytest.mark.asyncio
    async def test_explicit_rejection_and_invalidated_approval_blocked(self, api_env):
        client, session_factory, _ = api_env
        plan = await _create_sample_plan(client)
        pid = plan["plan_id"]

        # Rejection without mandatory reason -> 400
        r_no_reason = await client.post(
            f"/api/v1/analytical-cds/plans/{pid}/approve",
            json={
                "action": "REJECT",
                "expected_hash": plan["plan_hash"],
                "model_version": 1,
                "reviewer": "alice.architect",
            },
        )
        assert r_no_reason.status_code == 400

        # Valid explicit rejection -> 200
        r_rej = await client.post(
            f"/api/v1/analytical-cds/plans/{pid}/approve",
            json={
                "action": "REJECT",
                "expected_hash": plan["plan_hash"],
                "model_version": 1,
                "reviewer": "alice.architect",
                "reason": "Missing company code dimension.",
            },
        )
        assert r_rej.status_code == 200
        assert r_rej.json()["status"] == "REJECTED"

        # Attempting to generate from rejected plan -> 409 BLOCKED
        r_gen = await client.post(f"/api/v1/analytical-cds/plans/{pid}/generate")
        assert r_gen.status_code == 409
        assert r_gen.json()["detail"]["generation_status"] == "BLOCKED"
        assert r_gen.json()["detail"]["validation_status"] == "NOT_RUN"

        # Attempting to approve an already rejected plan -> 409
        r_re = await client.post(
            f"/api/v1/analytical-cds/plans/{pid}/approve",
            json={
                "action": "APPROVE",
                "expected_hash": plan["plan_hash"],
                "model_version": 1,
                "reviewer": "bob.architect",
            },
        )
        assert r_re.status_code == 409

        # Invalidated plan cannot be approved or generated
        plan2 = await _create_sample_plan(client)
        pid2 = plan2["plan_id"]
        async with session_factory() as session:
            p_ent = await session.get(AnalyticalPlanEntity, pid2)
            p_ent.approval_status = "INVALIDATED"
            await session.commit()
        r_inv_appr = await client.post(
            f"/api/v1/analytical-cds/plans/{pid2}/approve",
            json={
                "action": "APPROVE",
                "expected_hash": plan2["plan_hash"],
                "model_version": 1,
                "reviewer": "alice.architect",
            },
        )
        assert r_inv_appr.status_code == 409


# ==============================================================================
# D, E, F & G. Generation, Artifacts, Persistence Across Restart & Security
# ==============================================================================


class TestGenerationArtifactsPersistenceAndSecurity:
    @pytest.mark.asyncio
    async def test_full_api_lifecycle_and_artifact_retrieval(self, api_env):
        client, _, _ = api_env
        plan = await _create_sample_plan(client)
        pid = plan["plan_id"]

        # Artifacts & result before generation -> 404
        assert (await client.get(f"/api/v1/analytical-cds/plans/{pid}/result")).status_code == 404
        assert (await client.get(f"/api/v1/analytical-cds/plans/{pid}/artifacts")).status_code == 404

        # Unapproved generation -> 409 BLOCKED with honest NOT_RUN validation report
        r_unappr = await client.post(f"/api/v1/analytical-cds/plans/{pid}/generate")
        assert r_unappr.status_code == 409
        unappr_detail = r_unappr.json()["detail"]
        assert unappr_detail["generation_status"] == "BLOCKED"
        assert unappr_detail["validation_status"] == "NOT_RUN"
        assert unappr_detail["checks_performed"] == 0
        assert unappr_detail["activation_status"] == "NOT_PERFORMED"
        assert unappr_detail["sac_connection_tested"] is False

        # Approve plan
        r_appr = await client.post(
            f"/api/v1/analytical-cds/plans/{pid}/approve",
            json={
                "action": "APPROVE",
                "expected_hash": plan["plan_hash"],
                "model_version": 1,
                "reviewer": "lead.architect",
            },
        )
        assert r_appr.status_code == 200

        # Generate Cube + Consumption CDS
        r_gen = await client.post(f"/api/v1/analytical-cds/plans/{pid}/generate")
        assert r_gen.status_code == 200, r_gen.text
        gen = r_gen.json()
        assert gen["generation_status"] in ("GENERATED", "GENERATED_WITH_WARNINGS")
        assert gen["validation_status"] == "STATIC_VALIDATION_PASSED"
        assert gen["validation_valid"] is True
        assert gen["checks_performed"] == 18
        assert gen["cube_success"] is True
        assert gen["consumption_success"] is True
        assert gen["activation_status"] == "NOT_PERFORMED"
        assert gen["sap_adt_syntax_check_performed"] is False
        assert gen["sac_connection_tested"] is False
        assert gen["sac_readiness"]["activation_performed"] is False
        assert gen["sac_readiness"]["sac_connection_tested"] is False

        # GET /result matches generated status
        r_res = await client.get(f"/api/v1/analytical-cds/plans/{pid}/result")
        assert r_res.status_code == 200
        assert r_res.json()["result_id"] == gen["result_id"]

        # GET /artifacts: ALL, CUBE, CONSUMPTION
        r_all = await client.get(f"/api/v1/analytical-cds/plans/{pid}/artifacts?layer=ALL")
        assert r_all.status_code == 200
        all_art = r_all.json()
        assert "( Source.NetAmount - Source.CostAmount ) as GrossProfitAmount" in all_art["cube_ddl_source"]
        assert "ratio_of(" in all_art["consumption_ddl_source"]
        assert "P_DisplayCurrency : vdm_v_display_currency" in all_art["cube_ddl_source"]
        assert all_art["activation_status"] == "NOT_PERFORMED"
        assert all_art["sac_connection_tested"] is False

        r_cube = await client.get(f"/api/v1/analytical-cds/plans/{pid}/artifacts?layer=CUBE")
        assert r_cube.status_code == 200
        assert r_cube.json()["cube_ddl_source"] == all_art["cube_ddl_source"]
        assert r_cube.json()["consumption_ddl_source"] is None

        r_cons = await client.get(f"/api/v1/analytical-cds/plans/{pid}/artifacts?layer=CONSUMPTION")
        assert r_cons.status_code == 200
        assert r_cons.json()["consumption_ddl_source"] == all_art["consumption_ddl_source"]
        assert r_cons.json()["cube_ddl_source"] is None

    @pytest.mark.asyncio
    async def test_modified_stored_model_hash_blocks_and_invalidates_generation(self, api_env):
        client, session_factory, _ = api_env
        plan = await _create_sample_plan(client)
        pid = plan["plan_id"]
        assert (
            await client.post(
                f"/api/v1/analytical-cds/plans/{pid}/approve",
                json={
                    "action": "APPROVE",
                    "expected_hash": plan["plan_hash"],
                    "model_version": 1,
                    "reviewer": "lead.architect",
                },
            )
        ).status_code == 200

        # Tamper stored AnalyticalModel JSON without updating approval hash
        async with session_factory() as session:
            p_ent = await session.get(AnalyticalPlanEntity, pid)
            tampered = dict(p_ent.analytical_model_json)
            tampered["business_objective"] = "Tampered after approval"
            p_ent.analytical_model_json = tampered
            await session.commit()

        r_gen = await client.post(f"/api/v1/analytical-cds/plans/{pid}/generate")
        assert r_gen.status_code == 409
        detail = r_gen.json()["detail"]
        assert detail["generation_status"] == "BLOCKED"
        assert detail["validation_status"] == "NOT_RUN"

        async with session_factory() as session:
            p_ent = await session.get(AnalyticalPlanEntity, pid)
            assert p_ent.approval_status == "INVALIDATED"
            appr_row = (
                await session.execute(
                    select(AnalyticalPlanApprovalEntity).where(AnalyticalPlanApprovalEntity.plan_id == pid)
                )
            ).scalar_one()
            assert appr_row.status == "INVALIDATED"

    @pytest.mark.asyncio
    async def test_formula_failure_and_parameter_mismatch_reported_accurately(self, api_env):
        client, session_factory, _ = api_env

        # 1. Invalid formula (Revenue/Cost as GrossMarginPct) blocks approval with 422
        bad_f_plan = await _create_sample_plan(
            client,
            extra_formulas=[
                {
                    "formula_id": "FORMULA_GROSS_MARGIN_PCT",
                    "alias": "GrossMarginPct",
                    "operation": "PERCENTAGE",
                    "numerator": "NetAmount",
                    "denominator": "CostAmount",
                    "calculation_phase": "POST_AGGREGATION",
                    "result_semantics": "DIMENSIONLESS",
                }
            ],
        )
        r_bad_appr = await client.post(
            f"/api/v1/analytical-cds/plans/{bad_f_plan['plan_id']}/approve",
            json={
                "action": "APPROVE",
                "expected_hash": bad_f_plan["plan_hash"],
                "model_version": 1,
                "reviewer": "lead.architect",
            },
        )
        assert r_bad_appr.status_code == 422

        # 2. Directly approved model hitting formula compilation error during generate -> 422 FAILED
        ok_plan = await _create_sample_plan(client, extra_formulas=[])
        pid_f = ok_plan["plan_id"]
        async with session_factory() as session:
            p_ent = await session.get(AnalyticalPlanEntity, pid_f)
            m = AnalyticalModel.model_validate(p_ent.analytical_model_json)
            m.consumption_query.kpi_formulas.append(
                FormulaIR(
                    formula_id="BAD_UNREGISTERED",
                    alias="BadKpi",
                    operation="PERCENTAGE",
                    numerator="NetAmount",
                    denominator="CostAmount",
                    calculation_phase="POST_AGGREGATION",
                    result_semantics="DIMENSIONLESS",
                )
            )
            new_hash = PlanApprovalService.compute_model_hash(m, model_version=1)
            appr = PlanApprovalService.approve_plan(m, approved_by="lead.architect", expected_hash=new_hash)
            p_ent.analytical_model_json = m.model_dump(mode="json")
            p_ent.plan_hash = new_hash
            p_ent.approval_status = "APPROVED"
            session.add(
                AnalyticalPlanApprovalEntity(
                    id=appr.approval_id,
                    plan_id=pid_f,
                    model_version=1,
                    plan_hash=new_hash,
                    action="APPROVE",
                    status="APPROVED",
                    reviewer="lead.architect",
                    reviewer_identity_verified=False,
                    identity_source="REQUEST_DECLARED_NO_AUTH_MIDDLEWARE",
                    approval_record_json=appr.model_dump(mode="json"),
                )
            )
            await session.commit()

        r_fail_gen = await client.post(f"/api/v1/analytical-cds/plans/{pid_f}/generate")
        assert r_fail_gen.status_code == 422
        fail_detail = r_fail_gen.json()["detail"]
        assert fail_detail["generation_status"] == "FAILED"
        assert fail_detail["validation_status"] == "NOT_RUN"
        assert any("Unregistered formula_id" in e for e in fail_detail["errors"])

        # 3. Parameter mismatch during generate -> 409 BLOCKED
        param_plan = await _create_sample_plan(client, with_params=True, extra_formulas=[])
        pid_p = param_plan["plan_id"]
        async with session_factory() as session:
            p_ent = await session.get(AnalyticalPlanEntity, pid_p)
            m = AnalyticalModel.model_validate(p_ent.analytical_model_json)
            m.source_views[0].parameter_types = {"P_DisplayCurrency": "abap.cuky"}
            new_hash = PlanApprovalService.compute_model_hash(m, model_version=1)
            appr = PlanApprovalService.approve_plan(m, approved_by="lead.architect", expected_hash=new_hash)
            p_ent.analytical_model_json = m.model_dump(mode="json")
            p_ent.plan_hash = new_hash
            p_ent.approval_status = "APPROVED"
            session.add(
                AnalyticalPlanApprovalEntity(
                    id=appr.approval_id,
                    plan_id=pid_p,
                    model_version=1,
                    plan_hash=new_hash,
                    action="APPROVE",
                    status="APPROVED",
                    reviewer="lead.architect",
                    reviewer_identity_verified=False,
                    identity_source="REQUEST_DECLARED_NO_AUTH_MIDDLEWARE",
                    approval_record_json=appr.model_dump(mode="json"),
                )
            )
            await session.commit()

        r_mm_gen = await client.post(f"/api/v1/analytical-cds/plans/{pid_p}/generate")
        assert r_mm_gen.status_code == 409
        mm_detail = r_mm_gen.json()["detail"]
        assert mm_detail["generation_status"] == "BLOCKED"
        assert any("Parameter type mismatch" in e for e in mm_detail["errors"])

    @pytest.mark.asyncio
    async def test_state_survives_simulated_restart(self, tmp_path):
        db_path = tmp_path / "restart_persist.db"
        db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"

        # Boot #1: create plan, approve, generate
        engine1 = create_async_engine(db_url, echo=False, future=True)
        sf1 = async_sessionmaker(bind=engine1, class_=AsyncSession, expire_on_commit=False)
        async with engine1.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async def _db1() -> AsyncGenerator[AsyncSession, None]:
            async with sf1() as s:
                yield s

        app.dependency_overrides[get_db] = _db1
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as c1:
            plan = await _create_sample_plan(c1)
            pid = plan["plan_id"]
            assert (
                await c1.post(
                    f"/api/v1/analytical-cds/plans/{pid}/approve",
                    json={
                        "action": "APPROVE",
                        "expected_hash": plan["plan_hash"],
                        "model_version": 1,
                        "reviewer": "persist.tester",
                    },
                )
            ).status_code == 200
            r_gen = await c1.post(f"/api/v1/analytical-cds/plans/{pid}/generate")
            assert r_gen.status_code == 200
            orig_cube = (await c1.get(f"/api/v1/analytical-cds/plans/{pid}/artifacts?layer=CUBE")).json()["cube_ddl_source"]
        await engine1.dispose()

        # Boot #2: brand new engine & session factory pointing at the same SQLite file
        engine2 = create_async_engine(db_url, echo=False, future=True)
        sf2 = async_sessionmaker(bind=engine2, class_=AsyncSession, expire_on_commit=False)

        async def _db2() -> AsyncGenerator[AsyncSession, None]:
            async with sf2() as s:
                yield s

        app.dependency_overrides[get_db] = _db2
        try:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as c2:
                got_plan = await c2.get(f"/api/v1/analytical-cds/plans/{pid}")
                assert got_plan.status_code == 200
                assert got_plan.json()["plan_hash"] == plan["plan_hash"]
                assert got_plan.json()["approval_status"] == "APPROVED"

                got_art = await c2.get(f"/api/v1/analytical-cds/plans/{pid}/artifacts?layer=ALL")
                assert got_art.status_code == 200
                assert got_art.json()["cube_ddl_source"] == orig_cube
                assert got_art.json()["activation_status"] == "NOT_PERFORMED"
                assert got_art.json()["sac_connection_tested"] is False
        finally:
            app.dependency_overrides.pop(get_db, None)
            await engine2.dispose()
