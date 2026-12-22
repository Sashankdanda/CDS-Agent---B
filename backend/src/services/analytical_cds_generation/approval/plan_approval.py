"""Deterministic SHA-256 Plan Approval Service for Slice 3B.

Selectively adapted from ``cds-code-agent/backend/app/activation/plan_approval.py``.

Guarantees:
- Canonical JSON serialization excluding volatile timestamps and non-material metadata.
- Deterministic SHA-256 hash covering ALL material planning decisions:
  source views, field mappings, keys, dimensions, measures, currency/unit refs,
  joins, associations, cardinalities, grain, formulas, parameters, authorization,
  consumption query specification, and SAP release.
- Rejects approval when the model has unresolved blocking errors or stale hash.
- Invalidates prior approvals automatically whenever the underlying model changes.
- Does NOT perform any SAP activation or deployment.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from src.services.analytical_cds_generation.models import AnalyticalModel


class PlanApprovalRecord(BaseModel):
    """Immutable approval snapshot binding human sign-off to one exact model hash & version."""

    approval_id: str
    model_id: str
    cube_name: str
    model_version: int
    plan_hash: str
    approved_by: str
    approved_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    canonical_payload: Dict[str, Any] = Field(default_factory=dict)
    status: str = "APPROVED"  # APPROVED | INVALIDATED


class PlanApprovalError(ValueError):
    """Raised when plan approval is blocked, stale, or does not match the current model."""


class PlanApprovalService:
    """Computes canonical plan hashes and enforces version-bound human approval."""

    @staticmethod
    def build_canonical_payload(
        model: AnalyticalModel,
        *,
        model_version: int = 1,
    ) -> Dict[str, Any]:
        """Extract all material planning decisions deterministically (zero volatile timestamps)."""
        payload: Dict[str, Any] = {
            "model_version": model_version,
            "cube_name": model.cube_name,
            "sap_release": model.sap_release,
            "business_domain": model.business_domain,
            "business_objective": model.business_objective,
            "source_requirement_ids": sorted(model.source_requirement_ids),
            "cube_grain": model.cube_grain,
            "authorization_check": model.authorization_check,
            "dcl_required": model.dcl_required,
            "source_views": sorted(
                [
                    {
                        "cds_view_name": sv.cds_view_name,
                        "alias": sv.alias,
                        "role": sv.role,
                        "vdm_layer": sv.vdm_layer,
                        "is_parameterized": sv.is_parameterized,
                        "parameters": sorted(sv.parameters),
                        "parameter_types": dict(
                            sorted((str(k), str(v)) for k, v in (sv.parameter_types or {}).items())
                        ),
                    }
                    for sv in model.source_views
                ],
                key=lambda x: (x["cds_view_name"], x["role"]),
            ),
            "keys": sorted(
                [
                    {
                        "field_name": f.field_name,
                        "source_cds_view": f.source_cds_view,
                        "source_field": f.source_field,
                        "data_type": f.data_type,
                        "label": f.label,
                    }
                    for f in model.keys
                ],
                key=lambda x: x["field_name"].lower(),
            ),
            "dimensions": sorted(
                [
                    {
                        "field_name": f.field_name,
                        "source_cds_view": f.source_cds_view,
                        "source_field": f.source_field,
                        "data_type": f.data_type,
                        "label": f.label,
                        "foreign_key_association": f.foreign_key_association,
                        "text_association": f.text_association,
                    }
                    for f in model.dimensions
                ],
                key=lambda x: x["field_name"].lower(),
            ),
            "currency_references": sorted(
                [
                    {
                        "field_name": f.field_name,
                        "source_cds_view": f.source_cds_view,
                        "source_field": f.source_field,
                        "label": f.label,
                    }
                    for f in model.currency_references
                ],
                key=lambda x: x["field_name"].lower(),
            ),
            "quantity_references": sorted(
                [
                    {
                        "field_name": f.field_name,
                        "source_cds_view": f.source_cds_view,
                        "source_field": f.source_field,
                        "label": f.label,
                    }
                    for f in model.quantity_references
                ],
                key=lambda x: x["field_name"].lower(),
            ),
            "measures": sorted(
                [
                    {
                        "field_name": m.field_name,
                        "source_cds_view": m.source_cds_view,
                        "source_field": m.source_field,
                        "data_type": m.data_type,
                        "label": m.label,
                        "aggregation_behavior": m.aggregation_behavior.value,
                        "aggregation_default": m.aggregation_default,
                        "measure_category": m.measure_category.value,
                        "currency_reference": m.currency_reference,
                        "quantity_reference": m.quantity_reference,
                        "expression": m.expression,
                        "is_calculated": m.is_calculated,
                        "formula_id": m.formula_id,
                    }
                    for m in model.measures
                ],
                key=lambda x: x["field_name"].lower(),
            ),
            "joins": sorted(
                [
                    {
                        "source_cds_view": j.source_cds_view,
                        "target_cds_view": j.target_cds_view,
                        "alias": j.alias,
                        "join_type": j.join_type,
                        "on_condition": j.on_condition,
                        "source_fields": sorted(j.source_fields),
                        "target_fields": sorted(j.target_fields),
                        "cardinality": j.cardinality,
                        "fanout_risk": j.fanout_risk,
                        "verified": j.verified,
                    }
                    for j in model.joins
                ],
                key=lambda x: (x["source_cds_view"], x["target_cds_view"], x["alias"]),
            ),
            "associations": sorted(
                [
                    {
                        "name": a.name,
                        "source_cds_view": a.source_cds_view,
                        "target_cds_view": a.target_cds_view,
                        "cardinality": a.cardinality,
                        "on_condition": a.on_condition,
                        "expose": a.expose,
                    }
                    for a in model.associations
                ],
                key=lambda x: (x["source_cds_view"], x["name"].lower()),
            ),
            "formulas": sorted(
                [f.model_dump() for f in model.formulas],
                key=lambda x: (x["formula_id"], x["alias"].lower()),
            ),
            "parameters": sorted(
                [
                    {
                        "name": p.name,
                        "data_type": p.data_type,
                        "default_value": p.default_value,
                        "source_mappings": p.source_mappings,
                    }
                    for p in model.parameters
                ],
                key=lambda x: x["name"].lower(),
            ),
            "consumption_query": (
                {
                    "query_name": model.consumption_query.query_name,
                    "query_type": model.consumption_query.query_type,
                    "expose_dimensions": sorted(model.consumption_query.expose_dimensions),
                    "expose_measures": sorted(model.consumption_query.expose_measures),
                    "kpi_formulas": sorted(
                        [f.model_dump() for f in model.consumption_query.kpi_formulas],
                        key=lambda x: (x["formula_id"], x["alias"].lower()),
                    ),
                    "default_filters": sorted(model.consumption_query.default_filters),
                    "sac_live_ina_ready": model.consumption_query.sac_live_ina_ready,
                    "parameters": sorted(
                        [
                            {"name": p.name, "data_type": p.data_type, "default_value": p.default_value}
                            for p in model.consumption_query.parameters
                        ],
                        key=lambda x: x["name"].lower(),
                    ),
                }
                if model.consumption_query
                else None
            ),
        }
        if model.analytical_requirements:
            payload["analytical_requirements"] = sorted(
                [dict(ar) for ar in model.analytical_requirements],
                key=lambda x: (str(x.get("name") or "").lower(), str(x.get("source_requirement_id") or "")),
            )
        return payload

    @classmethod
    def compute_model_hash(cls, model: AnalyticalModel, *, model_version: int = 1) -> str:
        """Compute deterministic SHA-256 hex digest over all material model decisions."""
        payload = cls.build_canonical_payload(model, model_version=model_version)
        canonical_json = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()

    @classmethod
    def approve_plan(
        cls,
        model: AnalyticalModel,
        *,
        approved_by: str,
        expected_hash: str,
        model_version: int = 1,
        blocking_reasons: Optional[List[str]] = None,
    ) -> PlanApprovalRecord:
        """Approve an analytical model only if valid, unblocked, and hash matches exactly."""
        if not (approved_by or "").strip():
            raise PlanApprovalError("approved_by is required for plan approval.")
        if blocking_reasons:
            raise PlanApprovalError(
                f"Cannot approve plan with unresolved blocking reasons: {'; '.join(blocking_reasons)}"
            )
        validation = model.validate_model()
        if not validation.valid:
            raise PlanApprovalError(
                f"Cannot approve invalid AnalyticalModel: {'; '.join(validation.errors)}"
            )

        current_hash = cls.compute_model_hash(model, model_version=model_version)
        if (expected_hash or "").strip() != current_hash:
            raise PlanApprovalError(
                "Stale or mismatched plan hash: the analytical model has changed since review. "
                "Re-review and approve the updated plan version."
            )

        return PlanApprovalRecord(
            approval_id=f"appr-{uuid.uuid4().hex[:12]}",
            model_id=model.model_id,
            cube_name=model.cube_name,
            model_version=model_version,
            plan_hash=current_hash,
            approved_by=approved_by.strip(),
            canonical_payload=cls.build_canonical_payload(model, model_version=model_version),
            status="APPROVED",
        )

    @classmethod
    def verify_approval(
        cls,
        approval: PlanApprovalRecord,
        model: AnalyticalModel,
        *,
        model_version: int = 1,
    ) -> bool:
        """Return True iff the approval is active and matches the exact current model hash & version."""
        if approval.status != "APPROVED":
            return False
        if approval.model_version != model_version:
            return False
        return approval.plan_hash == cls.compute_model_hash(model, model_version=model_version)

    @classmethod
    def invalidate_if_modified(
        cls,
        approval: PlanApprovalRecord,
        model: AnalyticalModel,
        *,
        model_version: int = 1,
    ) -> PlanApprovalRecord:
        """Return an invalidated copy if the model hash or version no longer matches."""
        if cls.verify_approval(approval, model, model_version=model_version):
            return approval
        return approval.model_copy(update={"status": "INVALIDATED"})
