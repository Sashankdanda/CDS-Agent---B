"""Artifact, validation, and reporting models for Slice 3C CDS generation.

Distinct from Slice 3A's ``AnalyticalModel`` (input contract) and Slice 3B's
``AnalyticalPlanResult`` (planning output). Explicitly separates:
- CDS source generation
- Offline static validation
- SAC consumption readiness assessment
- Actual SAP activation (never performed in Slice 3C)
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


class GeneratedCDSArtifact(BaseModel):
    """Single generated ABAP CDS DDL artifact with provenance and hash."""

    entity_name: str
    layer: Literal["CUBE", "CONSUMPTION"]
    entity_type: str  # VIEW_ENTITY | TRANSIENT_ANALYTICAL_QUERY | CLASSIC_ANALYTICAL_QUERY
    sap_release: str
    source_objects: List[str] = Field(default_factory=list)
    ddl_source: str = ""
    source_hash: str = ""
    template_ids_used: List[str] = Field(default_factory=list)
    annotations_used: List[str] = Field(default_factory=list)
    projected_elements: List[str] = Field(default_factory=list)
    parameters_declared: List[str] = Field(default_factory=list)
    parameters_forwarded: Dict[str, str] = Field(default_factory=dict)
    formulas_compiled: List[str] = Field(default_factory=list)
    helper_elements: List[str] = Field(default_factory=list)
    authorization_check: str = ""
    sap_activated: bool = False


class FormulaPlacementEntry(BaseModel):
    """Audit record documenting where a formula was placed and compiled."""

    formula_id: str
    alias: str
    calculation_phase: str
    target_layer: str
    strategy: str
    compiled: bool
    expression_preview: str = ""
    errors: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class ParameterPropagationEntry(BaseModel):
    """Audit record documenting parameter declaration and forwarding across layers."""

    parameter_name: str
    data_type: str
    declared_in_cube: bool = False
    declared_in_consumption: bool = False
    forwarded_sources: Dict[str, str] = Field(default_factory=dict)
    valid: bool = True
    note: str = ""


class SACReadinessReport(BaseModel):
    """Honest offline SAC Live InA readiness assessment (never claims live connectivity)."""

    design_ready: bool = False
    query_type: str = ""
    has_dimensions: bool = False
    has_measures: bool = False
    currency_unit_semantics_complete: bool = False
    analytical_query_annotations_present: bool = False
    labels_present: bool = False
    parameters_forwarded: bool = False
    aggregation_semantics_safe: bool = False
    activation_performed: bool = False
    sac_connection_tested: bool = False
    findings: List[str] = Field(default_factory=list)
    disclaimer: str = (
        "SAC readiness is an offline design-time assessment only. "
        "Actual SAP activation, ADT syntax check, and SAC Live InA connection were NOT performed."
    )


class CDSValidationReport(BaseModel):
    """Structured static validation report over generated Cube and Consumption DDL."""

    valid: bool = False
    status: Literal["STATIC_VALIDATION_PASSED", "STATIC_VALIDATION_FAILED", "NOT_RUN"] = "NOT_RUN"
    checks_performed: int = 0
    errors: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    cube_valid: bool = False
    consumption_valid: bool = False
    replaces_sap_activation: bool = False
    sap_adt_syntax_check_performed: bool = False


def make_not_run_validation_report(
    *,
    errors: Optional[List[str]] = None,
    warnings: Optional[List[str]] = None,
) -> CDSValidationReport:
    """Create an explicit ``NOT_RUN`` validation report for blocked or failed early returns.

    Never sets ``valid=True`` and never reports static checks as executed when the
    validator did not run.
    """
    return CDSValidationReport(
        valid=False,
        status="NOT_RUN",
        checks_performed=0,
        errors=list(errors or []),
        warnings=list(warnings or []),
        cube_valid=False,
        consumption_valid=False,
        replaces_sap_activation=False,
        sap_adt_syntax_check_performed=False,
    )


class CubeGenerationResult(BaseModel):
    """Output contract for ``CubeCDSGenerator.generate()``."""

    success: bool
    artifact: Optional[GeneratedCDSArtifact] = None
    formula_placements: List[FormulaPlacementEntry] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    errors: List[str] = Field(default_factory=list)


class ConsumptionGenerationResult(BaseModel):
    """Output contract for ``ConsumptionCDSGenerator.generate()``."""

    success: bool
    artifact: Optional[GeneratedCDSArtifact] = None
    formula_placements: List[FormulaPlacementEntry] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    errors: List[str] = Field(default_factory=list)


class CDSGenerationResult(BaseModel):
    """End-to-end Slice 3C generation result for Cube + Consumption CDS artifacts."""

    analytical_model_id: str
    approved_model_hash: str
    model_version: int = 1
    sap_release: str
    cube_cds_name: str = ""
    cube_ddl_source: str = ""
    consumption_cds_name: str = ""
    consumption_ddl_source: str = ""
    generation_status: Literal["GENERATED", "GENERATED_WITH_WARNINGS", "BLOCKED", "FAILED"] = "BLOCKED"
    validation_status: Literal["STATIC_VALIDATION_PASSED", "STATIC_VALIDATION_FAILED", "NOT_RUN"] = "NOT_RUN"
    cube: Optional[CubeGenerationResult] = None
    consumption: Optional[ConsumptionGenerationResult] = None
    validation: CDSValidationReport = Field(default_factory=make_not_run_validation_report)
    formula_placement_report: List[FormulaPlacementEntry] = Field(default_factory=list)
    parameter_propagation_report: List[ParameterPropagationEntry] = Field(default_factory=list)
    sac_readiness: SACReadinessReport = Field(default_factory=SACReadinessReport)
    activation_status: str = "NOT_PERFORMED"
    sac_connection_tested: bool = False
    warnings: List[str] = Field(default_factory=list)
    errors: List[str] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)
