"""Slice 3D: Analytical CDS Planning, Approval, Generation & Artifact API Routes.

Thin orchestration layer delegating ALL planning, approval verification, Cube /
Consumption generation, and static validation to existing services in
``src.services.analytical_cds_generation`` and persisting state durably via
``AnalyticalCDSRepository`` (existing application DB — never ``sap_cds.db``).

Zero live SAP writes, zero automatic activation, zero fabricated reviewer identity.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import get_settings
from src.db.session import get_db
from src.logging_config import logger
from src.sap.models import CDSViewMetadata
from src.services.analytical_cds_generation import (
    AnalyticalModel,
    AnalyticalModelPlanner,
    AnalyticalPlanResult,
    CDSGenerationOrchestrator,
    CDSGenerationResult,
    FormulaIR,
    FormulaPlacementEntry,
    GeneratedCDSArtifact,
    ParameterPropagationEntry,
    PlanApprovalService,
    RequirementCoverageReport,
    RequirementCoverageService,
    SACReadinessReport,
)
from src.services.cds_metadata_resolver import (
    CDSMetadataResolutionError,
    resolve_view_metadata,
)
from src.models.entities import AuditLogEntity
from src.services.analytical_cds_repository import (
    IDENTITY_SOURCE_NO_AUTH,
    AnalyticalCDSRepository,
    AnalyticalWorkflowError,
)
from src.services.requirement_intelligence.models import (
    DiscoveryFieldType,
    MetadataVerificationStatus,
    RequiredFieldPayload,
    RequirementAnalysisResult,
)

router = APIRouter(prefix="/analytical-cds", tags=["Analytical CDS Generation"])

planner_svc = AnalyticalModelPlanner()
coverage_svc = RequirementCoverageService()
generation_orchestrator = CDSGenerationOrchestrator()


# ==============================================================================
# Request & Response Contracts
# ==============================================================================


class AnalyticalPlanRequest(BaseModel):
    """Input payload creating a durable AnalyticalModel plan from existing upstream outputs."""

    requirement_id: Optional[str] = Field(
        default=None,
        description="Optional ID of a persisted RequirementEntity row in the application DB.",
    )
    requirement_analysis: Optional[RequirementAnalysisResult] = Field(
        default=None,
        description="RequirementAnalysisResult produced by /requirements/analyze or /requirements/import-excel.",
    )
    discovered_views: List[CDSViewMetadata] = Field(
        default_factory=list,
        description="Discovered CDSViewMetadata objects returned by the standalone CDS discovery engine.",
    )
    sap_release: Optional[str] = Field(default=None, description="Target S/4HANA release ('2023' or '2025').")
    desired_cube_name: Optional[str] = None
    desired_query_name: Optional[str] = None
    query_type: Literal["TRANSIENT_ANALYTICAL_QUERY", "CLASSIC_ANALYTICAL_QUERY"] = "TRANSIENT_ANALYTICAL_QUERY"
    discovery_scores: Optional[Dict[str, float]] = None
    discovery_evidence: Optional[Dict[str, List[str]]] = None
    ddic_foreign_keys: Optional[List[Dict[str, Any]]] = None
    extra_formulas: Optional[List[FormulaIR]] = None
    authorization_check: Literal["#CHECK", "#NOT_REQUIRED", "#PRIVILEGED_ONLY"] = "#CHECK"


class ApprovalSummary(BaseModel):
    approval_id: str
    model_version: int
    plan_hash: str
    action: str
    status: str
    reviewer: str
    reviewer_identity_verified: bool
    identity_source: str
    comment: Optional[str] = None
    reason: Optional[str] = None
    decided_at: datetime


class AnalyticalPlanResponse(BaseModel):
    """Structured response for POST /plan and GET /plans/{plan_id}."""

    plan_id: str
    model_version: int
    plan_hash: str
    sap_release: str
    planner_status: str
    approval_status: str
    requires_human_approval: bool = True
    requirement_id: Optional[str] = None
    analytical_model: AnalyticalModel
    model_validation: Optional[Dict[str, Any]] = None
    adapter_bundle: Optional[Dict[str, Any]] = None
    field_classifications: List[Dict[str, Any]] = Field(default_factory=list)
    relationship_report: Dict[str, Any] = Field(default_factory=dict)
    association_closure: Dict[str, Any] = Field(default_factory=dict)
    grain_report: Dict[str, Any] = Field(default_factory=dict)
    formula_checks: List[Dict[str, Any]] = Field(default_factory=list)
    parameter_errors: List[str] = Field(default_factory=list)
    unresolved_fields: List[Dict[str, Any]] = Field(default_factory=list)
    blocking_reasons: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    evidence_summary: Dict[str, Any] = Field(default_factory=dict)
    latest_approval: Optional[ApprovalSummary] = None
    created_at: Optional[datetime] = None


class AnalyticalPlanApprovalRequest(BaseModel):
    action: Literal["APPROVE", "REJECT"]
    expected_hash: str = Field(..., min_length=1, description="Exact SHA-256 plan_hash reviewed by the human approver.")
    model_version: int = Field(default=1, ge=1)
    reviewer: str = Field(
        ...,
        min_length=1,
        description="Caller-declared reviewer identifier (no auth middleware exists; never fabricated or verified).",
    )
    comment: Optional[str] = None
    reason: Optional[str] = Field(default=None, description="Mandatory when action='REJECT'.")


class AnalyticalPlanApprovalResponse(BaseModel):
    approval_id: str
    plan_id: str
    model_version: int
    plan_hash: str
    action: str
    status: str
    reviewer: str
    reviewer_identity_verified: bool = False
    identity_source: str = IDENTITY_SOURCE_NO_AUTH
    identity_notice: str = (
        "Application does not currently enforce authenticated user middleware; "
        "reviewer identity is recorded as caller-declared and unverified."
    )
    comment: Optional[str] = None
    reason: Optional[str] = None
    decided_at: datetime


class AnalyticalGenerateRequest(BaseModel):
    existing_sql_view_names: Optional[List[str]] = None
    check_catalog_sql_names: bool = False


class AnalyticalGenerationResultResponse(BaseModel):
    result_id: str
    plan_id: str
    approval_id: Optional[str] = None
    model_version: int
    approved_model_hash: str
    sap_release: str
    generation_status: str
    cube_success: Optional[bool] = None
    consumption_success: Optional[bool] = None
    validation_status: str
    validation_valid: bool = False
    checks_performed: int = 0
    validation_errors: List[str] = Field(default_factory=list)
    validation_warnings: List[str] = Field(default_factory=list)
    formula_placement_report: List[FormulaPlacementEntry] = Field(default_factory=list)
    parameter_propagation_report: List[ParameterPropagationEntry] = Field(default_factory=list)
    sac_readiness: SACReadinessReport
    activation_status: str = "NOT_PERFORMED"
    sap_adt_syntax_check_performed: bool = False
    sac_connection_tested: bool = False
    cube_cds_name: str = ""
    consumption_cds_name: str = ""
    warnings: List[str] = Field(default_factory=list)
    errors: List[str] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)
    created_at: Optional[datetime] = None


class AnalyticalArtifactsResponse(BaseModel):
    result_id: str
    plan_id: str
    model_version: int
    approved_model_hash: str
    sap_release: str
    generation_status: str
    validation_status: str
    requested_layer: str = "ALL"
    cube_cds_name: Optional[str] = None
    cube_ddl_source: Optional[str] = None
    cube_artifact: Optional[GeneratedCDSArtifact] = None
    consumption_cds_name: Optional[str] = None
    consumption_ddl_source: Optional[str] = None
    consumption_artifact: Optional[GeneratedCDSArtifact] = None
    formula_placement_report: List[FormulaPlacementEntry] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    activation_status: str = "NOT_PERFORMED"
    sap_adt_syntax_check_performed: bool = False
    sac_connection_tested: bool = False


# ==============================================================================
# Serialization Helpers (Zero Business Logic)
# ==============================================================================


def _approval_summary(entity: Any) -> Optional[ApprovalSummary]:
    if entity is None:
        return None
    return ApprovalSummary(
        approval_id=entity.id,
        model_version=entity.model_version,
        plan_hash=entity.plan_hash,
        action=entity.action,
        status=entity.status,
        reviewer=entity.reviewer,
        reviewer_identity_verified=bool(entity.reviewer_identity_verified),
        identity_source=entity.identity_source,
        comment=entity.comment,
        reason=entity.reason,
        decided_at=entity.decided_at,
    )


def _plan_response(plan_entity: Any, latest_approval: Any = None) -> AnalyticalPlanResponse:
    pr = plan_entity.plan_result_json or {}
    model = AnalyticalModel.model_validate(plan_entity.analytical_model_json)
    return AnalyticalPlanResponse(
        plan_id=plan_entity.id,
        model_version=plan_entity.model_version,
        plan_hash=plan_entity.plan_hash,
        sap_release=plan_entity.sap_release,
        planner_status=plan_entity.planner_status,
        approval_status=plan_entity.approval_status,
        requires_human_approval=bool(pr.get("requires_human_approval", True)),
        requirement_id=plan_entity.requirement_id,
        analytical_model=model,
        model_validation=pr.get("model_validation"),
        adapter_bundle=pr.get("adapter_bundle"),
        field_classifications=list(pr.get("field_classifications") or []),
        relationship_report=dict(pr.get("relationship_report") or {}),
        association_closure=dict(pr.get("association_closure") or {}),
        grain_report=dict(pr.get("grain_report") or {}),
        formula_checks=list(pr.get("formula_checks") or []),
        parameter_errors=list(pr.get("parameter_errors") or []),
        unresolved_fields=list(pr.get("unresolved_fields") or []),
        blocking_reasons=list(pr.get("blocking_reasons") or []),
        warnings=list(pr.get("warnings") or []),
        evidence_summary=dict(pr.get("evidence_summary") or {}),
        latest_approval=_approval_summary(latest_approval),
        created_at=plan_entity.created_at,
    )


def _result_response(result_entity: Any) -> AnalyticalGenerationResultResponse:
    raw = CDSGenerationResult.model_validate(result_entity.result_json)
    return AnalyticalGenerationResultResponse(
        result_id=result_entity.id,
        plan_id=result_entity.plan_id,
        approval_id=result_entity.approval_id,
        model_version=raw.model_version,
        approved_model_hash=raw.approved_model_hash,
        sap_release=raw.sap_release,
        generation_status=raw.generation_status,
        cube_success=raw.cube.success if raw.cube is not None else None,
        consumption_success=raw.consumption.success if raw.consumption is not None else None,
        validation_status=raw.validation_status,
        validation_valid=raw.validation.valid,
        checks_performed=raw.validation.checks_performed,
        validation_errors=list(raw.validation.errors),
        validation_warnings=list(raw.validation.warnings),
        formula_placement_report=list(raw.formula_placement_report),
        parameter_propagation_report=list(raw.parameter_propagation_report),
        sac_readiness=raw.sac_readiness,
        activation_status=raw.activation_status,
        sap_adt_syntax_check_performed=raw.validation.sap_adt_syntax_check_performed,
        sac_connection_tested=raw.sac_connection_tested,
        cube_cds_name=raw.cube_cds_name,
        consumption_cds_name=raw.consumption_cds_name,
        warnings=list(raw.warnings),
        errors=list(raw.errors),
        metadata=dict(raw.metadata),
        created_at=result_entity.created_at,
    )


def _build_requirement_analysis_from_entity(req_entity: Any, sap_release: str) -> RequirementAnalysisResult:
    """Adapt a persisted ``RequirementEntity`` row without fabricating technical verification."""
    req_fields: List[RequiredFieldPayload] = []
    for item in req_entity.required_fields or []:
        if isinstance(item, dict) and str(item.get("name") or "").strip():
            req_fields.append(
                RequiredFieldPayload(
                    name=str(item["name"]).strip(),
                    variants=list(item.get("variants") or [str(item["name"]).strip()]),
                    field_type=DiscoveryFieldType.DIRECT,
                    semantic_type=item.get("semantic_type"),
                    verification_status=MetadataVerificationStatus.REQUIRES_VALIDATION,
                    source_requirement_id=req_entity.id,
                )
            )
        elif isinstance(item, str) and item.strip():
            req_fields.append(
                RequiredFieldPayload(
                    name=item.strip(),
                    variants=[item.strip()],
                    field_type=DiscoveryFieldType.DIRECT,
                    verification_status=MetadataVerificationStatus.REQUIRES_VALIDATION,
                    source_requirement_id=req_entity.id,
                )
            )
    return RequirementAnalysisResult(
        status="partial",
        s4hana_release=sap_release,
        domain=req_entity.business_domain or "",
        entities=[str(e) for e in (req_entity.required_entities or []) if str(e).strip()],
        required_fields=req_fields,
        warnings=["RequirementAnalysisResult adapted from persisted RequirementEntity; run /requirements/analyze for full semantic analysis."],
    )


def _raise_workflow_error(exc: AnalyticalWorkflowError) -> None:
    raise HTTPException(
        status_code=exc.status_code,
        detail={
            "code": exc.code,
            "message": exc.message,
            **({"details": exc.details} if exc.details else {}),
        },
    )


# ==============================================================================
# Endpoints
# ==============================================================================


@router.post(
    "/plan",
    response_model=AnalyticalPlanResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create and persist an AnalyticalModel plan from requirement analysis and discovered CDS metadata",
)
async def create_analytical_plan(
    payload: AnalyticalPlanRequest,
    db: AsyncSession = Depends(get_db),
):
    if not payload.discovered_views:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "MISSING_DISCOVERY_RESULTS",
                "message": "At least one discovered CDSViewMetadata object is required in discovered_views.",
            },
        )
    if payload.requirement_analysis is None and not (payload.requirement_id or "").strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "MISSING_REQUIREMENT_ANALYSIS",
                "message": "Provide either requirement_analysis or a valid persisted requirement_id.",
            },
        )

    eff_release = (payload.sap_release or get_settings().SAP_S4HANA_RELEASE or "2023").strip()
    req_analysis = payload.requirement_analysis
    linked_req_id = (payload.requirement_id or "").strip() or None

    if linked_req_id is not None:
        req_entity = await AnalyticalCDSRepository.get_requirement(db, linked_req_id)
        if req_entity is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "code": "REQUIREMENT_NOT_FOUND",
                    "message": f"Requirement '{linked_req_id}' was not found.",
                },
            )
        if req_analysis is None:
            req_analysis = _build_requirement_analysis_from_entity(req_entity, eff_release)

    assert req_analysis is not None
    plan_result = planner_svc.plan(
        req_analysis,
        payload.discovered_views,
        sap_release=eff_release,
        desired_cube_name=payload.desired_cube_name,
        desired_query_name=payload.desired_query_name,
        query_type=payload.query_type,
        discovery_scores=payload.discovery_scores,
        discovery_evidence=payload.discovery_evidence,
        ddic_foreign_keys=payload.ddic_foreign_keys,
        extra_formulas=payload.extra_formulas,
        authorization_check=payload.authorization_check,
    )

    if plan_result.status == "BLOCKED" or plan_result.analytical_model is None or not plan_result.plan_hash:
        raise HTTPException(
            status_code=getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422),
            detail={
                "code": "ANALYTICAL_PLAN_BLOCKED",
                "message": "Analytical model planning was blocked.",
                "blocking_reasons": list(plan_result.blocking_reasons),
                "warnings": list(plan_result.warnings),
                "sap_release": plan_result.sap_release,
            },
        )

    source_meta = {
        "view_names": [v.view_name for v in payload.discovered_views],
        "discovery_scores": payload.discovery_scores or {},
        "discovery_evidence": payload.discovery_evidence or {},
        "ddic_foreign_keys": payload.ddic_foreign_keys or [],
        "extra_formulas": [f.model_dump(mode="json") for f in (payload.extra_formulas or [])],
        "query_type": payload.query_type,
        "authorization_check": payload.authorization_check,
        "desired_query_name": payload.desired_query_name,
        "source_count": len(payload.discovered_views),
        "requirement_analysis": req_analysis.model_dump(mode="json"),
        "discovered_views": [v.model_dump(mode="json") for v in payload.discovered_views],
    }
    try:
        plan_entity = await AnalyticalCDSRepository.create_plan(
            db,
            plan_result,
            requirement_id=linked_req_id,
            source_metadata=source_meta,
        )
    except AnalyticalWorkflowError as exc:
        _raise_workflow_error(exc)

    logger.info(
        f"[AnalyticalCDS] Created plan {plan_entity.id} (cube={plan_entity.cube_name}, "
        f"release={plan_entity.sap_release}, status={plan_entity.planner_status})"
    )
    return _plan_response(plan_entity)


@router.get(
    "/plans/{plan_id}",
    response_model=AnalyticalPlanResponse,
    summary="Retrieve a persisted AnalyticalModel plan with hash, findings, and approval status",
)
async def get_analytical_plan(plan_id: str, db: AsyncSession = Depends(get_db)):
    plan_entity = await AnalyticalCDSRepository.get_plan(db, plan_id)
    if plan_entity is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "PLAN_NOT_FOUND", "message": f"Analytical plan '{plan_id}' was not found."},
        )
    latest_approval = await AnalyticalCDSRepository.get_latest_approval(
        db, plan_entity.id, model_version=plan_entity.model_version
    )
    return _plan_response(plan_entity, latest_approval=latest_approval)


@router.post(
    "/plans/{plan_id}/approve",
    response_model=AnalyticalPlanApprovalResponse,
    summary="Explicitly approve or reject an analytical plan bound to exact SHA-256 hash and version",
)
async def approve_or_reject_plan(
    plan_id: str,
    payload: AnalyticalPlanApprovalRequest,
    db: AsyncSession = Depends(get_db),
):
    try:
        approval_entity = await AnalyticalCDSRepository.record_approval_decision(
            db,
            plan_id=plan_id,
            action=payload.action,
            expected_hash=payload.expected_hash,
            model_version=payload.model_version,
            reviewer=payload.reviewer,
            comment=payload.comment,
            reason=payload.reason,
        )
    except AnalyticalWorkflowError as exc:
        _raise_workflow_error(exc)

    logger.info(
        f"[AnalyticalCDS] Plan {plan_id} decision={approval_entity.action} "
        f"status={approval_entity.status} (identity_verified=False)"
    )
    return AnalyticalPlanApprovalResponse(
        approval_id=approval_entity.id,
        plan_id=approval_entity.plan_id,
        model_version=approval_entity.model_version,
        plan_hash=approval_entity.plan_hash,
        action=approval_entity.action,
        status=approval_entity.status,
        reviewer=approval_entity.reviewer,
        reviewer_identity_verified=bool(approval_entity.reviewer_identity_verified),
        identity_source=approval_entity.identity_source,
        comment=approval_entity.comment,
        reason=approval_entity.reason,
        decided_at=approval_entity.decided_at,
    )


@router.post(
    "/plans/{plan_id}/generate",
    response_model=AnalyticalGenerationResultResponse,
    summary="Generate Cube and Consumption CDS DDL for an approved AnalyticalModel via CDSGenerationOrchestrator",
)
async def generate_analytical_cds(
    plan_id: str,
    payload: Optional[AnalyticalGenerateRequest] = None,
    db: AsyncSession = Depends(get_db),
):
    # Acquire row-level lock (SELECT ... FOR UPDATE on PostgreSQL) and hold the
    # same session/transaction through revalidation and generation persistence so
    # concurrent /recalculate or /approve requests cannot race with generation.
    plan_entity = await AnalyticalCDSRepository.get_plan_for_update(db, plan_id)
    if plan_entity is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "PLAN_NOT_FOUND", "message": f"Analytical plan '{plan_id}' was not found."},
        )

    model = AnalyticalModel.model_validate(plan_entity.analytical_model_json)
    latest_approval = await AnalyticalCDSRepository.get_latest_approval(
        db, plan_entity.id, model_version=plan_entity.model_version
    )
    approval_record = AnalyticalCDSRepository.to_plan_approval_record(latest_approval)

    # Revalidate model version, stored SHA-256 hash, and approval status AFTER acquiring lock
    computed_hash = PlanApprovalService.compute_model_hash(model, model_version=plan_entity.model_version)
    stored_hash_mismatch = computed_hash != plan_entity.plan_hash

    if stored_hash_mismatch:
        plan_entity.approval_status = "INVALIDATED"
        if latest_approval is not None and latest_approval.status == "APPROVED":
            latest_approval.status = "INVALIDATED"
        db.add(
            AuditLogEntity(
                event_type="ANALYTICAL_PLAN_INVALIDATED",
                actor="analytical_cds_api",
                details={
                    "plan_id": plan_entity.id,
                    "model_version": plan_entity.model_version,
                    "stored_hash": plan_entity.plan_hash,
                    "computed_hash": computed_hash,
                    "trigger": "GENERATE_LOCKED_REVALIDATION",
                },
                created_by="analytical_cds_api",
            )
        )
        if approval_record is not None:
            approval_record = approval_record.model_copy(update={"status": "INVALIDATED"})

    # Reject if plan was explicitly rejected even though no PlanApprovalRecord exists
    if latest_approval is not None and latest_approval.status == "REJECTED":
        blocked_result = generation_orchestrator.generate(model, None, model_version=plan_entity.model_version)
        blocked_result = blocked_result.model_copy(
            update={
                "errors": [
                    f"Generation blocked: analytical plan '{plan_id}' (v{plan_entity.model_version}) was REJECTED."
                ],
                "validation": blocked_result.validation.model_copy(
                    update={
                        "errors": [
                            f"Generation blocked: analytical plan '{plan_id}' (v{plan_entity.model_version}) was REJECTED."
                        ]
                    }
                ),
            }
        )
        saved = await AnalyticalCDSRepository.save_generation_result(
            db, plan=plan_entity, approval_entity=latest_approval, gen_result=blocked_result
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_result_response(saved).model_dump(mode="json"),
        )

    # Enforce invalidated state and approval hash/version match without releasing the lock early
    if plan_entity.approval_status == "INVALIDATED" or (
        latest_approval is not None and latest_approval.status == "INVALIDATED"
    ):
        if approval_record is not None:
            approval_record = approval_record.model_copy(update={"status": "INVALIDATED"})
    elif approval_record is not None and (
        approval_record.model_version != plan_entity.model_version
        or not PlanApprovalService.verify_approval(
            approval_record, model, model_version=plan_entity.model_version
        )
    ):
        if latest_approval is not None:
            latest_approval.status = "INVALIDATED"
        plan_entity.approval_status = "INVALIDATED"
        db.add(
            AuditLogEntity(
                event_type="ANALYTICAL_PLAN_INVALIDATED",
                actor="analytical_cds_api",
                details={
                    "plan_id": plan_entity.id,
                    "model_version": plan_entity.model_version,
                    "stored_hash": plan_entity.plan_hash,
                    "computed_hash": computed_hash,
                    "approval_hash": approval_record.plan_hash,
                    "approval_version": approval_record.model_version,
                    "trigger": "GENERATE_APPROVAL_MISMATCH",
                },
                created_by="analytical_cds_api",
            )
        )
        approval_record = approval_record.model_copy(update={"status": "INVALIDATED"})

    existing_sql = set(payload.existing_sql_view_names) if (payload and payload.existing_sql_view_names) else None
    check_catalog = bool(payload.check_catalog_sql_names) if payload else False

    gen_result = generation_orchestrator.generate(
        model,
        approval_record,
        model_version=plan_entity.model_version,
        existing_sql_view_names=existing_sql,
        check_catalog_sql_names=check_catalog,
    )
    # Single atomic commit inside the same locked transaction/session
    saved = await AnalyticalCDSRepository.save_generation_result(
        db, plan=plan_entity, approval_entity=latest_approval, gen_result=gen_result
    )
    response_obj = _result_response(saved)

    if gen_result.generation_status == "BLOCKED":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=response_obj.model_dump(mode="json"),
        )
    if gen_result.generation_status == "FAILED":
        raise HTTPException(
            status_code=getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422),
            detail=response_obj.model_dump(mode="json"),
        )

    logger.info(
        f"[AnalyticalCDS] Generated artifacts for plan {plan_id} "
        f"(result={saved.id}, status={saved.generation_status}, validation={saved.validation_status})"
    )
    return response_obj


class AnalyticalPlanRecalculateRequest(BaseModel):
    """Explicit user-controlled recalculation request after reviewing coverage recommendations."""

    selected_additional_views: List[str] = Field(
        default_factory=list,
        description="Explicit additional CDS view names chosen by the user (never auto-added).",
    )
    rejected_views: List[str] = Field(
        default_factory=list,
        description="Optional candidate view names explicitly rejected by the user (audited).",
    )
    additional_discovered_views: Optional[List[CDSViewMetadata]] = Field(
        default=None,
        description="Optional pre-resolved CDSViewMetadata objects for selected additional views.",
    )
    requirement_analysis: Optional[RequirementAnalysisResult] = None
    desired_cube_name: Optional[str] = None
    desired_query_name: Optional[str] = None
    extra_formulas: Optional[List[FormulaIR]] = None


class AnalyticalPlanRecalculateResponse(AnalyticalPlanResponse):
    """Recalculated versioned plan response explicitly tracking approval invalidation."""

    previous_plan_id: str
    previous_model_version: int
    previous_plan_hash: str
    previous_approval_invalidated: bool = False
    selected_additional_views: List[str] = Field(default_factory=list)
    rejected_views: List[str] = Field(default_factory=list)


@router.get(
    "/plans/{plan_id}/coverage",
    response_model=RequirementCoverageReport,
    summary="Compute KPI requirement coverage, missing operands, and read-only CDS view recommendations",
)
async def get_plan_requirement_coverage(plan_id: str, db: AsyncSession = Depends(get_db)):
    """Read-only coverage & recommendation endpoint (never mutates plan or auto-adds views)."""
    plan_entity = await AnalyticalCDSRepository.get_plan(db, plan_id)
    if plan_entity is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "PLAN_NOT_FOUND", "message": f"Analytical plan '{plan_id}' was not found."},
        )
    try:
        plan_result = AnalyticalPlanResult.model_validate(plan_entity.plan_result_json)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": "INVALID_STORED_PLAN_RESULT",
                "message": f"Stored planner result for plan '{plan_id}' could not be deserialized: {exc}",
            },
        )
    return await asyncio.to_thread(coverage_svc.analyze_from_plan_result, plan_result)


@router.post(
    "/plans/{plan_id}/recalculate",
    response_model=AnalyticalPlanRecalculateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Recalculate a new versioned plan using explicitly user-selected additional CDS views",
)
async def recalculate_plan_with_selected_views(
    plan_id: str,
    payload: AnalyticalPlanRecalculateRequest,
    db: AsyncSession = Depends(get_db),
):
    """Creates a new model version/hash and invalidates prior approval if modified."""
    prev_entity = await AnalyticalCDSRepository.get_plan(db, plan_id)
    if prev_entity is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "PLAN_NOT_FOUND", "message": f"Analytical plan '{plan_id}' was not found."},
        )

    clean_selected = list(
        dict.fromkeys(v.strip().upper() for v in (payload.selected_additional_views or []) if v and v.strip())
    )
    clean_rejected = list(
        dict.fromkeys(v.strip().upper() for v in (payload.rejected_views or []) if v and v.strip())
    )
    if not clean_selected and not payload.additional_discovered_views and not payload.extra_formulas:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "NO_STRUCTURAL_CHANGE",
                "message": "Provide at least one explicitly selected additional view or extra formula to recalculate.",
            },
        )

    src_meta = prev_entity.source_metadata_json or {}
    req_analysis = payload.requirement_analysis
    if req_analysis is None and src_meta.get("requirement_analysis"):
        req_analysis = RequirementAnalysisResult.model_validate(src_meta["requirement_analysis"])
    if req_analysis is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "MISSING_REQUIREMENT_ANALYSIS",
                "message": "Stored plan does not contain requirement_analysis context; supply requirement_analysis in the request.",
            },
        )

    # Restore existing selected views from durable source_metadata_json
    base_views: List[CDSViewMetadata] = []
    seen_views: set[str] = set()
    for raw_v in src_meta.get("discovered_views") or []:
        vm = CDSViewMetadata.model_validate(raw_v)
        vn = vm.view_name.strip().upper()
        if vn not in seen_views:
            seen_views.add(vn)
            base_views.append(vm)

    # Attach explicitly provided additional metadata first
    provided_map: Dict[str, CDSViewMetadata] = {
        v.view_name.strip().upper(): v for v in (payload.additional_discovered_views or [])
    }
    for vn, vm in provided_map.items():
        if vn not in seen_views:
            seen_views.add(vn)
            base_views.append(vm)

    # Resolve any remaining selected view names via existing read-only metadata resolver
    for vn in clean_selected:
        if vn in seen_views:
            continue
        try:
            resolved = await resolve_view_metadata(vn)
        except CDSMetadataResolutionError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail={"code": exc.code, "message": exc.message, **({"details": exc.details} if exc.details else {})},
            )
        seen_views.add(vn)
        base_views.append(resolved.metadata)

    # Preserve full original planning context (never silently replace CLASSIC_ANALYTICAL_QUERY
    # or drop authorization_check / discovery_evidence / ddic_foreign_keys).
    prev_model = AnalyticalModel.model_validate(prev_entity.analytical_model_json)
    preserved_query_type = str(
        src_meta.get("query_type")
        or (prev_model.consumption_query.query_type if prev_model.consumption_query else "TRANSIENT_ANALYTICAL_QUERY")
    )
    preserved_auth_check = str(
        src_meta.get("authorization_check") or prev_model.authorization_check or "#CHECK"
    )
    preserved_query_name = (
        payload.desired_query_name
        or src_meta.get("desired_query_name")
        or (prev_model.consumption_query.query_name if prev_model.consumption_query else None)
    )
    preserved_scores = dict(src_meta.get("discovery_scores") or {})
    preserved_evidence = dict(src_meta.get("discovery_evidence") or {})
    preserved_fks = list(src_meta.get("ddic_foreign_keys") or [])
    merged_formulas_by_alias: Dict[str, FormulaIR] = {}
    for raw_f in src_meta.get("extra_formulas") or []:
        f_obj = FormulaIR.model_validate(raw_f)
        merged_formulas_by_alias[f_obj.alias.lower()] = f_obj
    for f_obj in payload.extra_formulas or []:
        merged_formulas_by_alias[f_obj.alias.lower()] = f_obj
    merged_formulas = list(merged_formulas_by_alias.values())

    new_plan_result = planner_svc.plan(
        req_analysis,
        base_views,
        sap_release=prev_entity.sap_release,
        desired_cube_name=payload.desired_cube_name or prev_entity.cube_name,
        desired_query_name=preserved_query_name,
        query_type=preserved_query_type,
        discovery_scores=preserved_scores or None,
        discovery_evidence=preserved_evidence or None,
        ddic_foreign_keys=preserved_fks or None,
        extra_formulas=merged_formulas or None,
        authorization_check=preserved_auth_check,
    )
    if new_plan_result.status == "BLOCKED" or new_plan_result.analytical_model is None:
        raise HTTPException(
            status_code=getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422),
            detail={
                "code": "ANALYTICAL_PLAN_BLOCKED",
                "message": "Recalculated analytical model planning was blocked.",
                "blocking_reasons": list(new_plan_result.blocking_reasons),
                "warnings": list(new_plan_result.warnings),
            },
        )

    new_src_meta = {
        "view_names": [v.view_name for v in base_views],
        "discovery_scores": preserved_scores,
        "discovery_evidence": preserved_evidence,
        "ddic_foreign_keys": preserved_fks,
        "extra_formulas": [f.model_dump(mode="json") for f in merged_formulas],
        "query_type": preserved_query_type,
        "authorization_check": preserved_auth_check,
        "desired_query_name": preserved_query_name,
        "source_count": len(base_views),
        "requirement_analysis": req_analysis.model_dump(mode="json"),
        "discovered_views": [v.model_dump(mode="json") for v in base_views],
        "recalculated_from_plan_id": prev_entity.id,
        "selected_additional_views": clean_selected,
        "rejected_views": clean_rejected,
    }
    try:
        new_entity, invalidated_prior = await AnalyticalCDSRepository.create_recalculated_plan(
            db,
            previous_plan_id=prev_entity.id,
            new_plan_result=new_plan_result,
            selected_additional_views=clean_selected,
            rejected_views=clean_rejected,
            source_metadata=new_src_meta,
        )
    except AnalyticalWorkflowError as exc:
        _raise_workflow_error(exc)

    base_resp = _plan_response(new_entity)
    return AnalyticalPlanRecalculateResponse(
        **base_resp.model_dump(),
        previous_plan_id=prev_entity.id,
        previous_model_version=prev_entity.model_version,
        previous_plan_hash=prev_entity.plan_hash,
        previous_approval_invalidated=invalidated_prior,
        selected_additional_views=clean_selected,
        rejected_views=clean_rejected,
    )


@router.get(
    "/plans/{plan_id}/result",
    response_model=AnalyticalGenerationResultResponse,
    summary="Retrieve the latest generation and static validation result for a plan",
)
async def get_generation_result(plan_id: str, db: AsyncSession = Depends(get_db)):
    plan_entity = await AnalyticalCDSRepository.get_plan(db, plan_id)
    if plan_entity is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "PLAN_NOT_FOUND", "message": f"Analytical plan '{plan_id}' was not found."},
        )
    result_entity = await AnalyticalCDSRepository.get_latest_generation(db, plan_id)
    if result_entity is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "GENERATION_RESULT_NOT_FOUND",
                "message": f"No generation result exists yet for analytical plan '{plan_id}'.",
            },
        )
    return _result_response(result_entity)


@router.get(
    "/plans/{plan_id}/artifacts",
    response_model=AnalyticalArtifactsResponse,
    summary="Retrieve generated Cube and/or Consumption CDS DDL artifacts without performing SAP writes",
)
async def get_generated_artifacts(
    plan_id: str,
    layer: Literal["CUBE", "CONSUMPTION", "ALL"] = Query(default="ALL"),
    db: AsyncSession = Depends(get_db),
):
    plan_entity = await AnalyticalCDSRepository.get_plan(db, plan_id)
    if plan_entity is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "PLAN_NOT_FOUND", "message": f"Analytical plan '{plan_id}' was not found."},
        )
    result_entity = await AnalyticalCDSRepository.get_latest_generation(db, plan_id)
    if result_entity is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "GENERATION_RESULT_NOT_FOUND",
                "message": f"No generated artifacts exist yet for analytical plan '{plan_id}'.",
            },
        )

    raw = CDSGenerationResult.model_validate(result_entity.result_json)
    cube_art = raw.cube.artifact if (raw.cube is not None and raw.cube.success) else None
    cons_art = raw.consumption.artifact if (raw.consumption is not None and raw.consumption.success) else None

    if layer == "CUBE" and cube_art is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "CUBE_ARTIFACT_UNAVAILABLE",
                "message": f"Cube CDS artifact is not available for plan '{plan_id}' (status={raw.generation_status}).",
            },
        )
    if layer == "CONSUMPTION" and cons_art is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "CONSUMPTION_ARTIFACT_UNAVAILABLE",
                "message": f"Consumption CDS artifact is not available for plan '{plan_id}' (status={raw.generation_status}).",
            },
        )
    if layer == "ALL" and cube_art is None and cons_art is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ARTIFACTS_UNAVAILABLE",
                "message": f"No generated artifacts are available for plan '{plan_id}' (status={raw.generation_status}).",
            },
        )

    include_cube = layer in ("CUBE", "ALL")
    include_cons = layer in ("CONSUMPTION", "ALL")

    return AnalyticalArtifactsResponse(
        result_id=result_entity.id,
        plan_id=result_entity.plan_id,
        model_version=raw.model_version,
        approved_model_hash=raw.approved_model_hash,
        sap_release=raw.sap_release,
        generation_status=raw.generation_status,
        validation_status=raw.validation_status,
        requested_layer=layer,
        cube_cds_name=raw.cube_cds_name if include_cube else None,
        cube_ddl_source=raw.cube_ddl_source if include_cube else None,
        cube_artifact=cube_art if include_cube else None,
        consumption_cds_name=raw.consumption_cds_name if include_cons else None,
        consumption_ddl_source=raw.consumption_ddl_source if include_cons else None,
        consumption_artifact=cons_art if include_cons else None,
        formula_placement_report=list(raw.formula_placement_report),
        warnings=list(raw.warnings),
        activation_status="NOT_PERFORMED",
        sap_adt_syntax_check_performed=raw.validation.sap_adt_syntax_check_performed,
        sac_connection_tested=False,
    )


# ==============================================================================
# Streamlined LLM-Driven Analytical CDS Flow (Plan -> Code -> Validate -> ADT)
# ==============================================================================

import re as _re_adt
from src.services.llm_analytical_cds_service import (
    LLMAnalyticalCDSService,
    validate_abap_cds_pair,
)

llm_analytical_svc = LLMAnalyticalCDSService()


class LLMAnalyticalPlanRequest(BaseModel):
    requirement_text: str = Field(..., min_length=3)
    discovered_views: List[CDSViewMetadata] = Field(..., min_length=1)
    sap_release: Optional[str] = None
    cube_name: Optional[str] = None
    query_name: Optional[str] = None
    user_feedback: Optional[str] = None
    previous_plan: Optional[Dict[str, Any]] = None
    requirement_analysis: Optional[Dict[str, Any]] = None
    fields_by_view_hints: Optional[Dict[str, Any]] = None
    join_hints: Optional[str] = None


class LLMAnalyticalCodeRequest(BaseModel):
    approved_plan: Dict[str, Any]
    discovered_views: List[CDSViewMetadata] = Field(..., min_length=1)
    sap_release: Optional[str] = None
    user_feedback: Optional[str] = None
    validation_errors: Optional[List[str]] = None
    current_cube_ddl: Optional[str] = None
    current_query_ddl: Optional[str] = None


class LLMAnalyticalValidateRequest(BaseModel):
    cube_name: str
    cube_ddl: str
    query_name: str
    query_ddl: str
    discovered_views: List[CDSViewMetadata] = Field(default_factory=list)
    sap_release: Optional[str] = None


from typing import Literal

class PushAnalyticalToADTRequest(BaseModel):
    deployment_mode: Literal["CUBE_ONLY", "QUERY_ONLY", "BOTH"]
    cube_name: str = Field(..., min_length=3, max_length=30)
    cube_ddl: str = Field(..., min_length=10)
    query_name: str = Field(..., min_length=3, max_length=30)
    query_ddl: str = Field(..., min_length=10)
    package: str = Field(..., min_length=1, max_length=30)
    transport_request: str = Field(..., min_length=10, max_length=10)
    cube_description: str = "Analytical Cube View"
    query_description: str = "Analytical Consumption Query"
    activate: bool = True
    confirmed: bool = False


class _ConfirmedADTApproval:
    """Satisfies SAPADTClient's dual-gate check after explicit user confirmation."""
    status = "APPROVED"


