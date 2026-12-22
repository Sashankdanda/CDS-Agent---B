"""Offline regression tests for Slice 3F.4.1: Generation Locking & Recalculation Context Preservation.

Covers all 8 required scenarios strictly offline with isolated ``tmp_path`` SQLite DBs:
1. Generation against an invalidated plan returns 409 BLOCKED (validation NOT_RUN).
2. Generation and recalculation concurrency & PostgreSQL ``SELECT ... FOR UPDATE`` emission.
3. Preservation of ``CLASSIC_ANALYTICAL_QUERY`` across recalculation (v1 -> v2 -> v3).
4. Preservation of ``authorization_check`` (e.g. ``#PRIVILEGED_ONLY``) across recalculation.
5. Preservation of ``discovery_evidence`` across recalculation.
6. Preservation of ``ddic_foreign_keys`` metadata across recalculation.
7. Existing approval invalidation on recalculation & tampered stored-hash detection under lock.
8. Fresh SHA-256 hash, incremented ``model_version``, ``PENDING_APPROVAL``, no auto-approval,
   and old approval rejected on new plan.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import AsyncGenerator
from unittest.mock import AsyncMock, MagicMock, patch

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
from src.sap.models import CDSAnnotationMetadata, CDSFieldMetadata, CDSViewMetadata
from src.services.analytical_cds_repository import AnalyticalCDSRepository
from src.services.requirement_intelligence.models import (
    RequiredFieldPayload,
    RequirementAnalysisResult,
)


@pytest_asyncio.fixture
async def api_env(tmp_path: Path):
    app_db = tmp_path / "test_hardening_3f41.db"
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


def _billing_view() -> CDSViewMetadata:
    return CDSViewMetadata(
        view_name="I_BILLINGDOCUMENTITEM",
        description="Billing Document Item",
        layer=DomainCDSLayer.BASIC,
        source_tables=["VBRP"],
        fields=[
            CDSFieldMetadata(name="BillingDocument", abap_type="CHAR", is_key=True),
            CDSFieldMetadata(name="BillingDocumentItem", abap_type="NUMC", is_key=True),
            CDSFieldMetadata(name="SoldToParty", alias="Customer", abap_type="CHAR"),
            CDSFieldMetadata(
                name="TransactionCurrency",
                abap_type="CUKY",
                annotations={"Semantics.currencyCode": True},
            ),
            CDSFieldMetadata(
                name="NetAmount",
                abap_type="CURR",
                annotations={"Semantics.amount.currencyCode": "TransactionCurrency"},
            ),
        ],
        annotations=[CDSAnnotationMetadata(name="VDM.viewType", value="#BASIC")],
        evidence_source="LOCAL_SQLITE_DDL_SOURCE",
    )


def _customer_dim_view() -> CDSViewMetadata:
    return CDSViewMetadata(
        view_name="I_CUSTOMER_CUSTOM",
        description="Customer Master Dimension",
        layer=DomainCDSLayer.BASIC,
        source_tables=["KNA1"],
        fields=[
            CDSFieldMetadata(name="CustomerKey", abap_type="CHAR", is_key=True),
            CDSFieldMetadata(name="CustomerName", abap_type="CHAR"),
        ],
        annotations=[CDSAnnotationMetadata(name="Analytics.dataCategory", value="#DIMENSION")],
        evidence_source="LOCAL_SQLITE_CATALOG",
    )


def _extra_product_view() -> CDSViewMetadata:
    return CDSViewMetadata(
        view_name="I_PRODUCT_EXTRA",
        description="Product Dimension",
        layer=DomainCDSLayer.BASIC,
        source_tables=["MARA"],
        fields=[
            CDSFieldMetadata(name="BillingDocument", abap_type="CHAR", is_key=True),
            CDSFieldMetadata(name="BillingDocumentItem", abap_type="NUMC", is_key=True),
            CDSFieldMetadata(name="ProductGroup", abap_type="CHAR"),
        ],
        annotations=[CDSAnnotationMetadata(name="Analytics.dataCategory", value="#DIMENSION")],
        evidence_source="LOCAL_SQLITE_CATALOG",
    )


def _req(fields: list[str], release: str = "2023") -> RequirementAnalysisResult:
    return RequirementAnalysisResult(
        status="completed",
        s4hana_release=release,
        domain="Sales",
        entities=["BillingDocument"],
        required_fields=[
            RequiredFieldPayload(
                name=f,
                semantic_type="MEASURE" if "Amount" in f else "DIMENSION",
            )
            for f in fields
        ],
    )


class TestGenerationLockingAndInvalidation:
    @pytest.mark.asyncio
    async def test_1_generation_against_invalidated_plan_blocked(self, api_env) -> None:
        client, session_factory = api_env
        r_plan = await client.post(
            "/api/v1/analytical-cds/plan",
            json={
                "requirement_analysis": _req(["NetAmount"]).model_dump(mode="json"),
                "discovered_views": [_billing_view().model_dump(mode="json")],
                "sap_release": "2023",
            },
        )
        assert r_plan.status_code == 201
        plan_id = r_plan.json()["plan_id"]
        plan_hash = r_plan.json()["plan_hash"]

        # Approve, then simulate invalidated state directly in DB
        r_appr = await client.post(
            f"/api/v1/analytical-cds/plans/{plan_id}/approve",
            json={
                "action": "APPROVE",
                "expected_hash": plan_hash,
                "model_version": 1,
                "reviewer": "audit.user",
            },
        )
        assert r_appr.status_code == 200

        async with session_factory() as session:
            row = (
                await session.execute(select(AnalyticalPlanEntity).where(AnalyticalPlanEntity.id == plan_id))
            ).scalar_one()
            row.approval_status = "INVALIDATED"
            await session.commit()

        r_gen = await client.post(f"/api/v1/analytical-cds/plans/{plan_id}/generate", json={})
        assert r_gen.status_code == 409
        detail = r_gen.json()["detail"]
        assert detail["generation_status"] == "BLOCKED"
        assert detail["validation_status"] == "NOT_RUN"

    @pytest.mark.asyncio
    async def test_tampered_stored_model_hash_detected_under_lock(self, api_env) -> None:
        client, session_factory = api_env
        r_plan = await client.post(
            "/api/v1/analytical-cds/plan",
            json={
                "requirement_analysis": _req(["NetAmount"]).model_dump(mode="json"),
                "discovered_views": [_billing_view().model_dump(mode="json")],
                "sap_release": "2023",
            },
        )
        assert r_plan.status_code == 201
        plan_id = r_plan.json()["plan_id"]
        plan_hash = r_plan.json()["plan_hash"]

        r_appr = await client.post(
            f"/api/v1/analytical-cds/plans/{plan_id}/approve",
            json={
                "action": "APPROVE",
                "expected_hash": plan_hash,
                "model_version": 1,
                "reviewer": "audit.user",
            },
        )
        assert r_appr.status_code == 200

        # Tamper stored JSON without updating plan_hash
        async with session_factory() as session:
            row = (
                await session.execute(select(AnalyticalPlanEntity).where(AnalyticalPlanEntity.id == plan_id))
            ).scalar_one()
            tampered = dict(row.analytical_model_json)
            tampered["business_objective"] = "TAMPERED_OBJECTIVE"
            row.analytical_model_json = tampered
            await session.commit()

        r_gen = await client.post(f"/api/v1/analytical-cds/plans/{plan_id}/generate", json={})
        assert r_gen.status_code == 409
        assert r_gen.json()["detail"]["generation_status"] == "BLOCKED"

        async with session_factory() as session:
            row = (
                await session.execute(select(AnalyticalPlanEntity).where(AnalyticalPlanEntity.id == plan_id))
            ).scalar_one()
            assert row.approval_status == "INVALIDATED"
            appr = (
                await session.execute(
                    select(AnalyticalPlanApprovalEntity).where(AnalyticalPlanApprovalEntity.plan_id == plan_id)
                )
            ).scalar_one()
            assert appr.status == "INVALIDATED"
            audits = (
                await session.execute(
                    select(AuditLogEntity).where(AuditLogEntity.event_type == "ANALYTICAL_PLAN_INVALIDATED")
                )
            ).scalars().all()
            assert len(audits) >= 1

    @pytest.mark.asyncio
    async def test_2a_postgresql_dialect_emits_select_for_update(self) -> None:
        captured_statements = []

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None

        mock_bind = MagicMock()
        mock_bind.dialect.name = "postgresql"

        mock_db = MagicMock()
        mock_db.get_bind.return_value = mock_bind

        async def _fake_execute(stmt):
            captured_statements.append(stmt)
            return mock_result

        mock_db.execute = AsyncMock(side_effect=_fake_execute)

        await AnalyticalCDSRepository.get_plan_for_update(mock_db, "ap-pg-lock-test")
        assert len(captured_statements) == 1
        assert captured_statements[0]._for_update_arg is not None

    @pytest.mark.asyncio
    async def test_2b_concurrent_generate_and_recalculate_safe_and_locked(self, api_env) -> None:
        client, session_factory = api_env
        r_plan = await client.post(
            "/api/v1/analytical-cds/plan",
            json={
                "requirement_analysis": _req(["NetAmount"]).model_dump(mode="json"),
                "discovered_views": [_billing_view().model_dump(mode="json")],
                "sap_release": "2023",
            },
        )
        assert r_plan.status_code == 201
        plan_id = r_plan.json()["plan_id"]
        plan_hash = r_plan.json()["plan_hash"]

        r_appr = await client.post(
            f"/api/v1/analytical-cds/plans/{plan_id}/approve",
            json={
                "action": "APPROVE",
                "expected_hash": plan_hash,
                "model_version": 1,
                "reviewer": "race.tester",
            },
        )
        assert r_appr.status_code == 200

        # Run /generate and /recalculate concurrently; assert get_plan_for_update is called
        orig_lock = AnalyticalCDSRepository.get_plan_for_update
        lock_calls: list[str] = []

        async def _spy_lock(db, pid):
            lock_calls.append(pid)
            return await orig_lock(db, pid)

        with patch.object(AnalyticalCDSRepository, "get_plan_for_update", side_effect=_spy_lock):
            r_gen, r_recalc = await asyncio.gather(
                client.post(f"/api/v1/analytical-cds/plans/{plan_id}/generate", json={}),
                client.post(
                    f"/api/v1/analytical-cds/plans/{plan_id}/recalculate",
                    json={
                        "selected_additional_views": ["I_PRODUCT_EXTRA"],
                        "additional_discovered_views": [_extra_product_view().model_dump(mode="json")],
                    },
                ),
            )

        assert plan_id in lock_calls
        assert r_recalc.status_code == 201
        assert r_recalc.json()["previous_approval_invalidated"] is True
        assert r_gen.status_code in (200, 409)

        # After recalculation invalidated v1, any subsequent generate on v1 MUST be blocked (409)
        r_gen_after = await client.post(f"/api/v1/analytical-cds/plans/{plan_id}/generate", json={})
        assert r_gen_after.status_code == 409
        assert r_gen_after.json()["detail"]["generation_status"] == "BLOCKED"


class TestRecalculationContextAndApprovalSafety:
    @pytest.mark.asyncio
    async def test_3_4_5_6_7_8_recalculate_preserves_full_context_and_safety(self, api_env) -> None:
        client, session_factory = api_env
        fk_meta = [
            {
                "source_view": "I_BILLINGDOCUMENTITEM",
                "target_view": "I_CUSTOMER_CUSTOM",
                "source_fields": ["SoldToParty"],
                "target_fields": ["CustomerKey"],
            }
        ]
        ev_meta = {
            "I_BILLINGDOCUMENTITEM": ["Exact VBRP match", "Score verified offline"],
            "I_CUSTOMER_CUSTOM": ["Explicit DDIC FK target"],
        }

        # Create v1 with CLASSIC_ANALYTICAL_QUERY, #PRIVILEGED_ONLY, discovery_evidence, and DDIC FK
        r_v1 = await client.post(
            "/api/v1/analytical-cds/plan",
            json={
                "requirement_analysis": _req(["NetAmount", "Customer", "CustomerName"], release="2023").model_dump(mode="json"),
                "discovered_views": [
                    _billing_view().model_dump(mode="json"),
                    _customer_dim_view().model_dump(mode="json"),
                ],
                "sap_release": "2023",
                "desired_cube_name": "ZI_CTX_CUBE",
                "desired_query_name": "ZC_CTX_CLASSIC_Q",
                "query_type": "CLASSIC_ANALYTICAL_QUERY",
                "authorization_check": "#PRIVILEGED_ONLY",
                "discovery_scores": {"I_BILLINGDOCUMENTITEM": 95.0, "I_CUSTOMER_CUSTOM": 80.0},
                "discovery_evidence": ev_meta,
                "ddic_foreign_keys": fk_meta,
            },
        )
        assert r_v1.status_code == 201
        v1 = r_v1.json()
        assert v1["analytical_model"]["consumption_query"]["query_type"] == "CLASSIC_ANALYTICAL_QUERY"
        assert v1["analytical_model"]["consumption_query"]["query_name"] == "ZC_CTX_CLASSIC_Q"
        assert v1["analytical_model"]["authorization_check"] == "#PRIVILEGED_ONLY"
        assert any(
            r["source_view"] == "I_BILLINGDOCUMENTITEM" and r["target_view"] == "I_CUSTOMER_CUSTOM"
            for r in v1["relationship_report"]["relationships"]
        )

        # Approve v1
        r_appr = await client.post(
            f"/api/v1/analytical-cds/plans/{v1['plan_id']}/approve",
            json={
                "action": "APPROVE",
                "expected_hash": v1["plan_hash"],
                "model_version": 1,
                "reviewer": "ctx.approver",
            },
        )
        assert r_appr.status_code == 200

        # Recalculate v1 -> v2 adding I_PRODUCT_EXTRA
        r_v2 = await client.post(
            f"/api/v1/analytical-cds/plans/{v1['plan_id']}/recalculate",
            json={
                "selected_additional_views": ["I_PRODUCT_EXTRA"],
                "additional_discovered_views": [_extra_product_view().model_dump(mode="json")],
            },
        )
        assert r_v2.status_code == 201
        v2 = r_v2.json()

        # 3. CLASSIC_ANALYTICAL_QUERY preserved (never silently replaced with TRANSIENT)
        assert v2["analytical_model"]["consumption_query"]["query_type"] == "CLASSIC_ANALYTICAL_QUERY"
        assert v2["analytical_model"]["consumption_query"]["query_name"] == "ZC_CTX_CLASSIC_Q"
        # 4. authorization_check preserved
        assert v2["analytical_model"]["authorization_check"] == "#PRIVILEGED_ONLY"
        # 5. discovery_evidence preserved
        src_ev_by_name = {
            sv["view_name"]: sv["discovery_evidence"]
            for sv in v2["adapter_bundle"]["source_views"]
        }
        assert src_ev_by_name["I_BILLINGDOCUMENTITEM"] == ["Exact VBRP match", "Score verified offline"]
        assert src_ev_by_name["I_CUSTOMER_CUSTOM"] == ["Explicit DDIC FK target"]
        # 6. DDIC foreign-key metadata preserved & active in relationship discovery
        assert any(
            r["source_view"] == "I_BILLINGDOCUMENTITEM"
            and r["target_view"] == "I_CUSTOMER_CUSTOM"
            and any("DDIC foreign-key" in e for e in r.get("evidence", []))
            for r in v2["relationship_report"]["relationships"]
        )
        # 7 & 8. Version incremented, fresh hash, PENDING_APPROVAL, prior approval invalidated
        assert v2["model_version"] == 2
        assert v2["plan_hash"] != v1["plan_hash"]
        assert v2["approval_status"] == "PENDING_APPROVAL"
        assert v2["previous_approval_invalidated"] is True
        assert v2["sap_release"] == "2023"
        assert v2["analytical_model"]["cube_name"] == "ZI_CTX_CUBE"

        # Old v1 hash CANNOT approve v2
        r_old_hash = await client.post(
            f"/api/v1/analytical-cds/plans/{v2['plan_id']}/approve",
            json={
                "action": "APPROVE",
                "expected_hash": v1["plan_hash"],
                "model_version": 2,
                "reviewer": "ctx.approver",
            },
        )
        assert r_old_hash.status_code == 409
        assert r_old_hash.json()["detail"]["code"] == "STALE_PLAN_HASH"

        # Old v1 approval record cannot generate v2 or invalidated v1
        assert (await client.post(f"/api/v1/analytical-cds/plans/{v2['plan_id']}/generate", json={})).status_code == 409
        assert (await client.post(f"/api/v1/analytical-cds/plans/{v1['plan_id']}/generate", json={})).status_code == 409

        # Confirm persisted source_metadata_json retains context for future v2 -> v3 recalculations
        async with session_factory() as session:
            v2_row = (
                await session.execute(select(AnalyticalPlanEntity).where(AnalyticalPlanEntity.id == v2["plan_id"]))
            ).scalar_one()
            sm = v2_row.source_metadata_json
            assert sm["query_type"] == "CLASSIC_ANALYTICAL_QUERY"
            assert sm["authorization_check"] == "#PRIVILEGED_ONLY"
            assert sm["discovery_evidence"] == ev_meta
            assert sm["ddic_foreign_keys"] == fk_meta
