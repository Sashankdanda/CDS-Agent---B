"""SQLAlchemy ORM Entities for persisted domain data."""

from datetime import datetime
from typing import List, Optional
from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, JSON
from sqlalchemy.orm import Mapped, mapped_column, relationship
from src.db.base import Base, AuditMixin, utc_now


class RequirementEntity(Base, AuditMixin):
    """Stores business requirements submitted to the platform."""

    __tablename__ = "requirements"

    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    business_domain: Mapped[str] = mapped_column(String(100), default="Sales & Distribution")
    target_use_case: Mapped[str] = mapped_column(String(50), default="ANALYTICAL_REPORT")
    required_entities: Mapped[dict] = mapped_column(JSON, default=list)
    required_fields: Mapped[dict] = mapped_column(JSON, default=list)
    filter_criteria: Mapped[dict] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(50), default="SUBMITTED")


class DecisionEntity(Base, AuditMixin):
    """Stores architectural decisions (REUSE, EXTEND, CREATE) with audit trail."""

    __tablename__ = "decisions"

    requirement_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    action: Mapped[str] = mapped_column(String(20), nullable=False)  # REUSE, EXTEND, CREATE
    recommended_view: Mapped[str] = mapped_column(String(100), nullable=True)
    confidence_score: Mapped[float] = mapped_column(Float, default=0.0)
    fit_percentage: Mapped[float] = mapped_column(Float, default=0.0)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    missing_fields: Mapped[dict] = mapped_column(JSON, default=list)
    tradeoffs: Mapped[dict] = mapped_column(JSON, default=list)
    human_approval_required: Mapped[bool] = mapped_column(Boolean, default=True)
    is_approved: Mapped[bool] = mapped_column(Boolean, default=False)
    approved_by: Mapped[str] = mapped_column(String(100), nullable=True)


class AuditLogEntity(Base, AuditMixin):
    """Immutable audit trail for all governance events, agent executions, and approvals."""

    __tablename__ = "audit_logs"

    event_type: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    actor: Mapped[str] = mapped_column(String(100), nullable=False)
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    ip_address: Mapped[str] = mapped_column(String(50), nullable=True)


class ReviewPackageEntity(Base, AuditMixin):
    """Stores synthesized CDS review packages with full state and audit trails."""

    __tablename__ = "review_packages"

    requirement_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    decision_id: Mapped[Optional[str]] = mapped_column(String(36), index=True, nullable=True)
    status: Mapped[str] = mapped_column(String(50), nullable=False, default="PENDING_REVIEW")
    reviewer: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    review_comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    review_timestamp: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    can_approve: Mapped[bool] = mapped_column(Boolean, default=False)
    decision_action: Mapped[str] = mapped_column(String(50), nullable=False)
    object_name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    transport_request: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    package_data: Mapped[dict] = mapped_column(JSON, nullable=False)
    state_data: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)


class AnalyticalPlanEntity(Base, AuditMixin):
    """Durable persistence for Slice 3B/3C AnalyticalModel plans and planner reports."""

    __tablename__ = "analytical_plans"

    model_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    plan_hash: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    sap_release: Mapped[str] = mapped_column(String(16), nullable=False)
    cube_name: Mapped[str] = mapped_column(String(60), index=True, nullable=False)
    business_domain: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    planner_status: Mapped[str] = mapped_column(String(40), nullable=False)
    approval_status: Mapped[str] = mapped_column(String(30), default="PENDING_APPROVAL", nullable=False)
    requirement_id: Mapped[Optional[str]] = mapped_column(String(36), index=True, nullable=True)
    analytical_model_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    plan_result_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    source_metadata_json: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)

    approvals: Mapped[List["AnalyticalPlanApprovalEntity"]] = relationship(
        back_populates="plan",
        cascade="all, delete-orphan",
        order_by="AnalyticalPlanApprovalEntity.decided_at.desc()",
    )
    generation_results: Mapped[List["AnalyticalGenerationResultEntity"]] = relationship(
        back_populates="plan",
        cascade="all, delete-orphan",
        order_by="AnalyticalGenerationResultEntity.created_at.desc()",
    )


class AnalyticalPlanApprovalEntity(Base, AuditMixin):
    """Version- and hash-bound human approval/rejection records for an analytical plan."""

    __tablename__ = "analytical_plan_approvals"

    plan_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("analytical_plans.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    model_version: Mapped[int] = mapped_column(Integer, nullable=False)
    plan_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(20), nullable=False)  # APPROVE | REJECT
    status: Mapped[str] = mapped_column(String(20), nullable=False)  # APPROVED | REJECTED | INVALIDATED
    reviewer: Mapped[str] = mapped_column(String(120), nullable=False)
    reviewer_identity_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    identity_source: Mapped[str] = mapped_column(
        String(64),
        default="REQUEST_DECLARED_NO_AUTH_MIDDLEWARE",
        nullable=False,
    )
    comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    approval_record_json: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )

    plan: Mapped["AnalyticalPlanEntity"] = relationship(back_populates="approvals")


class AnalyticalGenerationResultEntity(Base, AuditMixin):
    """Durable persistence for Slice 3C generation outcomes and Cube/Consumption DDL artifacts."""

    __tablename__ = "analytical_generation_results"

    plan_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("analytical_plans.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    approval_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("analytical_plan_approvals.id", ondelete="SET NULL"),
        nullable=True,
    )
    model_version: Mapped[int] = mapped_column(Integer, nullable=False)
    approved_model_hash: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    sap_release: Mapped[str] = mapped_column(String(16), nullable=False)
    generation_status: Mapped[str] = mapped_column(String(40), nullable=False)
    validation_status: Mapped[str] = mapped_column(String(40), nullable=False)
    cube_cds_name: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    consumption_cds_name: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    cube_ddl_source: Mapped[str] = mapped_column(Text, default="", nullable=False)
    consumption_ddl_source: Mapped[str] = mapped_column(Text, default="", nullable=False)
    result_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    activation_status: Mapped[str] = mapped_column(String(30), default="NOT_PERFORMED", nullable=False)
    sac_connection_tested: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    plan: Mapped["AnalyticalPlanEntity"] = relationship(back_populates="generation_results")

