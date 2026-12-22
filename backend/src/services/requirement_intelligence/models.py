"""Pydantic data contracts for the standalone Requirement Intelligence pipeline.

Strictly separates:
- Semantic suggestions (heuristic/dictionary/LLM proposals)
- SAP metadata validation results (verified exclusively against ``sap_cds.db``
  or read-only SAP ADT)

``RequiredFieldPayload`` remains backward-compatible with
``CDSDiscoveryService.run_discovery()``.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


class InputSourceType(str, Enum):
    """Phase 1 supported requirement input channels."""

    PLAIN_TEXT = "PLAIN_TEXT"
    XLSX = "XLSX"
    CSV = "CSV"


class DiscoveryFieldType(str, Enum):
    """Field classification vocabulary consumed by CDSDiscoveryService."""

    DIRECT = "DIRECT"
    DERIVED = "DERIVED"
    CALCULATED = "CALCULATED"
    AGGREGATED = "AGGREGATED"
    FILTER_CONDITION = "FILTER/CONDITION"


class SemanticCategory(str, Enum):
    """11-category semantic classification aligned with ADLC semantic design."""

    BUSINESS_MEASURE = "BusinessMeasure"
    CALCULATED_MEASURE = "CalculatedMeasure"
    BUSINESS_DIMENSION = "BusinessDimension"
    TIME_DIMENSION = "TimeDimension"
    TECHNICAL_DIMENSION = "TechnicalDimension"
    CALCULATION_DEPENDENCY = "CalculationDependency"
    CONFIGURATION_PARAMETER = "ConfigurationParameter"
    ANALYTICAL_REQUIREMENT = "AnalyticalRequirement"
    EXTERNAL_REQUIREMENT = "ExternalRequirement"
    UNRESOLVED_ITEM = "UnresolvedItem"
    INVALID_EXTRACTION = "InvalidExtraction"


class MetadataVerificationStatus(str, Enum):
    """Authoritative verification state for any suggested SAP object/field.

    LLM- or dictionary-generated names MUST default to ``REQUIRES_VALIDATION``
    or ``UNCHECKED`` until confirmed by actual SAP metadata.
    """

    VERIFIED_IN_CATALOG = "VERIFIED_IN_CATALOG"
    VERIFIED_IN_ADT = "VERIFIED_IN_ADT"
    PARTIAL = "PARTIAL"
    REQUIRES_VALIDATION = "REQUIRES_VALIDATION"
    NOT_FOUND = "NOT_FOUND"
    UNCHECKED = "UNCHECKED"


class StageStatus(BaseModel):
    """Execution status for an individual pipeline stage."""

    stage: str
    status: Literal["completed", "scaffolded", "skipped", "failed"]
    detail: str = ""


class RequirementInput(BaseModel):
    """Normalized input handed into ``RequirementAnalyzer``."""

    requirement: str = Field(default="", description="Plain-English business requirement text.")
    business_domains: List[str] = Field(default_factory=list, description="Optional user-selected domains.")
    source_type: InputSourceType = Field(default=InputSourceType.PLAIN_TEXT)
    source_filename: Optional[str] = Field(default=None)
    tabular_rows: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Optional normalized rows parsed from .xlsx or .csv (numeric, boolean, and null cells accepted).",
    )
    use_llm_enrichment: bool = Field(
        default=False,
        description="Reserved flag for optional Gemini enrichment (always validated against SAP metadata).",
    )


class ExcelParsedRow(BaseModel):
    """Canonical representation of one imported Excel (.xlsx) or CSV row."""

    req_number: str = ""
    req_details: str = ""
    system_to_get: str = ""
    kpi_details: str = ""
    kpi_conditions: str = ""
    dashboard_count_pages: str = ""
    sme: str = ""
    source_requirement_id: Optional[str] = Field(
        default=None,
        description="Exact requirement ID from source file when provided; never fabricated.",
    )
    source_sheet: Optional[str] = Field(
        default=None,
        description="Worksheet name for .xlsx inputs (None for .csv).",
    )
    source_row_number: Optional[int] = Field(
        default=None,
        description="1-indexed row number in the original CSV/XLSX sheet.",
    )
    extra_columns: Dict[str, str] = Field(default_factory=dict)


class ExcelParseResult(BaseModel):
    """Output contract for Excel (.xlsx) / CSV parsing."""

    filename: str
    source_type: Literal["XLSX", "CSV"]
    headers: List[str] = Field(default_factory=list)
    sheet_names: List[str] = Field(default_factory=list)
    selected_sheet: Optional[str] = None
    rows: List[ExcelParsedRow] = Field(default_factory=list)
    row_count: int = 0
    warnings: List[str] = Field(default_factory=list)


class DocumentSection(BaseModel):
    """Typed structural block extracted from requirement text or spreadsheets."""

    section_type: str
    text: str


class DocumentStructure(BaseModel):
    """Output contract for ``document_analyzer``."""

    detected_sections: List[str] = Field(default_factory=list)
    in_scope_text: str = ""
    section_blocks: List[DocumentSection] = Field(default_factory=list)
    explicit_kpis: List[Dict[str, Any]] = Field(default_factory=list)
    explicit_field_mappings: List[Dict[str, Any]] = Field(default_factory=list)
    explicit_sources: List[Dict[str, str]] = Field(default_factory=list)
    explicit_cds_views: List[str] = Field(default_factory=list)
    explicit_tables: List[str] = Field(default_factory=list)
    out_of_scope: List[str] = Field(default_factory=list)
    optional_extensions: List[str] = Field(default_factory=list)
    external_dependencies: List[str] = Field(default_factory=list)
    configuration_parameters: List[Dict[str, str]] = Field(default_factory=list)


class SemanticFieldCandidate(BaseModel):
    """Proposed business/technical field prior to actual SAP metadata validation."""

    name: str
    concept: str = ""
    semantic_type: Literal["MEASURE", "DIMENSION", "REQUIREMENT"] = "REQUIREMENT"
    classification: str = ""
    primary_category: SemanticCategory = SemanticCategory.UNRESOLVED_ITEM
    suggested_sap_table: Optional[str] = None
    suggested_sap_field: Optional[str] = None
    suggested_cds_view: Optional[str] = None
    suggested_cds_field: Optional[str] = None
    aggregation: Optional[str] = None
    currency_or_unit: Optional[str] = None
    formula: Optional[str] = None
    numerator: Optional[str] = None
    denominator: Optional[str] = None
    data_grain: Optional[str] = None
    kpi_id: Optional[str] = None
    scope: str = "In-Scope"
    source_sap_fields: List[str] = Field(default_factory=list)
    variants: List[str] = Field(default_factory=list)
    underlying_concepts: List[str] = Field(default_factory=list)
    calculation_approach: str = ""
    origin: str = "deterministic"  # e.g., deterministic, document_explicit, dictionary_suggested, inferred, llm_proposed
    evidence: str = ""
    validation_note: str = ""
    source_requirement_id: Optional[str] = None
    source_requirement_ids: List[str] = Field(default_factory=list)
    req_number: Optional[str] = None
    source_sheet: Optional[str] = None
    source_row_number: Optional[int] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)
    verification_status: MetadataVerificationStatus = MetadataVerificationStatus.UNCHECKED


class DimensionSpec(BaseModel):
    """Dimension specification produced by ``dimension_extractor``."""

    name: str
    category: str = "Business Dimension"
    time_basis: Optional[str] = None
    primary_sap_table: Optional[str] = None
    primary_sap_field: Optional[str] = None
    alternative_mappings: List[Dict[str, str]] = Field(default_factory=list)
    suggested_cds_view: Optional[str] = None
    suggested_cds_element: Optional[str] = None
    business_aliases: List[str] = Field(default_factory=list)
    associated_measures: List[str] = Field(default_factory=list)
    business_purpose: str = ""
    data_grain: str = ""
    mandatory_or_optional: str = "Optional"
    is_supporting: bool = False
    requirement_origin: str = "Explicitly Extracted"
    validation_breakdown: Dict[str, str] = Field(default_factory=dict)
    verification_status: MetadataVerificationStatus = MetadataVerificationStatus.UNCHECKED
    validation_note: str = ""
    source_requirement_id: Optional[str] = None
    source_requirement_ids: List[str] = Field(default_factory=list)
    req_number: Optional[str] = None
    source_sheet: Optional[str] = None
    source_row_number: Optional[int] = None


class AnalyticalRequirementItem(BaseModel):
    """Structured analytical intent preserved distinctly from physical CDS fields."""

    name: str
    original_text: str = ""
    requirement_type: str = "Analytical Requirement"
    classification: str = "Analytical Requirement"
    primary_category: str = SemanticCategory.ANALYTICAL_REQUIREMENT.value
    source_requirement_id: Optional[str] = None
    source_requirement_ids: List[str] = Field(default_factory=list)
    req_number: Optional[str] = None
    source_sheet: Optional[str] = None
    source_row_number: Optional[int] = None
    domain: Optional[str] = None
    domains: List[str] = Field(default_factory=list)
    kpi_conditions: str = ""
    related_kpis: List[str] = Field(default_factory=list)
    related_dimensions: List[str] = Field(default_factory=list)
    ranking_details: Optional[Dict[str, Any]] = None
    drill_down_details: Optional[Dict[str, Any]] = None
    comparison_details: Optional[Dict[str, Any]] = None
    filter_details: Optional[Dict[str, Any]] = None
    aging_intervals: List[str] = Field(default_factory=list)
    suggested_sap_table: Optional[str] = None
    suggested_sap_field: Optional[str] = None
    evidence: str = ""
    validation_note: str = ""
    verification_status: MetadataVerificationStatus = MetadataVerificationStatus.REQUIRES_VALIDATION


class SemanticBlueprint(BaseModel):
    """Output contract for ``sap_semantic_mapper`` (suggestions only)."""

    domain: str = ""
    domains: List[str] = Field(default_factory=list)
    detected_tables: List[str] = Field(default_factory=list)
    detected_views: List[str] = Field(default_factory=list)
    measures: List[SemanticFieldCandidate] = Field(default_factory=list)
    calculated_measures: List[SemanticFieldCandidate] = Field(default_factory=list)
    dimensions: List[SemanticFieldCandidate] = Field(default_factory=list)
    time_dimensions: List[SemanticFieldCandidate] = Field(default_factory=list)
    filters: List[SemanticFieldCandidate] = Field(default_factory=list)
    ranking_requirements: List[SemanticFieldCandidate] = Field(default_factory=list)
    drill_down_requirements: List[SemanticFieldCandidate] = Field(default_factory=list)
    supporting_tables: List[str] = Field(default_factory=list)
    supporting_joins: List[Dict[str, Any]] = Field(default_factory=list)


class DimensionAnalysis(BaseModel):
    """Output contract for ``dimension_extractor``."""

    business_dimensions: List[DimensionSpec] = Field(default_factory=list)
    supporting_dimensions: List[DimensionSpec] = Field(default_factory=list)
    measure_to_dimension_map: List[Dict[str, Any]] = Field(default_factory=list)


class SemanticValidationResult(BaseModel):
    """Output contract for ``semantic_validator``."""

    validated_measures: List[SemanticFieldCandidate] = Field(default_factory=list)
    validated_dimensions: List[SemanticFieldCandidate] = Field(default_factory=list)
    technical_dependencies: List[Dict[str, Any]] = Field(default_factory=list)
    configuration_parameters: List[Dict[str, Any]] = Field(default_factory=list)
    analytical_requirements: List[Dict[str, Any]] = Field(default_factory=list)
    external_requirements: List[Dict[str, Any]] = Field(default_factory=list)
    optional_requirements: List[Dict[str, Any]] = Field(default_factory=list)
    reclassified_items: List[Dict[str, str]] = Field(default_factory=list)
    removed_invalid_items: List[Dict[str, str]] = Field(default_factory=list)
    merged_duplicates: List[Dict[str, Any]] = Field(default_factory=list)
    unresolved_items: List[Dict[str, Any]] = Field(default_factory=list)
    requirement_coverage_report: Dict[str, Any] = Field(default_factory=dict)


class SAPMetadataCheckResult(BaseModel):
    """Independent SAP metadata validation outcome for one field candidate."""

    field_name: str
    origin: str = "deterministic"
    status: MetadataVerificationStatus = MetadataVerificationStatus.REQUIRES_VALIDATION
    suggested_sap_table: Optional[str] = None
    suggested_sap_field: Optional[str] = None
    verified_cds_view: Optional[str] = None
    verified_cds_field: Optional[str] = None
    validation_source: str = "none"  # none | sqlite_catalog | live_adt
    s4hana_release: str = ""
    note: str = ""


class SAPMetadataValidationSummary(BaseModel):
    """Aggregate outcome from ``sap_metadata_validator``."""

    catalog_available: bool = False
    catalog_path: str = ""
    live_adt_checked: bool = False
    s4hana_release: str = ""
    verified_count: int = 0
    partial_count: int = 0
    requires_validation_count: int = 0
    not_found_count: int = 0
    results: List[SAPMetadataCheckResult] = Field(default_factory=list)


class RequiredFieldPayload(BaseModel):
    """Downstream field object compatible with ``CDSDiscoveryService.run_discovery()``.

    Core discovery keys: ``name``, ``variants``, ``field_type``,
    ``underlying_concepts``, ``calculation_approach``.
    Additional enrichment keys preserve semantic & verification provenance.
    """

    name: str
    variants: List[str] = Field(default_factory=list)
    field_type: DiscoveryFieldType = DiscoveryFieldType.DIRECT
    underlying_concepts: List[str] = Field(default_factory=list)
    calculation_approach: str = ""
    concept: str = ""
    semantic_type: Optional[Literal["MEASURE", "DIMENSION", "REQUIREMENT"]] = None
    classification: str = ""
    suggested_sap_table: Optional[str] = None
    suggested_sap_field: Optional[str] = None
    verified_cds_view: Optional[str] = None
    verified_cds_field: Optional[str] = None
    verification_status: MetadataVerificationStatus = MetadataVerificationStatus.REQUIRES_VALIDATION
    origin: str = "deterministic"
    evidence: str = ""
    validation_note: str = ""
    source_requirement_id: Optional[str] = None
    source_requirement_ids: List[str] = Field(default_factory=list)
    req_number: Optional[str] = None
    source_sheet: Optional[str] = None
    source_row_number: Optional[int] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class RequirementAnalysisResult(BaseModel):
    """Response contract for ``POST /api/v1/requirements/analyze``."""

    status: Literal["foundation_ready", "completed", "partial"] = "completed"
    source_type: InputSourceType = InputSourceType.PLAIN_TEXT
    s4hana_release: str = ""
    domain: str = ""
    domains: List[str] = Field(default_factory=list)
    domain_counts: Dict[str, int] = Field(default_factory=dict)
    entities: List[str] = Field(default_factory=list)
    entity_inventory: List[Dict[str, Any]] = Field(default_factory=list)
    detected_tables: List[str] = Field(default_factory=list)
    detected_views: List[str] = Field(default_factory=list)
    required_fields: List[RequiredFieldPayload] = Field(default_factory=list)
    kpi_catalog_details: List[Dict[str, Any]] = Field(default_factory=list)
    dashboard_pages: str = ""
    out_of_scope: List[str] = Field(default_factory=list)
    optional_extensions: List[str] = Field(default_factory=list)
    external_dependencies: List[str] = Field(default_factory=list)
    configuration_parameters: List[Dict[str, Any]] = Field(default_factory=list)
    requirement_results: List[Dict[str, Any]] = Field(default_factory=list)
    completeness_validation: Dict[str, Any] = Field(default_factory=dict)
    document_structure: DocumentStructure = Field(default_factory=DocumentStructure)
    semantic_blueprint: SemanticBlueprint = Field(default_factory=SemanticBlueprint)
    dimension_analysis: DimensionAnalysis = Field(default_factory=DimensionAnalysis)
    semantic_validation: SemanticValidationResult = Field(default_factory=SemanticValidationResult)
    metadata_validation: SAPMetadataValidationSummary = Field(default_factory=SAPMetadataValidationSummary)
    stages: List[StageStatus] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    llm_enrichment_used: bool = False


class ExcelImportResponse(BaseModel):
    """Response contract for ``POST /api/v1/requirements/import-excel``."""

    filename: str
    source_type: Literal["XLSX", "CSV"]
    headers: List[str] = Field(default_factory=list)
    sheet_names: List[str] = Field(default_factory=list)
    selected_sheet: Optional[str] = None
    rows: List[ExcelParsedRow] = Field(default_factory=list)
    row_count: int = 0
    warnings: List[str] = Field(default_factory=list)
    analysis: RequirementAnalysisResult
