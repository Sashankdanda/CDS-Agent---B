"""Standalone data contracts and Analytical Model Representation for Slice 3.

Adaptations from ``cds-code-agent``:
- Preserves core layer/entity/release/compatibility enums and rule schemas.
- Removes S3D-specific defaults and runtime dependencies.
- Reuses ``MetadataVerificationStatus`` from ``requirement_intelligence.models``
  to avoid duplicating existing requirement-intelligence contracts.
"""

from __future__ import annotations

import re
from enum import Enum
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from src.services.requirement_intelligence.models import MetadataVerificationStatus


class VerificationStatus(str, Enum):
    """Verification provenance status for knowledge rules and templates."""

    SAP_VERIFIED = "SAP_VERIFIED"
    DOCUMENTATION_VERIFIED = "DOCUMENTATION_VERIFIED"
    REFERENCE_VERIFIED = "REFERENCE_VERIFIED"
    PROPOSED = "PROPOSED"
    UNSUPPORTED = "UNSUPPORTED"
    UNKNOWN = "UNKNOWN"


class AnalyticalRole(str, Enum):
    """Canonical analytical role for a field inside an analytical model."""

    KEY = "KEY"
    DIMENSION = "DIMENSION"
    TIME_DIMENSION = "TIME_DIMENSION"
    MEASURE = "MEASURE"
    CALCULATED_MEASURE = "CALCULATED_MEASURE"
    CURRENCY_CODE = "CURRENCY_CODE"
    UNIT_OF_MEASURE = "UNIT_OF_MEASURE"
    TEXT = "TEXT"
    ASSOCIATION = "ASSOCIATION"
    TECHNICAL_FIELD = "TECHNICAL_FIELD"
    UNKNOWN = "UNKNOWN"


class AggregationBehavior(str, Enum):
    """Analytical aggregation behavior classification."""

    ADDITIVE = "ADDITIVE"
    SEMI_ADDITIVE = "SEMI_ADDITIVE"
    NON_ADDITIVE = "NON_ADDITIVE"
    DISTINCT_COUNT = "DISTINCT_COUNT"
    FORMULA = "FORMULA"
    NONE = "NONE"


class CDSLayer(str, Enum):
    """VDM / ABAP CDS modeling layers."""

    COMMON = "COMMON"
    BASIC = "BASIC"
    TEXT = "TEXT"
    DIMENSION = "DIMENSION"
    COMPOSITE = "COMPOSITE"
    HELPER = "HELPER"
    UNION = "UNION"
    SNAPSHOT = "SNAPSHOT"
    PRE_AGGREGATION = "PRE_AGGREGATION"
    CUBE = "CUBE"
    CONSUMPTION = "CONSUMPTION"
    DCL = "DCL"


class CDSEntityType(str, Enum):
    """ABAP CDS entity constructs."""

    VIEW_ENTITY = "VIEW_ENTITY"
    DDIC_BASED_VIEW = "DDIC_BASED_VIEW"
    PROJECTION_VIEW = "PROJECTION_VIEW"
    ACCESS_CONTROL = "ACCESS_CONTROL"
    CUSTOM_ENTITY = "CUSTOM_ENTITY"
    UNKNOWN = "UNKNOWN"


class SAPRelease(str, Enum):
    """Supported SAP S/4HANA target releases."""

    S4HANA_2023 = "2023"
    S4HANA_2025 = "2025"


SUPPORTED_RELEASES: tuple[str, ...] = (SAPRelease.S4HANA_2023.value, SAPRelease.S4HANA_2025.value)


class CompatibilityStatus(str, Enum):
    """Release compatibility status for rules, annotations, functions, and templates."""

    SUPPORTED = "SUPPORTED"
    UNSUPPORTED = "UNSUPPORTED"
    CONDITIONAL = "CONDITIONAL"
    DEPRECATED = "DEPRECATED"
    UNKNOWN = "UNKNOWN"
    CONFLICTING_EVIDENCE = "CONFLICTING_EVIDENCE"


