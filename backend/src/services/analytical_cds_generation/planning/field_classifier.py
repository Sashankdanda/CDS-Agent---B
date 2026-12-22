"""Evidence-based analytical field classifier for standalone CDS metadata.

Selectively adapted from ``cds-code-agent/backend/app/analysis/field_classifier.py``.
Uses an explicit evidence hierarchy over ``CDSFieldMetadata`` (annotations, ABAP
data types, key flags, currency/unit references, requirement meaning) and refuses
to force conflicting classifications or auto-sum non-additive fields.
"""

from __future__ import annotations

import re
from enum import Enum
from typing import Any, Dict, List, Optional, Set

from pydantic import BaseModel, Field

from src.sap.models import CDSFieldMetadata
from src.services.analytical_cds_generation.models import (
    AggregationBehavior,
    MeasureCategory,
)


class ClassifiedFieldRole(str, Enum):
    """Target classification taxonomy required for Slice 3B analytical planning."""

    KEY = "KEY"
    DIMENSION = "DIMENSION"
    MEASURE = "MEASURE"
    CALCULATED_MEASURE = "CALCULATED_MEASURE"
    TEXT = "TEXT"
    DATE = "DATE"
    CURRENCY = "CURRENCY"
    UNIT = "UNIT"
    TECHNICAL = "TECHNICAL"
    UNRESOLVED = "UNRESOLVED"


class FieldClassificationResult(BaseModel):
    """Detailed analytical classification with evidence and conflict reporting."""

    field_name: str
    role: ClassifiedFieldRole
    aggregation_behavior: AggregationBehavior = AggregationBehavior.NONE
    aggregation_default: str = "#NONE"
    measure_category: Optional[MeasureCategory] = None
    currency_reference: Optional[str] = None
    quantity_reference: Optional[str] = None
    evidence: List[str] = Field(default_factory=list)
    conflicts: List[str] = Field(default_factory=list)
    requires_validation: bool = False


_STRING_OR_CODE_TYPES: Set[str] = {"CHAR", "SSTRING", "STRING", "NUMC", "CLNT", "LANG", "RAW", "LCHR"}
_DATE_TIME_TYPES: Set[str] = {"DATS", "TIMS", "UTCLONG", "TIMESTAMP", "TIMESTAMPL"}
_TECHNICAL_TOKENS: Set[str] = {
    "mandt", "client", "etag", "lastchangeddatetime", "creationdatetime",
    "createdbyuser", "lastchangedbyuser", "sapuuid", "uuid", "changeindicator",
}
_NON_ADDITIVE_TOKENS: Set[str] = {
    "ratio", "percent", "percentage", "pct", "margin", "share",
    "rate", "exchangerate", "factor", "index", "multiplier",
    "price", "unitprice", "netprice", "average", "avg",
}
_SEMI_ADDITIVE_TOKENS: Set[str] = {
    "balance", "stock", "onhand", "openingbalance", "closingbalance",
}
_DISTINCT_COUNT_TOKENS: Set[str] = {"distinctcount", "uniquecount"}
_CATEGORICAL_TOKENS: Set[str] = {
    "organization", "org", "company", "code", "channel", "division",
    "plant", "storagelocation", "location", "customer", "supplier", "vendor",
    "material", "product", "center", "partner", "document", "type", "category",
    "status", "indicator", "flag", "number", "num", "id", "identifier", "key",
    "item", "line", "country", "region", "city", "language", "lang",
}
_DATE_TOKENS: Set[str] = {
    "date", "dat", "datum", "time", "tim", "year", "fiscalyear", "calendaryear",
    "period", "fiscalperiod", "month", "calendarmonth", "quarter", "week", "day",
}
_AMBIGUOUS_MEASURE_TOKENS: Set[str] = {"amount", "amt", "value", "quantity", "qty", "revenue", "cost", "sales", "total"}


def _tokenize(name: str) -> Set[str]:
    parts = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z]|$)|[0-9]+", name or "")
    return {p.lower() for p in parts if p}


def _ann_map(annotations: Dict[str, Any]) -> Dict[str, Any]:
    return {str(k).lower().lstrip("@"): v for k, v in (annotations or {}).items()}


