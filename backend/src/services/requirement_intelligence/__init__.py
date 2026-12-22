"""Standalone Requirement Intelligence package for ``cds-agent-domain-wise``.

Phase 1 scope:
- Plain-English business requirement paragraphs
- Excel (.xlsx) uploads
- CSV uploads

PDF and DOCX support are explicitly excluded from Phase 1.
Zero runtime dependency on the external ADLC repository.
"""

from src.services.requirement_intelligence.config import (
    ALLOWED_UPLOAD_EXTENSIONS,
    DEFAULT_CDS_DB_PATH,
    SUPPORTED_S4HANA_RELEASES,
    RequirementIntelligenceConfig,
    get_cds_db_path,
    get_ri_config,
)
from src.services.requirement_intelligence.models import (
    AnalyticalRequirementItem,
    DimensionAnalysis,
    DimensionSpec,
    DiscoveryFieldType,
    DocumentStructure,
    ExcelImportResponse,
    ExcelParsedRow,
    ExcelParseResult,
    InputSourceType,
    MetadataVerificationStatus,
    RequiredFieldPayload,
    RequirementAnalysisResult,
    RequirementInput,
    SAPMetadataCheckResult,
    SAPMetadataValidationSummary,
    SemanticBlueprint,
    SemanticCategory,
    SemanticFieldCandidate,
    SemanticValidationResult,
    StageStatus,
)
from src.services.requirement_intelligence.requirement_analyzer import RequirementAnalyzer
from src.services.requirement_intelligence.sap_metadata_validator import (
    get_catalog_status,
    validate_candidates_against_metadata,
)

__all__ = [
    "ALLOWED_UPLOAD_EXTENSIONS",
    "DEFAULT_CDS_DB_PATH",
    "SUPPORTED_S4HANA_RELEASES",
    "AnalyticalRequirementItem",
    "DimensionAnalysis",
    "DimensionSpec",
    "DiscoveryFieldType",
    "DocumentStructure",
    "ExcelImportResponse",
    "ExcelParsedRow",
    "ExcelParseResult",
    "InputSourceType",
    "MetadataVerificationStatus",
    "RequiredFieldPayload",
    "RequirementAnalysisResult",
    "RequirementAnalyzer",
    "RequirementInput",
    "RequirementIntelligenceConfig",
    "SAPMetadataCheckResult",
    "SAPMetadataValidationSummary",
    "SemanticBlueprint",
    "SemanticCategory",
    "SemanticFieldCandidate",
    "SemanticValidationResult",
    "StageStatus",
    "get_catalog_status",
    "get_cds_db_path",
    "get_ri_config",
    "validate_candidates_against_metadata",
]