def _adt_write_block_reason(settings: Any) -> Optional[str]:
    if not settings.SAP_CONNECTOR_ENABLED or settings.SAP_CONNECTOR_TYPE.strip().lower() != "adt":
        return "SAP is in UNCONNECTED MODE. Enable SAP_CONNECTOR_ENABLED=true and SAP_CONNECTOR_TYPE=adt in backend/.env."
    if not settings.SAP_DEV_WRITE_ENABLED or settings.SAP_LIVE_READ_ONLY:
        return "SAP write mode is disabled. Set SAP_DEV_WRITE_ENABLED=true and SAP_LIVE_READ_ONLY=false in backend/.env."
    expected_sid = (settings.SAP_DEV_SYSTEM_ID or "").strip().upper()
    if not expected_sid:
        return "SAP_DEV_SYSTEM_ID is not configured in backend/.env."
    if settings.SAP_SYSTEM_ID.strip().upper() != expected_sid:
        return f"Configured SAP SID '{settings.SAP_SYSTEM_ID}' does not match SAP_DEV_SYSTEM_ID '{expected_sid}'."
    if not settings.SAP_BASE_URL:
        return "SAP_BASE_URL is not configured in backend/.env."
    return None


@router.post(
    "/llm-plan",
    summary="Generate an editable, verifiable Cube + Analytical Query plan via Gemini LLM from real CDS metadata",
)
async def create_llm_analytical_plan(payload: LLMAnalyticalPlanRequest):
    eff_release = (payload.sap_release or get_settings().SAP_S4HANA_RELEASE or "2023").strip()
    try:
        return await llm_analytical_svc.generate_plan(
            requirement_text=payload.requirement_text,
            discovered_views=payload.discovered_views,
            sap_release=eff_release,
            cube_name=payload.cube_name,
            query_name=payload.query_name,
            user_feedback=payload.user_feedback,
            previous_plan=payload.previous_plan,
            requirement_analysis=payload.requirement_analysis,
            fields_by_view_hints=payload.fields_by_view_hints,
            join_hints=payload.join_hints,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"code": "INVALID_INPUT", "message": str(exc)})
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail={"code": "LLM_UNAVAILABLE", "message": str(exc)})
    except Exception as exc:
        logger.error(f"[LLMAnalyticalCDS] Plan error: {exc}")
        raise HTTPException(status_code=502, detail={"code": "LLM_PLAN_FAILED", "message": str(exc)})


