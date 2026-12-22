"""Durable SQLAlchemy repository for Slice 3D Analytical CDS workflows.

Reuses the existing application database (PostgreSQL or persistent SQLite
fallback via ``src.db.session``) — NEVER touches ``backend/data/sap_cds.db``
and NEVER stores production workflow state in process-local memory.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.entities import (
    AnalyticalGenerationResultEntity,
    AnalyticalPlanApprovalEntity,
    AnalyticalPlanEntity,
    AuditLogEntity,
    RequirementEntity,
)
from src.services.analytical_cds_generation import (
    AnalyticalModel,
    AnalyticalPlanResult,
    CDSGenerationResult,
    PlanApprovalError,
    PlanApprovalRecord,
    PlanApprovalService,
)

# Current application has no authentication middleware; identity is caller-declared and flagged honestly.
IDENTITY_SOURCE_NO_AUTH = "REQUEST_DECLARED_NO_AUTH_MIDDLEWARE"


class AnalyticalWorkflowError(Exception):
    """Domain error mapped cleanly to HTTP 400 / 404 / 409 / 422 in routes."""

    def __init__(self, status_code: int, message: str, *, code: str = "ANALYTICAL_CDS_ERROR", details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.code = code
        self.details = details or {}


class AnalyticalCDSRepository:
    """Transactional repository managing AnalyticalModel plans, approvals, and generation results."""

    @staticmethod
    async def _lock_plan_query(db: AsyncSession, plan_id: str) -> Optional[AnalyticalPlanEntity]:
        stmt = select(AnalyticalPlanEntity).where(AnalyticalPlanEntity.id == plan_id)
        bind = db.get_bind()
        if bind is not None and bind.dialect.name != "sqlite":
            stmt = stmt.with_for_update()
        res = await db.execute(stmt)
        return res.scalar_one_or_none()

    @staticmethod
    async def get_requirement(db: AsyncSession, requirement_id: str) -> Optional[RequirementEntity]:
        res = await db.execute(select(RequirementEntity).where(RequirementEntity.id == requirement_id))
        return res.scalar_one_or_none()

    @staticmethod
    async def create_plan(
        db: AsyncSession,
        plan_result: AnalyticalPlanResult,
        *,
        requirement_id: Optional[str] = None,
        source_metadata: Optional[Dict[str, Any]] = None,
    ) -> AnalyticalPlanEntity:
        if plan_result.analytical_model is None or not plan_result.plan_hash:
            raise AnalyticalWorkflowError(
                422,
                "Planner did not produce an AnalyticalModel to persist.",
                code="PLAN_MODEL_MISSING",
                details={"blocking_reasons": list(plan_result.blocking_reasons)},
            )

        entity = AnalyticalPlanEntity(
            id=plan_result.plan_id,
            model_version=plan_result.model_version,
            plan_hash=plan_result.plan_hash,
            sap_release=plan_result.sap_release,
            cube_name=plan_result.analytical_model.cube_name,
            business_domain=plan_result.analytical_model.business_domain,
            planner_status=plan_result.status,
            approval_status="PENDING_APPROVAL",
            requirement_id=requirement_id,
            analytical_model_json=plan_result.analytical_model.model_dump(mode="json"),
            plan_result_json=plan_result.model_dump(mode="json"),
            source_metadata_json=source_metadata,
            created_by="analytical_cds_api",
        )
        db.add(entity)
        db.add(
            AuditLogEntity(
                event_type="ANALYTICAL_PLAN_CREATED",
                actor="analytical_cds_api",
                details={
                    "plan_id": entity.id,
                    "cube_name": entity.cube_name,
                    "model_version": entity.model_version,
                    "plan_hash": entity.plan_hash,
                    "sap_release": entity.sap_release,
                    "planner_status": entity.planner_status,
                    "approval_status": entity.approval_status,
                    "requirement_id": requirement_id,
                },
                created_by="analytical_cds_api",
            )
        )
        await db.commit()
        await db.refresh(entity)
        return entity

    @classmethod
    async def get_plan_for_update(cls, db: AsyncSession, plan_id: str) -> Optional[AnalyticalPlanEntity]:
        """Retrieve an analytical plan using ``SELECT ... FOR UPDATE`` on non-SQLite dialects.

        Must be used inside the same session/transaction as any subsequent
        approval check, invalidation, or generation-result persistence so
        PostgreSQL serializes concurrent ``/generate``, ``/approve``, and
        ``/recalculate`` requests safely. SQLite preserves normal read behavior.
        """
        return await cls._lock_plan_query(db, plan_id)

    @staticmethod
    async def get_plan(db: AsyncSession, plan_id: str) -> Optional[AnalyticalPlanEntity]:
        res = await db.execute(select(AnalyticalPlanEntity).where(AnalyticalPlanEntity.id == plan_id))
        return res.scalar_one_or_none()

    @staticmethod
    async def get_latest_approval(
        db: AsyncSession,
        plan_id: str,
        *,
        model_version: Optional[int] = None,
    ) -> Optional[AnalyticalPlanApprovalEntity]:
        stmt = select(AnalyticalPlanApprovalEntity).where(AnalyticalPlanApprovalEntity.plan_id == plan_id)
        if model_version is not None:
            stmt = stmt.where(AnalyticalPlanApprovalEntity.model_version == model_version)
        stmt = stmt.order_by(desc(AnalyticalPlanApprovalEntity.decided_at), desc(AnalyticalPlanApprovalEntity.created_at)).limit(1)
        res = await db.execute(stmt)
        return res.scalar_one_or_none()

    @staticmethod
    async def get_latest_generation(db: AsyncSession, plan_id: str) -> Optional[AnalyticalGenerationResultEntity]:
        stmt = (
            select(AnalyticalGenerationResultEntity)
            .where(AnalyticalGenerationResultEntity.plan_id == plan_id)
            .order_by(desc(AnalyticalGenerationResultEntity.created_at))
            .limit(1)
        )
        res = await db.execute(stmt)
        return res.scalar_one_or_none()

    @classmethod
    async def record_approval_decision(
        cls,
        db: AsyncSession,
        *,
        plan_id: str,
        action: str,
        expected_hash: str,
        model_version: int,
        reviewer: str,
        comment: Optional[str] = None,
        reason: Optional[str] = None,
    ) -> AnalyticalPlanApprovalEntity:
        clean_reviewer = (reviewer or "").strip()
        if not clean_reviewer:
            raise AnalyticalWorkflowError(
                400,
                "A non-empty caller-declared reviewer identifier is required; reviewer identity is never fabricated.",
                code="REVIEWER_REQUIRED",
            )
        action_u = (action or "").strip().upper()
        if action_u not in ("APPROVE", "REJECT"):
            raise AnalyticalWorkflowError(400, f"Invalid approval action '{action}'. Expected 'APPROVE' or 'REJECT'.")
        if action_u == "REJECT" and len((reason or "").strip()) < 3:
            raise AnalyticalWorkflowError(
                400,
                "A mandatory rejection reason of at least 3 characters is required when rejecting a plan.",
                code="REJECTION_REASON_REQUIRED",
            )

        plan = await cls._lock_plan_query(db, plan_id)
        if plan is None:
            raise AnalyticalWorkflowError(404, f"Analytical plan '{plan_id}' was not found.", code="PLAN_NOT_FOUND")

        if model_version != plan.model_version:
            raise AnalyticalWorkflowError(
                409,
                f"Model version mismatch: request targets version {model_version}, stored plan is version {plan.model_version}.",
                code="MODEL_VERSION_MISMATCH",
            )

        # Deserialize the exact stored AnalyticalModel and verify live SHA-256 hash
        model = AnalyticalModel.model_validate(plan.analytical_model_json)
        current_hash = PlanApprovalService.compute_model_hash(model, model_version=plan.model_version)

        if current_hash != plan.plan_hash:
            # Stored snapshot diverged from stored hash -> invalidate safely
            plan.approval_status = "INVALIDATED"
            db.add(
                AuditLogEntity(
                    event_type="ANALYTICAL_PLAN_INVALIDATED",
                    actor=clean_reviewer,
                    details={
                        "plan_id": plan.id,
                        "model_version": plan.model_version,
                        "stored_hash": plan.plan_hash,
                        "computed_hash": current_hash,
                    },
                    created_by=clean_reviewer,
                )
            )
            await db.commit()
            raise AnalyticalWorkflowError(
                409,
                "Stored analytical model hash no longer matches computed SHA-256 hash; plan has been invalidated.",
                code="STORED_HASH_MISMATCH",
            )

        if (expected_hash or "").strip() != current_hash:
            raise AnalyticalWorkflowError(
                409,
                "Stale or mismatched plan hash: the analytical model has changed since review. Re-fetch and re-review before deciding.",
                code="STALE_PLAN_HASH",
            )

        latest = await cls.get_latest_approval(db, plan.id, model_version=plan.model_version)
        if latest is not None:
            if latest.status == "INVALIDATED" or plan.approval_status == "INVALIDATED":
                raise AnalyticalWorkflowError(
                    409,
                    "This plan approval has been invalidated and cannot be reused or re-approved. Create a new plan version.",
                    code="APPROVAL_INVALIDATED",
                )
            if latest.status == "APPROVED":
                raise AnalyticalWorkflowError(
                    409,
                    f"Analytical plan '{plan.id}' (v{plan.model_version}) is already APPROVED.",
                    code="DUPLICATE_OR_CONFLICTING_APPROVAL",
                )
            if latest.status == "REJECTED":
                raise AnalyticalWorkflowError(
                    409,
                    f"Analytical plan '{plan.id}' (v{plan.model_version}) has already been REJECTED and cannot be approved or re-rejected.",
                    code="PLAN_ALREADY_REJECTED",
                )
        elif plan.approval_status == "INVALIDATED":
            raise AnalyticalWorkflowError(
                409,
                "This analytical plan is INVALIDATED and cannot be approved.",
                code="APPROVAL_INVALIDATED",
            )

        now = datetime.now(timezone.utc)
        plan_result_dict = plan.plan_result_json or {}
        blocking_reasons: List[str] = list(plan_result_dict.get("blocking_reasons") or [])

        if action_u == "APPROVE":
            try:
                approval_record = PlanApprovalService.approve_plan(
                    model,
                    approved_by=clean_reviewer,
                    expected_hash=expected_hash,
                    model_version=plan.model_version,
                    blocking_reasons=blocking_reasons or None,
                )
            except PlanApprovalError as exc:
                msg = str(exc)
                status_code = 409 if "hash" in msg.lower() else 422
                raise AnalyticalWorkflowError(
                    status_code,
                    msg,
                    code="PLAN_APPROVAL_REJECTED",
                    details={"blocking_reasons": blocking_reasons},
                )

            approval_entity = AnalyticalPlanApprovalEntity(
                id=approval_record.approval_id,
                plan_id=plan.id,
                model_version=plan.model_version,
                plan_hash=approval_record.plan_hash,
                action="APPROVE",
                status="APPROVED",
                reviewer=clean_reviewer,
                reviewer_identity_verified=False,
                identity_source=IDENTITY_SOURCE_NO_AUTH,
                comment=(comment or "").strip() or None,
                reason=None,
                approval_record_json=approval_record.model_dump(mode="json"),
                decided_at=approval_record.approved_at,
                created_by=clean_reviewer,
            )
            plan.approval_status = "APPROVED"
            event_type = "ANALYTICAL_PLAN_APPROVED"
        else:
            approval_entity = AnalyticalPlanApprovalEntity(
                id=f"rej-{uuid.uuid4().hex[:12]}",
                plan_id=plan.id,
                model_version=plan.model_version,
                plan_hash=current_hash,
                action="REJECT",
                status="REJECTED",
                reviewer=clean_reviewer,
                reviewer_identity_verified=False,
                identity_source=IDENTITY_SOURCE_NO_AUTH,
                comment=(comment or "").strip() or None,
                reason=(reason or "").strip(),
                approval_record_json=None,
                decided_at=now,
                created_by=clean_reviewer,
            )
            plan.approval_status = "REJECTED"
            event_type = "ANALYTICAL_PLAN_REJECTED"

        db.add(approval_entity)
        db.add(
            AuditLogEntity(
                event_type=event_type,
                actor=clean_reviewer,
                details={
                    "plan_id": plan.id,
                    "approval_id": approval_entity.id,
                    "model_version": plan.model_version,
                    "plan_hash": approval_entity.plan_hash,
                    "action": action_u,
                    "status": approval_entity.status,
                    "reviewer_identity_verified": False,
                    "identity_source": IDENTITY_SOURCE_NO_AUTH,
                    "reason": approval_entity.reason,
                },
                created_by=clean_reviewer,
            )
        )
        await db.commit()
        await db.refresh(approval_entity)
        return approval_entity

    @staticmethod
    def to_plan_approval_record(
        approval_entity: Optional[AnalyticalPlanApprovalEntity],
    ) -> Optional[PlanApprovalRecord]:
        if approval_entity is None or approval_entity.approval_record_json is None:
            return None
        record = PlanApprovalRecord.model_validate(approval_entity.approval_record_json)
        # Ensure live entity status (e.g., INVALIDATED / REJECTED) always wins over cached JSON
        if approval_entity.status != record.status:
            record = record.model_copy(update={"status": approval_entity.status})
        return record

    @classmethod
    async def create_recalculated_plan(
        cls,
        db: AsyncSession,
        *,
        previous_plan_id: str,
        new_plan_result: AnalyticalPlanResult,
        selected_additional_views: List[str],
        rejected_views: Optional[List[str]] = None,
        source_metadata: Optional[Dict[str, Any]] = None,
    ) -> tuple[AnalyticalPlanEntity, bool]:
        """Persist a new versioned plan after explicit user selection of additional views.

        If the previous plan held an active approval and the model hash or version
        changed, explicitly invalidates the previous approval with an audit entry.
        Returns ``(new_plan_entity, previous_approval_invalidated)``.
        """
        if new_plan_result.analytical_model is None:
            raise AnalyticalWorkflowError(
                422,
                "Recalculation did not produce an AnalyticalModel to persist.",
                code="PLAN_MODEL_MISSING",
                details={"blocking_reasons": list(new_plan_result.blocking_reasons)},
            )

        prev_plan = await cls._lock_plan_query(db, previous_plan_id)
        if prev_plan is None:
            raise AnalyticalWorkflowError(
                404,
                f"Analytical plan '{previous_plan_id}' was not found.",
                code="PLAN_NOT_FOUND",
            )

        new_version = prev_plan.model_version + 1
        new_hash = PlanApprovalService.compute_model_hash(
            new_plan_result.analytical_model,
            model_version=new_version,
        )
        updated_result = new_plan_result.model_copy(
            update={"model_version": new_version, "plan_hash": new_hash}
        )

        # Explicitly invalidate any prior active approval when model version/hash changes
        invalidated_prior = False
        latest_prev_approval = await cls.get_latest_approval(
            db, prev_plan.id, model_version=prev_plan.model_version
        )
        if prev_plan.approval_status == "APPROVED" or (
            latest_prev_approval is not None and latest_prev_approval.status == "APPROVED"
        ):
            if new_hash != prev_plan.plan_hash or new_version != prev_plan.model_version:
                prev_plan.approval_status = "INVALIDATED"
                if latest_prev_approval is not None and latest_prev_approval.status == "APPROVED":
                    latest_prev_approval.status = "INVALIDATED"
                invalidated_prior = True
                db.add(
                    AuditLogEntity(
                        event_type="ANALYTICAL_PLAN_INVALIDATED_ON_RECALCULATE",
                        actor="analytical_cds_api",
                        details={
                            "previous_plan_id": prev_plan.id,
                            "previous_model_version": prev_plan.model_version,
                            "previous_plan_hash": prev_plan.plan_hash,
                            "new_plan_id": updated_result.plan_id,
                            "new_model_version": new_version,
                            "new_plan_hash": new_hash,
                            "selected_additional_views": list(selected_additional_views),
                            "rejected_views": list(rejected_views or []),
                        },
                        created_by="analytical_cds_api",
                    )
                )

        new_entity = AnalyticalPlanEntity(
            id=updated_result.plan_id,
            model_version=new_version,
            plan_hash=new_hash,
            sap_release=updated_result.sap_release,
            cube_name=updated_result.analytical_model.cube_name,
            business_domain=updated_result.analytical_model.business_domain,
            planner_status=updated_result.status,
            approval_status="PENDING_APPROVAL",
            requirement_id=prev_plan.requirement_id,
            analytical_model_json=updated_result.analytical_model.model_dump(mode="json"),
            plan_result_json=updated_result.model_dump(mode="json"),
            source_metadata_json=source_metadata,
            created_by="analytical_cds_api",
        )
        db.add(new_entity)
        db.add(
            AuditLogEntity(
                event_type="ANALYTICAL_PLAN_RECALCULATED",
                actor="analytical_cds_api",
                details={
                    "previous_plan_id": prev_plan.id,
                    "new_plan_id": new_entity.id,
                    "model_version": new_version,
                    "plan_hash": new_hash,
                    "previous_plan_hash": prev_plan.plan_hash,
                    "selected_additional_views": list(selected_additional_views),
                    "rejected_views": list(rejected_views or []),
                    "previous_approval_invalidated": invalidated_prior,
                    "planner_status": new_entity.planner_status,
                },
                created_by="analytical_cds_api",
            )
        )
        await db.commit()
        await db.refresh(new_entity)
        return new_entity, invalidated_prior

    @staticmethod
    async def save_generation_result(
        db: AsyncSession,
        *,
        plan: AnalyticalPlanEntity,
        approval_entity: Optional[AnalyticalPlanApprovalEntity],
        gen_result: CDSGenerationResult,
    ) -> AnalyticalGenerationResultEntity:
        result_entity = AnalyticalGenerationResultEntity(
            id=f"gen-{uuid.uuid4().hex[:12]}",
            plan_id=plan.id,
            approval_id=approval_entity.id if approval_entity else None,
            model_version=gen_result.model_version,
            approved_model_hash=gen_result.approved_model_hash,
            sap_release=gen_result.sap_release,
            generation_status=gen_result.generation_status,
            validation_status=gen_result.validation_status,
            cube_cds_name=gen_result.cube_cds_name,
            consumption_cds_name=gen_result.consumption_cds_name,
            cube_ddl_source=gen_result.cube_ddl_source,
            consumption_ddl_source=gen_result.consumption_ddl_source,
            result_json=gen_result.model_dump(mode="json"),
            activation_status=gen_result.activation_status,
            sac_connection_tested=gen_result.sac_connection_tested,
            created_by="analytical_cds_api",
        )
        db.add(result_entity)
        db.add(
            AuditLogEntity(
                event_type="ANALYTICAL_CDS_GENERATION",
                actor="analytical_cds_api",
                details={
                    "result_id": result_entity.id,
                    "plan_id": plan.id,
                    "approval_id": result_entity.approval_id,
                    "model_version": result_entity.model_version,
                    "approved_model_hash": result_entity.approved_model_hash,
                    "generation_status": result_entity.generation_status,
                    "validation_status": result_entity.validation_status,
                    "cube_cds_name": result_entity.cube_cds_name,
                    "consumption_cds_name": result_entity.consumption_cds_name,
                    "activation_status": "NOT_PERFORMED",
                    "sac_connection_tested": False,
                },
                created_by="analytical_cds_api",
            )
        )
        await db.commit()
        await db.refresh(result_entity)
        return result_entity
