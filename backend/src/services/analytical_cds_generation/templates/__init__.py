"""Template metadata contract registry and selector subpackage."""

from src.services.analytical_cds_generation.templates.template_registry import (
    TemplateRegistry,
    TemplateSelector,
    TemplateSpec,
    build_default_templates,
)

__all__ = [
    "TemplateRegistry",
    "TemplateSelector",
    "TemplateSpec",
    "build_default_templates",
]