@router.post(
    "/llm-generate",
    summary="Generate SAP S/4HANA ABAP CDS Cube & Analytical Query DDL from the verified LLM plan",
)
async def generate_llm_analytical_code(payload: LLMAnalyticalCodeRequest):
    eff_release = (payload.sap_release or get_settings().SAP_S4HANA_RELEASE or "2023").strip()
    try:
        return await llm_analytical_svc.generate_code(
            approved_plan=payload.approved_plan,
            discovered_views=payload.discovered_views,
            sap_release=eff_release,
            user_feedback=payload.user_feedback,
            validation_errors=payload.validation_errors,
            current_cube_ddl=payload.current_cube_ddl,
            current_query_ddl=payload.current_query_ddl,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail={"code": "LLM_UNAVAILABLE", "message": str(exc)})
    except Exception as exc:
        logger.error(f"[LLMAnalyticalCDS] Codegen error: {exc}")
        raise HTTPException(status_code=502, detail={"code": "LLM_CODEGEN_FAILED", "message": str(exc)})


@router.post(
    "/llm-validate",
    summary="Run deterministic ABAP CDS syntax & grounding checks on Cube and Analytical Query DDL",
)
async def validate_llm_analytical_code(payload: LLMAnalyticalValidateRequest):
    eff_release = (payload.sap_release or get_settings().SAP_S4HANA_RELEASE or "2023").strip()
    return validate_abap_cds_pair(
        cube_name=payload.cube_name,
        cube_ddl=payload.cube_ddl,
        query_name=payload.query_name,
        query_ddl=payload.query_ddl,
        discovered_views=payload.discovered_views,
        sap_release=eff_release,
    )