class MeasureCategory(str, Enum):
    """Detailed analytical measure / KPI classification."""

    ADDITIVE = "ADDITIVE"
    SEMI_ADDITIVE = "SEMI_ADDITIVE"
    NON_ADDITIVE = "NON_ADDITIVE"
    DISTINCT_COUNT = "DISTINCT_COUNT"
    RATIO = "RATIO"
    PERCENTAGE = "PERCENTAGE"
    RESTRICTED = "RESTRICTED"
    TIME_DEPENDENT = "TIME_DEPENDENT"
    SNAPSHOT = "SNAPSHOT"


class KnowledgeRule(BaseModel):
    """Canonical technical rule entry with provenance and verification status."""

    rule_id: str
    registry: str
    description: str
    applicable_layers: List[CDSLayer] = Field(default_factory=list)
    applicable_entity_types: List[CDSEntityType] = Field(default_factory=list)
    supported_releases: List[str] = Field(default_factory=lambda: ["2023", "2025"])
    required_conditions: List[str] = Field(default_factory=list)
    allowed_values: List[str] = Field(default_factory=list)
    data_type_restrictions: List[str] = Field(default_factory=list)
    dependencies: List[str] = Field(default_factory=list)
    conflicts: List[str] = Field(default_factory=list)
    syntax_template: str = ""
    validation_logic: str = ""
    known_errors: List[str] = Field(default_factory=list)
    correct_examples: List[str] = Field(default_factory=list)
    test_cases: List[str] = Field(default_factory=list)
    verification_status: VerificationStatus = VerificationStatus.DOCUMENTATION_VERIFIED
    evidence_source: str = "SAP ABAP CDS Analytical Modeling Documentation"
    metadata: Dict[str, Any] = Field(default_factory=dict)


class FormulaDefinition(BaseModel):
    """Reusable business formula definition with grain, layer, release, and provenance metadata."""

    formula_id: str
    name: str
    business_definition: str
    required_inputs: List[str]
    input_data_types: Dict[str, List[str]] = Field(default_factory=dict)
    result_type: str
    currency_or_unit_semantics: str
    required_parameters: List[str] = Field(default_factory=list)
    applicable_layer: CDSLayer
    calculation_grain: str
    calculation_stage: str  # ROW_LEVEL_CUBE | POST_AGGREGATION_CONSUMPTION
    aggregation_behavior: str
    zero_denominator_policy: str
    null_handling: str
    supported_syntax: str
    supported_releases: List[str] = Field(default_factory=lambda: ["2023", "2025"])
    known_errors: List[str] = Field(default_factory=list)
    correct_examples: List[str] = Field(default_factory=list)
    invalid_examples: List[str] = Field(default_factory=list)
    test_cases: List[str] = Field(default_factory=list)
    evidence_source: str = "SAP ABAP CDS Analytical Query Documentation"
    verification_status: VerificationStatus = VerificationStatus.DOCUMENTATION_VERIFIED


class FormulaIR(BaseModel):
    """Validated intermediate representation consumed by ``FormulaCompiler``."""

    formula_id: str = Field(min_length=1)
    alias: str = Field(min_length=1)
    operation: Literal[
        "SAFE_DIVIDE",
        "RATIO",
        "PERCENTAGE",
        "SUBTRACT",
        "VARIANCE",
        "DISTINCT_COUNT",
        "SNAPSHOT",
        "DIRECT",
    ] = "SAFE_DIVIDE"
    numerator: str = ""
    denominator: str = ""
    calculation_phase: Literal["ROW_LEVEL", "POST_AGGREGATION"] = "POST_AGGREGATION"
    result_semantics: Literal["DIMENSIONLESS", "AMOUNT", "QUANTITY", "COUNT"] = "DIMENSIONLESS"
    currency_reference: Optional[str] = None
    unit_reference: Optional[str] = None
    numerator_is_currency: bool = False
    denominator_is_currency: bool = False
    required_parameters: List[str] = Field(default_factory=list)
    source_requirement_id: Optional[str] = None


# ------------------------------------------------------------------------------
# Analytical Model Representation (Foundation — no planner or renderer yet)
# ------------------------------------------------------------------------------

