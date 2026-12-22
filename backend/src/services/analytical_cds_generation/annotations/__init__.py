"""Release-aware ABAP CDS annotations registry subpackage."""

from src.services.analytical_cds_generation.annotations.annotations_registry import (
    AnnotationsRegistry,
    get_annotation_rules,
    resolve_aggregation_annotation_name,
    resolve_semantics_currency_required,
)

__all__ = [
    "AnnotationsRegistry",
    "get_annotation_rules",
    "resolve_aggregation_annotation_name",
    "resolve_semantics_currency_required",
]