@router.get(
    "/adt-status",
    summary="Report SAP ADT push readiness and eligible Workbench transports for Cube & Query push",
)
async def get_analytical_adt_status():
    from src.sap.adt_client import SAPADTClient

    settings = get_settings()
    reason = _adt_write_block_reason(settings)
    eligible_transports: List[Dict[str, Any]] = []
    if reason is None:
        client = SAPADTClient(settings)
        try:
            conn_info = await client.check_connectivity_detailed()
            if not conn_info.get("connected"):
                reason = f"SAP ADT connectivity failed: {conn_info.get('detail') or 'unknown error'}"
            else:
                expected_sid = settings.SAP_DEV_SYSTEM_ID.strip().upper()
                all_tr = await client.get_transport_requests(user=settings.SAP_USERNAME)
                eligible_transports = [
                    row for row in all_tr
                    if row.get("is_sap_verified") is True
                    and row.get("is_eligible_for_user") is True
                    and _re_adt.fullmatch(r"[A-Z0-9]{3}K[0-9]{6}", str(row.get("number") or "").strip().upper())
                    and str(row.get("number") or "").strip().upper().startswith(expected_sid)
                ]
                if not eligible_transports:
                    reason = f"No modifiable Workbench transport on SID '{expected_sid}' for user '{settings.SAP_USERNAME}'."
        except Exception as exc:
            reason = f"SAP ADT check failed: {exc}"
        finally:
            await client.aclose()

    return {
        "write_enabled": reason is None,
        "reason": reason,
        "sap_system_id": settings.SAP_SYSTEM_ID,
        "sap_client": settings.SAP_CLIENT,
        "default_package": settings.SAP_DEV_PACKAGE or "ZTRAINING_2026",
        "eligible_transports": eligible_transports,
    }