_CDS_NAME_RE = re.compile(r"^[A-Za-z_/][A-Za-z0-9_/]{1,29}$")
_CARDINALITY_RE = re.compile(r"^(\*|\d+)(?:\.\.(\*|\d+))?$")
_NON_ADDITIVE_ABAP_TYPES = frozenset({
    "CHAR", "SSTRING", "STRING", "NUMC", "CLNT", "LANG", "RAW",
    "DATS", "TIMS", "UTCLONG", "TIMESTAMP", "CUKY", "UNIT",
})
_FORBIDDEN_SUM_CATEGORIES = frozenset({
    MeasureCategory.RATIO,
    MeasureCategory.PERCENTAGE,
    MeasureCategory.NON_ADDITIVE,
    MeasureCategory.SEMI_ADDITIVE,
    MeasureCategory.DISTINCT_COUNT,
})


def _is_to_many(cardinality: str) -> bool:
    card = (cardinality or "").strip()
    if "*" in card:
        return True
    if ".." in card:
        hi = card.split("..", 1)[1].strip()
        return hi.isdigit() and int(hi) > 1
    return False


class AnalyticalSourceView(BaseModel):
    """One existing SAP CDS view participating in an analytical model."""

    cds_view_name: str = Field(min_length=1)
    alias: str = ""
    role: Literal["PRIMARY", "JOINED", "ASSOCIATED", "MASTER_DATA", "TEXT", "UNION_BRANCH"] = "PRIMARY"
    vdm_layer: Optional[str] = None
    is_parameterized: bool = False
    parameters: List[str] = Field(default_factory=list)
    parameter_types: Dict[str, str] = Field(default_factory=dict)
    verification_status: MetadataVerificationStatus = MetadataVerificationStatus.UNCHECKED

    @field_validator("cds_view_name")
    @classmethod
    def _validate_cds_name(cls, value: str) -> str:
        clean = value.strip().upper()
        if not _CDS_NAME_RE.match(clean):
            raise ValueError(f"Invalid SAP CDS view name '{value}'.")
        return clean


class AnalyticalFieldRef(BaseModel):
    """Key, dimension, currency key, or unit-of-measure field traced to a source CDS view."""

    field_name: str = Field(min_length=1)
    source_cds_view: str = Field(min_length=1)
    source_field: str = Field(min_length=1)
    data_type: str = "UNKNOWN"
    is_key: bool = False
    semantic_role: AnalyticalRole = AnalyticalRole.DIMENSION
    currency_reference: Optional[str] = None
    quantity_reference: Optional[str] = None
    foreign_key_association: Optional[str] = None
    text_association: Optional[str] = None
    label: str = ""
    source_requirement_id: Optional[str] = None
    verification_status: MetadataVerificationStatus = MetadataVerificationStatus.UNCHECKED


class AnalyticalMeasureSpec(BaseModel):
    """Base or calculated measure specification for an analytical Cube."""

    field_name: str = Field(min_length=1)
    source_cds_view: Optional[str] = None
    source_field: Optional[str] = None
    data_type: str = "UNKNOWN"
    aggregation_behavior: AggregationBehavior = AggregationBehavior.ADDITIVE
    aggregation_default: Literal["#SUM", "#MIN", "#MAX", "#NONE", "#FORMULA", "#COUNT_DISTINCT"] = "#SUM"
    measure_category: MeasureCategory = MeasureCategory.ADDITIVE
    currency_reference: Optional[str] = None
    quantity_reference: Optional[str] = None
    expression: Optional[str] = None
    is_calculated: bool = False
    formula_id: Optional[str] = None
    label: str = ""
    source_requirement_id: Optional[str] = None
    verification_status: MetadataVerificationStatus = MetadataVerificationStatus.UNCHECKED


