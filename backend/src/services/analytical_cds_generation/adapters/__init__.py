"""Adapters bridging standalone Requirement Intelligence and CDS Discovery into Slice 3B planning."""

from src.services.analytical_cds_generation.adapters.multi_cds_adapter import (
    AdaptedFieldMapping,
    AdaptedMultiCDSBundle,
    AdaptedSourceView,
    FieldMatchType,
    MultiCDSAdapter,
)

__all__ = [
    "AdaptedFieldMapping",
    "AdaptedMultiCDSBundle",
    "AdaptedSourceView",
    "FieldMatchType",
    "MultiCDSAdapter",
]