async def _push_one_ddls(
    client: Any,
    settings: Any,
    *,
    view_name: str,
    ddl_source: str,
    package: str,
    transport: str,
    description: str,
    activate: bool,
    approval: Any,
) -> Dict[str, Any]:
    """Create (or update if absent), upload, unlock, read-back verify, and optionally activate one DDLS."""
    from src.core.exceptions import SAPNotFoundError

    name = view_name.strip().upper()
    norm = lambda s: _re_adt.sub(r"\s+", " ", (s or "").replace("\r\n", "\n").strip())
    steps: Dict[str, Any] = {
        "name": name,
        "shell_created": False,
        "source_uploaded": False,
        "source_verified": False,
        "activation_status": "NOT_REQUESTED",
        "object_url": "",
        "errors": [],
    }

    from src.services.existing_cds_handler import check_existing_cds_state, rename_cube_and_query, resolve_deployment_targets
    existing_state = await check_existing_cds_state(client, name, ddl_source)
    if existing_state["status"] == "ALREADY_ACTIVE_VERIFIED":
        steps["existing_state"] = existing_state
        steps["source_verified"] = True
        steps["activated"] = True
        return {**steps, "success": True, "reused_existing": True}
    if existing_state["status"] == "SOURCE_DIFFERS":
        steps["existing_state"] = existing_state
        steps["errors"].append(
            f"CDS object '{name}' already exists in SAP with different source; explicit Update Existing CDS approval required."
        )
        return {**steps, "success": False}

    shell = await client.create_ddls_shell(
        view_name=name,
        package=package,
        description=description[:60],
        corr_nr=transport,
        review_package=approval,
    )
    steps["shell_created"] = True
    location = shell.get("location") or f"/sap/bc/adt/ddic/ddl/sources/{name.lower()}"
    steps["object_url"] = (
        location
        if str(location).startswith(("http://", "https://"))
        else f"{settings.SAP_BASE_URL.rstrip('/')}/{str(location).lstrip('/')}"
    )

    lock_handle = shell.get("lock_handle")
    if not lock_handle:
        lock = await client.lock_ddls_object(name, review_package=approval)
        lock_handle = lock.get("lock_handle")

    try:
        source_etag = shell.get("source_etag")
        if not source_etag or "=" in str(source_etag):
            source_etag = await client.get_ddl_source_etag(name)
        await client.upload_ddls_source(
            view_name=name,
            ddl_source=ddl_source,
            lock_handle=lock_handle,
            corr_nr=transport,
            etag=source_etag,
            review_package=approval,
            include_response=True,
        )
        steps["source_uploaded"] = True
    finally:
        if lock_handle:
            try:
                await client.unlock_ddls_object(name, lock_handle, review_package=approval)
            except Exception as unlock_exc:
                logger.warning("Failed to unlock %s: %s", name, unlock_exc)

    readback = await client.get_ddl_source(name)
    steps["source_verified"] = norm(readback) == norm(ddl_source)

    if activate:
        act_res = await client.activate_ddls_object(name, review_package=approval)
        steps["activation_status"] = act_res.get("activation_status", "INACTIVE")
        if act_res.get("errors"):
            for e in act_res["errors"]:
                if isinstance(e, dict):
                    loc = f"Line {e['line']}: " if e.get("line") else ""
                    steps["errors"].append(f"{loc}{e.get('short_text') or e.get('text') or e}")
                else:
                    steps["errors"].append(str(e))
        elif act_res.get("error_message") and not act_res.get("activation_confirmed"):
            steps["errors"].append(str(act_res["error_message"]))
        if not act_res.get("activation_confirmed"):
            return {**steps, "success": False}
    else:
        steps["activation_status"] = "INACTIVE"

    return {**steps, "success": bool(steps["source_uploaded"])}