class AnalyticalJoinSpec(BaseModel):
    """Explicit join connecting two existing CDS views inside an analytical model."""

    source_cds_view: str = Field(min_length=1)
    target_cds_view: str = Field(min_length=1)
    alias: str = Field(min_length=1)
    join_type: Literal["INNER", "LEFT OUTER", "LEFT OUTER TO ONE", "RIGHT OUTER", "CROSS"] = "LEFT OUTER"
    on_condition: str = ""
    source_fields: List[str] = Field(default_factory=list)
    target_fields: List[str] = Field(default_factory=list)
    cardinality: str = "0..1"
    verified: bool = False
    fanout_risk: Literal["NONE", "LOW", "MEDIUM", "HIGH", "UNKNOWN"] = "UNKNOWN"


class AnalyticalAssociationSpec(BaseModel):
    """CDS association exposing master-data, text, or dimension links."""

    name: str = Field(min_length=1)
    source_cds_view: str = Field(min_length=1)
    target_cds_view: str = Field(min_length=1)
    cardinality: str = "0..1"
    on_condition: str = ""
    expose: bool = True
    verified_target: bool = False


class AnalyticalParameterSpec(BaseModel):
    """Input parameter declaration and optional forwarding binding."""

    name: str = Field(min_length=1)
    data_type: str = Field(min_length=1)
    purpose: str = ""
    default_value: Optional[str] = None
    source_mappings: Dict[str, str] = Field(default_factory=dict)


class ConsumptionQuerySpec(BaseModel):
    """Consumption-layer analytical query metadata targeting SAC Live InA."""

    query_name: str = Field(min_length=1)
    query_type: Literal["TRANSIENT_ANALYTICAL_QUERY", "CLASSIC_ANALYTICAL_QUERY"] = "TRANSIENT_ANALYTICAL_QUERY"
    expose_dimensions: List[str] = Field(default_factory=list)
    expose_measures: List[str] = Field(default_factory=list)
    kpi_formulas: List[FormulaIR] = Field(default_factory=list)
    default_filters: List[str] = Field(default_factory=list)
    parameters: List[AnalyticalParameterSpec] = Field(default_factory=list)
    sac_live_ina_ready: bool = True