class AnalyticalFieldClassifier:
    """Multi-evidence field classifier preventing unsafe #SUM and preserving conflicts."""

    @classmethod
    def classify(
        cls,
        field: Optional[CDSFieldMetadata] = None,
        *,
        field_name: str = "",
        abap_type: str = "UNKNOWN",
        is_key: bool = False,
        annotations: Optional[Dict[str, Any]] = None,
        requirement_semantic_type: str = "",
        requirement_field_type: str = "",
        is_formula_backed: bool = False,
    ) -> FieldClassificationResult:
        """Classify a CDS field using strict evidence precedence.

        Never forces a decision when evidence conflicts (returns ``UNRESOLVED``).
        Never classifies dates/identifiers/non-additive metrics as ``#SUM``.
        """
        name = (field.alias or field.name) if field is not None else field_name
        dtype = ((field.abap_type if field is not None else abap_type) or "UNKNOWN").upper()
        key_flag = bool(field.is_key) if field is not None else bool(is_key)
        anns = _ann_map(field.annotations if field is not None else (annotations or {}))
        tokens = _tokenize(name)
        name_low = (name or "").lower()
        req_sem = (requirement_semantic_type or "").upper()
        req_ftype = (requirement_field_type or "").upper()

        evidence: List[str] = []
        conflicts: List[str] = []

        explicit_agg = str(anns.get("aggregation.default") or anns.get("defaultaggregation") or "").upper()
        curr_ref = anns.get("semantics.amount.currencycode")
        unit_ref = anns.get("semantics.quantity.unitofmeasure")
        curr_ref_str = str(curr_ref).strip("'\"") if curr_ref else None
        unit_ref_str = str(unit_ref).strip("'\"") if unit_ref else None

        # 0. Explicitly calculated / formula-backed fields
        # Never coerce a physical additive CURR/QUAN column (e.g. BillingQuantity) to #FORMULA
        # when it has no formula backing and no ratio/percentage/price semantics.
        is_physical_additive_qty_or_curr = (
            not is_formula_backed
            and dtype in ("CURR", "QUAN")
            and bool(curr_ref_str or unit_ref_str)
            and not bool(tokens & _NON_ADDITIVE_TOKENS)
            and not bool(tokens & _SEMI_ADDITIVE_TOKENS)
        )
        if (is_formula_backed or req_ftype in ("CALCULATED", "DERIVED")) and not is_physical_additive_qty_or_curr:
            evidence.append("Formula-backed or derived requirement field.")
            is_non_add = bool(tokens & _NON_ADDITIVE_TOKENS) or req_ftype == "CALCULATED"
            cat = (
                MeasureCategory.PERCENTAGE
                if (tokens & {"percent", "percentage", "pct", "margin"})
                else (
                    MeasureCategory.RATIO
                    if (tokens & {"ratio", "price", "average", "avg"})
                    else (MeasureCategory.NON_ADDITIVE if is_non_add else MeasureCategory.ADDITIVE)
                )
            )
            agg_beh = AggregationBehavior.FORMULA if is_non_add else AggregationBehavior.ADDITIVE
            agg_def = "#FORMULA" if is_non_add else "#SUM"
            return FieldClassificationResult(
                field_name=name,
                role=ClassifiedFieldRole.CALCULATED_MEASURE,
                aggregation_behavior=agg_beh,
                aggregation_default=agg_def,
                measure_category=cat,
                currency_reference=curr_ref_str,
                quantity_reference=unit_ref_str,
                evidence=evidence,
                conflicts=conflicts,
                requires_validation=False,
            )

        # 1. Explicit text / language annotations
        if anns.get("semantics.language") is True or str(anns.get("semantics.language", "")).lower() == "true" or dtype == "LANG":
            evidence.append("Language key annotation or ABAP type LANG.")
            if explicit_agg == "#SUM":
                conflicts.append(f"Conflict on '{name}': language key cannot carry #SUM.")
            return FieldClassificationResult(
                field_name=name,
                role=ClassifiedFieldRole.TECHNICAL if explicit_agg != "#SUM" else ClassifiedFieldRole.UNRESOLVED,
                aggregation_behavior=AggregationBehavior.NONE,
                aggregation_default="#NONE",
                evidence=evidence,
                conflicts=conflicts,
                requires_validation=bool(conflicts),
            )

        if anns.get("semantics.text") is True or str(anns.get("semantics.text", "")).lower() == "true":
            evidence.append("Explicit @Semantics.text annotation.")
            if explicit_agg == "#SUM":
                conflicts.append(f"Conflict on '{name}': text field cannot carry #SUM.")
            return FieldClassificationResult(
                field_name=name,
                role=ClassifiedFieldRole.TEXT if not conflicts else ClassifiedFieldRole.UNRESOLVED,
                aggregation_behavior=AggregationBehavior.NONE,
                aggregation_default="#NONE",
                evidence=evidence,
                conflicts=conflicts,
                requires_validation=bool(conflicts),
            )

        # 2. Explicit currency code / unit of measure
        if anns.get("semantics.currencycode") is True or str(anns.get("semantics.currencycode", "")).lower() == "true" or dtype == "CUKY":
            evidence.append("Currency code metadata (CUKY / @Semantics.currencyCode).")
            if explicit_agg == "#SUM":
                conflicts.append(f"Conflict on '{name}': currency code cannot carry #SUM.")
            return FieldClassificationResult(
                field_name=name,
                role=ClassifiedFieldRole.CURRENCY if not conflicts else ClassifiedFieldRole.UNRESOLVED,
                aggregation_behavior=AggregationBehavior.NONE,
                aggregation_default="#NONE",
                evidence=evidence,
                conflicts=conflicts,
                requires_validation=bool(conflicts),
            )

        if anns.get("semantics.unitofmeasure") is True or str(anns.get("semantics.unitofmeasure", "")).lower() == "true" or dtype == "UNIT":
            evidence.append("Unit of measure metadata (UNIT / @Semantics.unitOfMeasure).")
            if explicit_agg == "#SUM":
                conflicts.append(f"Conflict on '{name}': unit code cannot carry #SUM.")
            return FieldClassificationResult(
                field_name=name,
                role=ClassifiedFieldRole.UNIT if not conflicts else ClassifiedFieldRole.UNRESOLVED,
                aggregation_behavior=AggregationBehavior.NONE,
                aggregation_default="#NONE",
                evidence=evidence,
                conflicts=conflicts,
                requires_validation=bool(conflicts),
            )

        # 3. Technical client/audit fields
        if dtype == "CLNT" or name_low in _TECHNICAL_TOKENS:
            evidence.append(f"Technical/client field (type={dtype}).")
            return FieldClassificationResult(
                field_name=name,
                role=ClassifiedFieldRole.TECHNICAL,
                aggregation_behavior=AggregationBehavior.NONE,
                aggregation_default="#NONE",
                evidence=evidence,
            )

        # 4. Date / time fields (strictly BEFORE measure checks)
        has_time_ann = any(k.startswith(("semantics.businessdate", "semantics.systemdate", "semantics.calendar", "semantics.fiscal")) for k in anns)
        if dtype in _DATE_TIME_TYPES or has_time_ann or (tokens & _DATE_TOKENS and dtype not in ("CURR", "QUAN")):
            evidence.append(f"Date/time metadata (type={dtype}).")
            if explicit_agg == "#SUM" or req_sem == "MEASURE":
                conflicts.append(f"Conflict on '{name}': date/period field cannot be treated as an additive MEASURE.")
            return FieldClassificationResult(
                field_name=name,
                role=ClassifiedFieldRole.DATE if not conflicts else ClassifiedFieldRole.UNRESOLVED,
                aggregation_behavior=AggregationBehavior.NONE,
                aggregation_default="#NONE",
                evidence=evidence,
                conflicts=conflicts,
                requires_validation=bool(conflicts),
            )

        # 5. Primary key fields (never additive measures)
        if key_flag:
            evidence.append("Source CDS primary key field.")
            if explicit_agg == "#SUM" or req_sem == "MEASURE":
                conflicts.append(f"Conflict on '{name}': key field cannot be aggregated as an additive MEASURE.")
            return FieldClassificationResult(
                field_name=name,
                role=ClassifiedFieldRole.KEY if not conflicts else ClassifiedFieldRole.UNRESOLVED,
                aggregation_behavior=AggregationBehavior.NONE,
                aggregation_default="#NONE",
                evidence=evidence,
                conflicts=conflicts,
                requires_validation=bool(conflicts),
            )

        # 6. String/code ABAP types (CHAR/NUMC/etc.) cannot be additive measures even if named *Amount/*Value/*Quantity
        if dtype in _STRING_OR_CODE_TYPES:
            evidence.append(f"Non-numeric ABAP type '{dtype}' prevents additive aggregation.")
            if explicit_agg == "#SUM" or curr_ref_str or unit_ref_str:
                conflicts.append(
                    f"Conflict on '{name}': ABAP type '{dtype}' contradicts #SUM/currency/quantity annotation."
                )
            elif req_sem == "MEASURE":
                conflicts.append(
                    f"Conflict on '{name}': requirement marks field as MEASURE, but metadata type is '{dtype}'."
                )
            return FieldClassificationResult(
                field_name=name,
                role=ClassifiedFieldRole.DIMENSION if not conflicts else ClassifiedFieldRole.UNRESOLVED,
                aggregation_behavior=AggregationBehavior.NONE,
                aggregation_default="#NONE",
                evidence=evidence,
                conflicts=conflicts,
                requires_validation=bool(conflicts),
            )

        # 7. Non-additive / semi-additive / distinct-count checks BEFORE additive CURR/QUAN
        if tokens & _DISTINCT_COUNT_TOKENS:
            evidence.append("Distinct count metric must not use #SUM.")
            if explicit_agg == "#SUM":
                conflicts.append(f"Conflict on '{name}': distinct count cannot carry #SUM.")
            return FieldClassificationResult(
                field_name=name,
                role=ClassifiedFieldRole.MEASURE if not conflicts else ClassifiedFieldRole.UNRESOLVED,
                aggregation_behavior=AggregationBehavior.DISTINCT_COUNT,
                aggregation_default="#NONE",
                measure_category=MeasureCategory.DISTINCT_COUNT,
                evidence=evidence,
                conflicts=conflicts,
                requires_validation=True,
            )

        if (tokens & _NON_ADDITIVE_TOKENS) or ("unitprice" in name_low) or ("netprice" in name_low) or ("exchangerate" in name_low):
            evidence.append("Non-additive ratio/percentage/price/rate semantics prohibit #SUM.")
            if explicit_agg == "#SUM":
                conflicts.append(f"Conflict on '{name}': non-additive metric cannot carry #SUM.")
            cat = (
                MeasureCategory.PERCENTAGE
                if (tokens & {"percent", "percentage", "pct", "margin"})
                else (MeasureCategory.RATIO if (tokens & {"ratio", "share", "average", "avg"}) else MeasureCategory.NON_ADDITIVE)
            )
            return FieldClassificationResult(
                field_name=name,
                role=ClassifiedFieldRole.MEASURE if not conflicts else ClassifiedFieldRole.UNRESOLVED,
                aggregation_behavior=AggregationBehavior.NON_ADDITIVE,
                aggregation_default="#NONE",
                measure_category=cat,
                currency_reference=curr_ref_str,
                quantity_reference=unit_ref_str,
                evidence=evidence,
                conflicts=conflicts,
                requires_validation=True,
            )

        if tokens & _SEMI_ADDITIVE_TOKENS:
            evidence.append("Semi-additive balance/stock measure prohibits blind #SUM.")
            return FieldClassificationResult(
                field_name=name,
                role=ClassifiedFieldRole.MEASURE,
                aggregation_behavior=AggregationBehavior.SEMI_ADDITIVE,
                aggregation_default="#NONE",
                measure_category=MeasureCategory.SEMI_ADDITIVE,
                currency_reference=curr_ref_str,
                quantity_reference=unit_ref_str,
                evidence=evidence,
                requires_validation=True,
            )

        # 8. Verified CURR / QUAN measures
        if dtype == "CURR" or curr_ref_str:
            evidence.append(f"Verified monetary measure metadata (type={dtype}, currency_ref={curr_ref_str}).")
            if req_sem == "DIMENSION":
                conflicts.append(f"Conflict on '{name}': CURR field requested as DIMENSION.")
            agg_beh = AggregationBehavior.NONE if explicit_agg == "#NONE" else AggregationBehavior.ADDITIVE
            return FieldClassificationResult(
                field_name=name,
                role=ClassifiedFieldRole.MEASURE if not conflicts else ClassifiedFieldRole.UNRESOLVED,
                aggregation_behavior=agg_beh,
                aggregation_default="#NONE" if agg_beh == AggregationBehavior.NONE else "#SUM",
                measure_category=MeasureCategory.ADDITIVE if agg_beh == AggregationBehavior.ADDITIVE else MeasureCategory.NON_ADDITIVE,
                currency_reference=curr_ref_str,
                evidence=evidence,
                conflicts=conflicts,
                requires_validation=bool(conflicts) or not bool(curr_ref_str),
            )

        if dtype == "QUAN" or unit_ref_str:
            evidence.append(f"Verified quantity measure metadata (type={dtype}, unit_ref={unit_ref_str}).")
            if req_sem == "DIMENSION":
                conflicts.append(f"Conflict on '{name}': QUAN field requested as DIMENSION.")
            agg_beh = AggregationBehavior.NONE if explicit_agg == "#NONE" else AggregationBehavior.ADDITIVE
            return FieldClassificationResult(
                field_name=name,
                role=ClassifiedFieldRole.MEASURE if not conflicts else ClassifiedFieldRole.UNRESOLVED,
                aggregation_behavior=agg_beh,
                aggregation_default="#NONE" if agg_beh == AggregationBehavior.NONE else "#SUM",
                measure_category=MeasureCategory.ADDITIVE if agg_beh == AggregationBehavior.ADDITIVE else MeasureCategory.NON_ADDITIVE,
                quantity_reference=unit_ref_str,
                evidence=evidence,
                conflicts=conflicts,
                requires_validation=bool(conflicts) or not bool(unit_ref_str),
            )

        # 9. Categorical dimensions by token (when type is unknown/non-CURR/non-QUAN)
        if tokens & _CATEGORICAL_TOKENS:
            evidence.append("Categorical dimension token classification.")
            if explicit_agg == "#SUM":
                conflicts.append(f"Conflict on '{name}': categorical dimension carries #SUM.")
            return FieldClassificationResult(
                field_name=name,
                role=ClassifiedFieldRole.DIMENSION if not conflicts else ClassifiedFieldRole.UNRESOLVED,
                aggregation_behavior=AggregationBehavior.NONE,
                aggregation_default="#NONE",
                evidence=evidence,
                conflicts=conflicts,
                requires_validation=bool(conflicts),
            )

        # 10. Explicit #SUM on numeric type with no conflicting evidence
        if explicit_agg == "#SUM" and dtype in ("DEC", "DECFLOAT16", "DECFLOAT34", "INT1", "INT2", "INT4", "INT8", "FLTP"):
            evidence.append(f"Numeric type '{dtype}' with explicit @Aggregation.default: #SUM.")
            return FieldClassificationResult(
                field_name=name,
                role=ClassifiedFieldRole.MEASURE,
                aggregation_behavior=AggregationBehavior.ADDITIVE,
                aggregation_default="#SUM",
                measure_category=MeasureCategory.ADDITIVE,
                evidence=evidence,
            )

        # 11. Never assume measure solely from name containing Amount/Value/Quantity without metadata backing
        if dtype == "UNKNOWN" or (tokens & _AMBIGUOUS_MEASURE_TOKENS):
            evidence.append(
                f"Insufficient metadata backing (type={dtype}); name tokens alone cannot authorize MEASURE/#SUM."
            )
            return FieldClassificationResult(
                field_name=name,
                role=ClassifiedFieldRole.UNRESOLVED,
                aggregation_behavior=AggregationBehavior.NONE,
                aggregation_default="#NONE",
                evidence=evidence,
                requires_validation=True,
            )

        evidence.append("Conservative default: classified as DIMENSION (no additive measure evidence).")
        return FieldClassificationResult(
            field_name=name,
            role=ClassifiedFieldRole.DIMENSION,
            aggregation_behavior=AggregationBehavior.NONE,
            aggregation_default="#NONE",
            evidence=evidence,
        )