@router.post(
    "/push-adt",
    summary="Push Cube and Analytical Query CDS View Entities into Eclipse / SAP DEV via ADT",
)
async def push_analytical_cds_to_adt(payload: PushAnalyticalToADTRequest):
    from src.sap.adt_client import SAPADTClient
    from src.services.existing_cds_handler import resolve_deployment_targets

    if not payload.confirmed:
        raise HTTPException(
            status_code=400,
            detail={"code": "CONFIRMATION_REQUIRED", "message": "Explicit confirmation is required before pushing to SAP DEV."},
        )

    settings = get_settings()
    block_reason = _adt_write_block_reason(settings)
    if block_reason:
        raise HTTPException(status_code=403, detail={"code": "SAP_WRITE_BLOCKED", "message": block_reason})

    cube_name = payload.cube_name.strip().upper()
    query_name = payload.query_name.strip().upper()
    package = payload.package.strip().upper()
    transport = payload.transport_request.strip().upper()

    if not SAPADTClient.validate_sap_object_name(cube_name) or not SAPADTClient.validate_sap_object_name(query_name):
        raise HTTPException(
            status_code=422,
            detail={"code": "INVALID_CDS_NAME", "message": "Cube and Query names must start with Z or Y (3-30 chars, A-Z/0-9/_)."},
        )
    if not SAPADTClient.validate_transport_request(transport):
        raise HTTPException(
            status_code=422,
            detail={"code": "INVALID_TRANSPORT", "message": "Transport request must match SAP Workbench format (e.g. S3XK911848)."},
        )

    client = SAPADTClient(settings)
    approval = _ConfirmedADTApproval()
    try:
        conn_info = await client.check_connectivity_detailed()
        if not conn_info.get("connected"):
            raise HTTPException(
                status_code=503,
                detail={"code": "ADT_UNAVAILABLE", "message": f"SAP ADT connectivity failed: {conn_info.get('detail')}"},
            )
        pkg_check = await client.verify_package_exists(package)
        if not pkg_check.get("exists"):
            raise HTTPException(status_code=400, detail={"code": "PACKAGE_NOT_FOUND", "message": f"SAP package '{package}' does not exist."})
        tr_info = await client.get_transport_request(transport, user=settings.SAP_USERNAME)
        if not tr_info.get("is_sap_verified") or not tr_info.get("is_eligible_for_user"):
            raise HTTPException(
                status_code=400,
                detail={"code": "TRANSPORT_INELIGIBLE", "message": f"Transport '{transport}' is not an eligible modifiable Workbench request."},
            )

        targets = resolve_deployment_targets(payload.deployment_mode, cube_name, query_name)
        if targets["write_cube"]:
            cube_result = await _push_one_ddls(
                client,
                settings,
                view_name=cube_name,
                ddl_source=payload.cube_ddl,
                package=package,
                transport=transport,
                description=payload.cube_description,
                activate=payload.activate,
                approval=approval,
            )
            if not cube_result["success"]:
                return {
                    "success": False,
                    "package": package,
                    "transport_request": transport,
                    "cube": cube_result,
                    "query": None,
                    "message": f"Cube '{cube_name}' push/activation did not complete; Query '{query_name}' was not pushed.",
                }
        else:
            # QUERY_ONLY: read-only verification of referenced Cube
            cube_src = await client.get_ddl_source(cube_name)
            if not cube_src or not cube_src.strip():
                raise HTTPException(
                    status_code=400,
                    detail={"code": "CUBE_DEPENDENCY_MISSING", "message": f"Referenced Cube '{cube_name}' source could not be verified in SAP."},
                )
            cube_result = {"success": True, "status": "DEPENDENCY_VERIFIED", "reused_existing": True}

        if not targets["write_query"]:
            return {
                "success": True,
                "package": package,
                "transport_request": transport,
                "cube": cube_result,
                "query": {"success": True, "status": "NOT_SELECTED"},
                "message": f"Cube '{cube_name}' processed (CUBE_ONLY).",
            }

        query_result = await _push_one_ddls(
            client,
            settings,
            view_name=query_name,
            ddl_source=payload.query_ddl,
            package=package,
            transport=transport,
            description=payload.query_description,
            activate=payload.activate,
            approval=approval,
        )
        return {
            "success": bool(cube_result["success"] and query_result["success"]),
            "package": package,
            "transport_request": transport,
            "cube": cube_result,
            "query": query_result,
            "message": (
                f"Both Cube '{cube_name}' and Query '{query_name}' pushed to SAP DEV"
                + (" and activated." if (payload.activate and query_result["success"]) else ".")
            ),
        }
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"[LLMAnalyticalCDS] ADT push error: {exc}")
        raise HTTPException(status_code=502, detail={"code": "ADT_PUSH_FAILED", "message": str(exc)})
    finally:
        await client.aclose()