class AnalyticalModelValidationResult(BaseModel):
    """Structured validation outcome for ``AnalyticalModel.validate_model()``."""

    valid: bool
    errors: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class AnalyticalModel(BaseModel):
    """Foundation representation for multi-CDS analytical Cube & Consumption modeling.

    Supports multiple existing SAP CDS views without tying the model to a single
    SAP system ID or duplicating Requirement Intelligence intake payloads.
    """

    model_id: str = ""
    cube_name: str = Field(min_length=1)
    business_domain: str = ""
    business_objective: str = ""
    sap_release: str = Field(default=SAPRelease.S4HANA_2023.value)
    cube_grain: str = ""
    source_views: List[AnalyticalSourceView] = Field(default_factory=list)
    keys: List[AnalyticalFieldRef] = Field(default_factory=list)
    dimensions: List[AnalyticalFieldRef] = Field(default_factory=list)
    currency_references: List[AnalyticalFieldRef] = Field(default_factory=list)
    quantity_references: List[AnalyticalFieldRef] = Field(default_factory=list)
    measures: List[AnalyticalMeasureSpec] = Field(default_factory=list)
    formulas: List[FormulaIR] = Field(default_factory=list)
    joins: List[AnalyticalJoinSpec] = Field(default_factory=list)
    associations: List[AnalyticalAssociationSpec] = Field(default_factory=list)
    parameters: List[AnalyticalParameterSpec] = Field(default_factory=list)
    consumption_query: Optional[ConsumptionQuerySpec] = None
    authorization_check: Literal["#CHECK", "#NOT_REQUIRED", "#PRIVILEGED_ONLY"] = "#CHECK"
    dcl_required: bool = True
    source_requirement_ids: List[str] = Field(default_factory=list)
    analytical_requirements: List[Dict[str, Any]] = Field(default_factory=list)

    @field_validator("sap_release")
    @classmethod
    def _validate_release(cls, value: str) -> str:
        clean = str(value or "").strip()
        if clean not in SUPPORTED_RELEASES:
            raise ValueError(
                f"Unsupported SAP S/4HANA release '{value}'. Supported releases: {', '.join(SUPPORTED_RELEASES)}."
            )
        return clean

    @field_validator("cube_name")
    @classmethod
    def _validate_cube_name(cls, value: str) -> str:
        clean = value.strip().upper()
        if not re.fullmatch(r"[ZY][A-Z0-9_]{2,29}", clean):
            raise ValueError(
                f"Cube name '{value}' must start with Z or Y, be 3-30 characters, and use only A-Z, 0-9, or '_'."
            )
        return clean

    def validate_model(self) -> AnalyticalModelValidationResult:
        """Run foundational structural and semantic consistency checks on the model."""
        errors: List[str] = []
        warnings: List[str] = []

        if not self.source_views:
            errors.append("AnalyticalModel requires at least one source CDS view.")
        if not self.cube_grain.strip():
            errors.append("cube_grain is required to prevent ambiguous aggregation and join fan-out.")

        src_names = {sv.cds_view_name.upper() for sv in self.source_views}
        primary_views = [sv for sv in self.source_views if sv.role == "PRIMARY"]
        if self.source_views and not primary_views:
            warnings.append("No source CDS view is explicitly marked with role='PRIMARY'.")
        elif len(primary_views) > 1:
            warnings.append(
                f"Multiple PRIMARY source views ({[sv.cds_view_name for sv in primary_views]}); "
                "use role='UNION_BRANCH' or explicit joins when combining multi-fact sources."
            )

        # Duplicate projected alias detection
        seen_aliases: Dict[str, str] = {}
        for section, items in (
            ("KEY", self.keys),
            ("DIMENSION", self.dimensions),
            ("CURRENCY_CODE", self.currency_references),
            ("UNIT_OF_MEASURE", self.quantity_references),
            ("MEASURE", self.measures),
        ):
            for item in items:
                low = item.field_name.strip().lower()
                if low in seen_aliases:
                    errors.append(
                        f"Duplicate projected alias '{item.field_name}' ({section} collides with {seen_aliases[low]})."
                    )
                else:
                    seen_aliases[low] = section

        # Source view existence checks for fields
        for fld in self.keys + self.dimensions + self.currency_references + self.quantity_references:
            if fld.source_cds_view.upper() not in src_names:
                errors.append(
                    f"Field '{fld.field_name}' references unknown source CDS view '{fld.source_cds_view}'."
                )

        curr_aliases = {c.field_name.strip().lower() for c in self.currency_references}
        unit_aliases = {u.field_name.strip().lower() for u in self.quantity_references}

        # Measure validation: source ref, aggregation sanity, currency/quantity bindings
        for meas in self.measures:
            if meas.source_cds_view and meas.source_cds_view.upper() not in src_names:
                errors.append(
                    f"Measure '{meas.field_name}' references unknown source CDS view '{meas.source_cds_view}'."
                )
            if not meas.is_calculated and not meas.source_cds_view:
                errors.append(f"Base measure '{meas.field_name}' must specify source_cds_view.")
            if meas.is_calculated and not (meas.expression or meas.formula_id):
                errors.append(f"Calculated measure '{meas.field_name}' requires expression or formula_id.")

            dtype_u = (meas.data_type or "").upper()
            if meas.aggregation_default == "#SUM":
                if dtype_u in _NON_ADDITIVE_ABAP_TYPES:
                    errors.append(
                        f"Measure '{meas.field_name}' cannot use #SUM with non-additive ABAP type '{dtype_u}'."
                    )
                if meas.measure_category in _FORBIDDEN_SUM_CATEGORIES:
                    errors.append(
                        f"Measure '{meas.field_name}' ({meas.measure_category.value}) cannot use #SUM aggregation."
                    )
                if meas.aggregation_behavior in (
                    AggregationBehavior.NON_ADDITIVE,
                    AggregationBehavior.SEMI_ADDITIVE,
                    AggregationBehavior.DISTINCT_COUNT,
                    AggregationBehavior.NONE,
                ):
                    errors.append(
                        f"Measure '{meas.field_name}' with behavior '{meas.aggregation_behavior.value}' cannot use #SUM."
                    )

            if dtype_u == "CURR":
                if not meas.currency_reference:
                    errors.append(f"Currency measure '{meas.field_name}' is missing currency_reference.")
                elif meas.currency_reference.strip().lower() not in curr_aliases:
                    errors.append(
                        f"Currency measure '{meas.field_name}' references unprojected currency '{meas.currency_reference}'."
                    )
            if dtype_u == "QUAN":
                if not meas.quantity_reference:
                    errors.append(f"Quantity measure '{meas.field_name}' is missing quantity_reference.")
                elif meas.quantity_reference.strip().lower() not in unit_aliases:
                    errors.append(
                        f"Quantity measure '{meas.field_name}' references unprojected unit '{meas.quantity_reference}'."
                    )

        # Formula phase guard: post-aggregation formulas belong in Consumption, not Cube
        for formula in self.formulas:
            if formula.calculation_phase == "POST_AGGREGATION":
                errors.append(
                    f"Formula '{formula.alias}' ({formula.formula_id}) is POST_AGGREGATION and belongs in "
                    "consumption_query.kpi_formulas, not Cube-level formulas."
                )

        # Join validation
        has_additive_measures = any(m.aggregation_default == "#SUM" for m in self.measures)
        for join in self.joins:
            if join.source_cds_view.upper() not in src_names or join.target_cds_view.upper() not in src_names:
                errors.append(
                    f"Join '{join.source_cds_view}' -> '{join.target_cds_view}' references an unregistered source view."
                )
            if not join.on_condition.strip():
                errors.append(f"Join '{join.alias}' ({join.target_cds_view}) has an empty ON condition.")
            card_match = _CARDINALITY_RE.match((join.cardinality or "").strip())
            if not card_match:
                errors.append(f"Join '{join.alias}' has invalid cardinality '{join.cardinality}'.")
            if has_additive_measures and not join.verified and "TO ONE" not in join.join_type.upper():
                warnings.append(
                    f"Unverified {join.join_type} join '{join.alias}' with additive #SUM measures risks fan-out duplication."
                )

        # Association validation
        assoc_map = {a.name.strip().lower(): a for a in self.associations}
        for assoc in self.associations:
            if assoc.source_cds_view.upper() not in src_names:
                errors.append(
                    f"Association '{assoc.name}' references unknown source view '{assoc.source_cds_view}'."
                )
            if not _CARDINALITY_RE.match((assoc.cardinality or "").strip()):
                errors.append(f"Association '{assoc.name}' has invalid cardinality '{assoc.cardinality}'.")
            elif not assoc.on_condition.strip():
                errors.append(f"Association '{assoc.name}' has an empty ON condition.")

        for fld in self.keys + self.dimensions:
            for ref in (fld.foreign_key_association, fld.text_association):
                if not ref:
                    continue
                assoc_obj = assoc_map.get(ref.strip().lower())
                if assoc_obj is None:
                    errors.append(f"Field '{fld.field_name}' references undefined association '{ref}'.")
                elif _is_to_many(assoc_obj.cardinality):
                    errors.append(
                        f"Field '{fld.field_name}' references to-many association '{ref}' ([{assoc_obj.cardinality}]); "
                        "FK/text targets must be to-one to prevent measure multiplication."
                    )

        # Consumption query validation
        if self.consumption_query:
            cq = self.consumption_query
            if self.sap_release == SAPRelease.S4HANA_2025.value and cq.query_type == "CLASSIC_ANALYTICAL_QUERY":
                warnings.append(
                    "CLASSIC_ANALYTICAL_QUERY is deprecated on S/4HANA 2025; prefer TRANSIENT_ANALYTICAL_QUERY."
                )
            if cq.query_type == "TRANSIENT_ANALYTICAL_QUERY" and self.authorization_check == "#CHECK" and not self.dcl_required:
                warnings.append(
                    "Transient analytical queries use #NOT_ALLOWED and rely on Cube-level DCL; keep dcl_required=True."
                )

        return AnalyticalModelValidationResult(
            valid=len(errors) == 0,
            errors=errors,
            warnings=warnings,
        )
