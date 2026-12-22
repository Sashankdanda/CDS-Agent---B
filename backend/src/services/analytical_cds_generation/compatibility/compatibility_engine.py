"""Standalone S/4HANA 2023 & 2025 compatibility engine.

Selectively adapted from ``cds-code-agent/backend/app/knowledge/compatibility_engine.py``.
Decoupled from external JSON knowledge loaders so it executes completely standalone.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from src.services.analytical_cds_generation.models import (
    CompatibilityStatus,
    SUPPORTED_RELEASES,
)


CDS_OBJECT_TYPE_MATRIX: Dict[str, Dict[str, Any]] = {
    "BASIC_VIEW": {
        "object_type": "BASIC_VIEW",
        "cds_layer": "BASIC",
        "supported_definition_syntax": "define view entity <NAME> [with parameters ...] as select from <SOURCE>",
        "forbidden_annotations": ["@Analytics.dataCategory: #CUBE", "@Analytics.query: true", "@OData.publish", "@Datasphere.*"],
        "parameter_support": True,
        "association_support": True,
        "join_support": True,
        "union_support": False,
        "release_support": {"2023": "SUPPORTED", "2025": "SUPPORTED"},
    },
    "TEXT_VIEW": {
        "object_type": "TEXT_VIEW",
        "cds_layer": "TEXT",
        "supported_definition_syntax": "define view entity <NAME> as select from <TEXT_TABLE>",
        "forbidden_annotations": ["@Analytics.dataCategory: #CUBE", "@Analytics.query: true", "@Aggregation.default"],
        "release_support": {"2023": "SUPPORTED", "2025": "SUPPORTED"},
    },
    "DIMENSION_VIEW": {
        "object_type": "DIMENSION_VIEW",
        "cds_layer": "DIMENSION",
        "supported_definition_syntax": "define view entity <NAME> as select from <MASTER_SOURCE>",
        "forbidden_annotations": ["@Analytics.dataCategory: #CUBE", "@Analytics.query: true", "@Aggregation.default: #SUM"],
        "release_support": {"2023": "SUPPORTED", "2025": "SUPPORTED"},
    },
    "COMPOSITE_VIEW": {
        "object_type": "COMPOSITE_VIEW",
        "cds_layer": "COMPOSITE",
        "supported_definition_syntax": "define view entity <NAME> as select from <BASIC_OR_COMPOSITE>",
        "forbidden_annotations": ["@Analytics.query: true", "@OData.publish", "@Datasphere.*"],
        "join_support": True,
        "union_support": True,
        "release_support": {"2023": "SUPPORTED", "2025": "SUPPORTED"},
    },
    "CUBE_VIEW": {
        "object_type": "CUBE_VIEW",
        "cds_layer": "CUBE",
        "supported_definition_syntax": "@VDM.viewType: #COMPOSITE @Analytics.dataCategory: #CUBE define view entity <NAME>",
        "forbidden_annotations": ["@Analytics.query: true", "@AnalyticsDetails.query.formula", "@OData.publish", "@Datasphere.*"],
        "join_support": True,
        "union_support": True,
        "aggregation_support": True,
        "release_support": {"2023": "SUPPORTED", "2025": "SUPPORTED"},
    },
    "VIEW_ENTITY": {
        "object_type": "VIEW_ENTITY",
        "cds_layer": "ALL_ENTITY",
        "forbidden_annotations": ["@AbapCatalog.sqlViewName", "@DefaultAggregation"],
        "release_support": {"2023": "SUPPORTED", "2025": "SUPPORTED"},
    },
    "CLASSIC_VIEW": {
        "object_type": "CLASSIC_VIEW",
        "cds_layer": "ALL_CLASSIC",
        "forbidden_annotations": ["provider contract analytical_query", "define transient view entity"],
        "release_support": {"2023": "CONDITIONAL", "2025": "DEPRECATED"},
    },
    "CLASSIC_ANALYTICAL_QUERY": {
        "object_type": "CLASSIC_ANALYTICAL_QUERY",
        "cds_layer": "CONSUMPTION",
        "mandatory_header_annotations": ["@AbapCatalog.sqlViewName", "@Analytics.query: true", "@VDM.viewType: #CONSUMPTION"],
        "forbidden_annotations": ["provider contract analytical_query", "define transient view entity", "@Datasphere.*"],
        "release_support": {"2023": "SUPPORTED", "2025": "DEPRECATED"},
    },
    "TRANSIENT_ANALYTICAL_QUERY": {
        "object_type": "TRANSIENT_ANALYTICAL_QUERY",
        "cds_layer": "CONSUMPTION",
        "mandatory_header_annotations": ["@AccessControl.authorizationCheck: #NOT_ALLOWED"],
        "recommended_header_annotations": [
            "@EndUserText.label",
            "@VDM.viewType: #CONSUMPTION",
            "@ObjectModel.modelingPattern: #ANALYTICAL_QUERY",
            "@ObjectModel.supportedCapabilities: [#ANALYTICAL_QUERY]",
        ],
        "forbidden_annotations": [
            "@AbapCatalog.sqlViewName",
            "@DefaultAggregation",
            "@Analytics.dataCategory: #CUBE",
            "@Analytics.query: true",
            "@AnalyticsDetails.query.formula",
            "@Datasphere.*",
        ],
        "release_support": {"2023": "SUPPORTED", "2025": "SUPPORTED"},
    },
    "ANALYTICAL_PROJECTION_VIEW": {
        "object_type": "ANALYTICAL_PROJECTION_VIEW",
        "cds_layer": "CONSUMPTION",
        "mandatory_header_annotations": ["@AccessControl.authorizationCheck: #NOT_ALLOWED"],
        "forbidden_annotations": [
            "@AbapCatalog.sqlViewName",
            "@Analytics.dataCategory: #CUBE",
            "@Analytics.query: true",
            "@AnalyticsDetails.query.formula",
            "@Datasphere.*",
        ],
        "release_support": {"2023": "SUPPORTED", "2025": "SUPPORTED"},
    },
    "DCL_ACCESS_CONTROL": {
        "object_type": "DCL_ACCESS_CONTROL",
        "cds_layer": "DCL",
        "forbidden_annotations": ["@VDM.*", "@Analytics.*", "@Aggregation.*"],
        "release_support": {"2023": "SUPPORTED", "2025": "SUPPORTED"},
    },
}


EXPRESSION_CONTEXT_MATRIX: Dict[str, Dict[str, Any]] = {
    "NDIV0": {
        "ANALYTICAL_FORMULA_ANNOTATION": {
            "2023": "SUPPORTED",
            "2025": "CONDITIONAL",
            "note": "Valid ONLY inside classic @Analytics.query: true formula string (deprecated in 2025).",
        },
        "ABAP_CDS_SELECT_LIST": {
            "2023": "UNSUPPORTED",
            "2025": "UNSUPPORTED",
            "note": "NDIV0 is NOT an ABAP SQL scalar function.",
        },
        "ANALYTICAL_PROJECTION_EXPRESSION": {
            "2023": "UNSUPPORTED",
            "2025": "UNSUPPORTED",
            "note": "Use ratio_of( portion => ..., total => ... ) instead.",
        },
    },
    "RATIO_OF": {
        "TRANSIENT_ANALYTICAL_QUERY": {"2023": "SUPPORTED", "2025": "SUPPORTED"},
        "ANALYTICAL_PROJECTION_VIEW": {"2023": "SUPPORTED", "2025": "SUPPORTED"},
        "CLASSIC_ANALYTICAL_QUERY": {"2023": "UNSUPPORTED", "2025": "UNSUPPORTED"},
        "ABAP_CDS_SELECT_LIST": {"2023": "UNSUPPORTED", "2025": "UNSUPPORTED"},
    },
    "INLINE_PROJECTION_FORMULA": {
        "TRANSIENT_ANALYTICAL_QUERY": {"2023": "SUPPORTED", "2025": "SUPPORTED"},
        "ANALYTICAL_PROJECTION_VIEW": {"2023": "SUPPORTED", "2025": "SUPPORTED"},
        "CUBE_VIEW": {"2023": "UNSUPPORTED", "2025": "UNSUPPORTED"},
    },
    "CURR_TO_DECFLOAT_AMOUNT": {
        "ABAP_CDS_SELECT_LIST": {"2023": "CONDITIONAL", "2025": "SUPPORTED"},
        "ANALYTICAL_PROJECTION_EXPRESSION": {"2023": "SUPPORTED", "2025": "SUPPORTED"},
        "ANALYTICAL_FORMULA_ANNOTATION": {"2023": "UNSUPPORTED", "2025": "UNSUPPORTED"},
    },
    "GET_NUMERIC_VALUE": {
        "ABAP_CDS_SELECT_LIST": {"2023": "CONDITIONAL", "2025": "CONDITIONAL"},
        "ANALYTICAL_PROJECTION_EXPRESSION": {"2023": "CONDITIONAL", "2025": "CONDITIONAL"},
        "ANALYTICAL_FORMULA_ANNOTATION": {"2023": "UNSUPPORTED", "2025": "UNSUPPORTED"},
    },
    "EXCEPTION_AGGREGATION_COUNT_DISTINCT": {
        "TRANSIENT_ANALYTICAL_QUERY": {"2023": "SUPPORTED", "2025": "SUPPORTED"},
        "CLASSIC_ANALYTICAL_QUERY": {"2023": "SUPPORTED", "2025": "DEPRECATED"},
        "CUBE_VIEW": {"2023": "UNSUPPORTED", "2025": "UNSUPPORTED"},
    },
    "CALCULATED_UNIT": {
        "CUBE_VIEW": {"2023": "UNSUPPORTED", "2025": "UNSUPPORTED"},
        "TRANSIENT_ANALYTICAL_QUERY": {"2023": "SUPPORTED", "2025": "SUPPORTED"},
    },
}


class CompatibilityEngine:
    """Release compatibility checker for S/4HANA 2023 and 2025."""

    @staticmethod
    def is_supported_release(release: str) -> bool:
        return str(release or "").strip() in SUPPORTED_RELEASES

    @staticmethod
    def list_object_types() -> List[Dict[str, Any]]:
        return list(CDS_OBJECT_TYPE_MATRIX.values())

    @staticmethod
    def get_object_type_spec(object_type: str) -> Optional[Dict[str, Any]]:
        key = (object_type or "").strip().upper()
        alias_map = {
            "BASIC": "BASIC_VIEW",
            "TEXT": "TEXT_VIEW",
            "DIMENSION": "DIMENSION_VIEW",
            "COMPOSITE": "COMPOSITE_VIEW",
            "HELPER": "COMPOSITE_VIEW",
            "CUBE": "CUBE_VIEW",
            "ANALYTICAL_CUBE": "CUBE_VIEW",
            "CONSUMPTION": "TRANSIENT_ANALYTICAL_QUERY",
            "CONSUMPTION_QUERY": "TRANSIENT_ANALYTICAL_QUERY",
            "TRANSIENT_VIEW_ENTITY": "TRANSIENT_ANALYTICAL_QUERY",
            "PROJECTION_VIEW": "ANALYTICAL_PROJECTION_VIEW",
            "DDIC_BASED_VIEW": "CLASSIC_VIEW",
            "DCL": "DCL_ACCESS_CONTROL",
        }
        return CDS_OBJECT_TYPE_MATRIX.get(alias_map.get(key, key))

    @classmethod
    def check_object_type_compatibility(cls, object_type: str, release: str = "2023") -> Dict[str, Any]:
        rel = str(release or "").strip()
        if rel not in SUPPORTED_RELEASES:
            return {
                "object_type": object_type,
                "release": rel,
                "status": CompatibilityStatus.UNSUPPORTED.value,
                "compatible": False,
                "reason": f"Unsupported SAP S/4HANA release '{rel}'. Supported: {', '.join(SUPPORTED_RELEASES)}.",
            }
        spec = cls.get_object_type_spec(object_type)
        if not spec:
            return {
                "object_type": object_type,
                "release": rel,
                "status": CompatibilityStatus.UNKNOWN.value,
                "compatible": False,
                "reason": f"Object type '{object_type}' is not in CDS_OBJECT_TYPE_MATRIX.",
            }
        rel_status = spec.get("release_support", {}).get(rel, "UNKNOWN")
        compatible = rel_status in ("SUPPORTED", "CONDITIONAL", "DEPRECATED")
        return {
            "object_type": spec["object_type"],
            "release": rel,
            "status": rel_status,
            "compatible": compatible,
            "warning": (
                f"{spec['object_type']} is DEPRECATED on S/4HANA {rel}; prefer modern view entity / analytical projection."
                if rel_status == "DEPRECATED"
                else ""
            ),
            "reason": "" if compatible else f"{spec['object_type']} is {rel_status} on S/4HANA {rel}.",
            "spec": spec,
        }

    @classmethod
    def check_expression_context(cls, expression: str, context: str, release: str = "2023") -> Dict[str, Any]:
        rel = str(release or "").strip()
        if rel not in SUPPORTED_RELEASES:
            return {
                "expression": expression,
                "context": context,
                "release": rel,
                "status": CompatibilityStatus.UNSUPPORTED.value,
                "reason": f"Unsupported SAP S/4HANA release '{rel}'.",
            }
        expr_entry = EXPRESSION_CONTEXT_MATRIX.get((expression or "").strip().upper())
        if not expr_entry:
            return {
                "expression": expression,
                "context": context,
                "release": rel,
                "status": CompatibilityStatus.UNKNOWN.value,
                "reason": f"No verified matrix entry for '{expression}'.",
            }
        ctx_entry = expr_entry.get((context or "").strip().upper())
        if not ctx_entry:
            return {
                "expression": expression,
                "context": context,
                "release": rel,
                "status": CompatibilityStatus.UNKNOWN.value,
                "reason": f"No verified entry for '{expression}' in context '{context}'.",
            }
        return {
            "expression": expression.upper(),
            "context": context.upper(),
            "release": rel,
            "status": ctx_entry.get(rel, CompatibilityStatus.UNKNOWN.value),
            "note": ctx_entry.get("note", ""),
        }

    @classmethod
    def check_query_type_compatibility(cls, query_type: str, release: str = "2023") -> Dict[str, Any]:
        rel = str(release or "").strip()
        if rel not in SUPPORTED_RELEASES:
            return {
                "query_type": query_type,
                "release": rel,
                "status": CompatibilityStatus.UNSUPPORTED.value,
                "reason": f"Unsupported SAP S/4HANA release '{rel}'.",
            }
        qt = (query_type or "").strip().upper()
        if qt in ("TRANSIENT_ANALYTICAL_QUERY_PROJECTION", "TRANSIENT_ANALYTICAL_QUERY", "ANALYTICAL_PROJECTION_VIEW"):
            return {
                "query_type": qt,
                "release": rel,
                "status": CompatibilityStatus.SUPPORTED.value,
                "reason": "Transient analytical projection views (provider contract analytical_query) are supported in 2023 and 2025.",
            }
        if qt in ("CLASSIC_ANALYTICAL_QUERY_DDIC_VIEW", "CLASSIC_ANALYTICAL_QUERY"):
            status = CompatibilityStatus.DEPRECATED if rel == "2025" else CompatibilityStatus.CONDITIONAL
            return {
                "query_type": qt,
                "release": rel,
                "status": status.value,
                "reason": "Classic DDIC analytical queries are deprecated in favor of transient analytical projection views.",
            }
        return {
            "query_type": qt,
            "release": rel,
            "status": CompatibilityStatus.UNKNOWN.value,
            "reason": f"Unknown query type '{qt}'.",
        }
