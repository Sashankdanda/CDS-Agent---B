"""S/4HANA 2023 & 2025 compatibility subpackage."""

from src.services.analytical_cds_generation.compatibility.compatibility_engine import (
    CDS_OBJECT_TYPE_MATRIX,
    EXPRESSION_CONTEXT_MATRIX,
    CompatibilityEngine,
)
from src.services.analytical_cds_generation.compatibility.release_context import (
    ReleaseContext,
    ReleaseContextService,
)

__all__ = [
    "CDS_OBJECT_TYPE_MATRIX",
    "EXPRESSION_CONTEXT_MATRIX",
    "CompatibilityEngine",
    "ReleaseContext",
    "ReleaseContextService",
]
