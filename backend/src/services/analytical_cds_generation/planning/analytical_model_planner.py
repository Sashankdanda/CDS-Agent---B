"""Analytical Model Planner orchestrating Slice 3B planning and validation.

Converts:
1. ``RequirementAnalysisResult`` (from existing Requirement Intelligence)
2. Multiple discovered ``CDSViewMetadata`` objects (from existing CDS Discovery)

Into a validated ``AnalyticalPlanResult`` wrapping an ``AnalyticalModel``.

Strictly planning & validation only — does NOT generate CDS DDL or perform
SAP ADT calls / activations.
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Dict, List, Optional, Set

from pydantic import BaseModel, Field

from src.config import get_settings
from src.sap.models import CDSViewMetadata
from src.services.analytical_cds_generation.adapters.multi_cds_adapter import (
    AdaptedAnalyticalRequirement,
    AdaptedFieldMapping,
    AdaptedMultiCDSBundle,
    AdaptedSourceView,
    FieldMatchType,
    MultiCDSAdapter,
)
from src.services.analytical_cds_generation.compatibility.compatibility_engine import (
    CompatibilityEngine,
)
from src.services.analytical_cds_generation.formulas.formula_compiler import (
    FormulaCompiler,
    _extract_bare_identifiers,
)
from src.services.analytical_cds_generation.formulas.formula_registry import FormulaRegistry
from src.services.analytical_cds_generation.models import (
    AggregationBehavior,
    AnalyticalAssociationSpec,
    AnalyticalFieldRef,
    AnalyticalJoinSpec,
    AnalyticalMeasureSpec,
    AnalyticalModel,
    AnalyticalModelValidationResult,
    AnalyticalParameterSpec,
    AnalyticalRole,
    AnalyticalSourceView,
    ConsumptionQuerySpec,
    FormulaIR,
    MeasureCategory,
    SUPPORTED_RELEASES,
)
from src.services.analytical_cds_generation.parameters.parameter_dependency_planner import (
    ParameterDependencyPlanner,
)
from src.services.analytical_cds_generation.planning.association_closure import (
    AssociationClosureReport,
    AssociationDependencyResolver,
)
from src.services.analytical_cds_generation.planning.field_classifier import (
    AnalyticalFieldClassifier,
    ClassifiedFieldRole,
    FieldClassificationResult,
)
from src.services.analytical_cds_generation.planning.grain_validator import (
    GrainValidationReport,
    GrainValidator,
)
from src.services.analytical_cds_generation.planning.relationship_discovery import (
    DiscoveredRelationship,
    RelationshipDiscoveryReport,
    RelationshipDiscoveryService,
    RelationshipType,
)
from src.services.requirement_intelligence.models import (
    MetadataVerificationStatus,
    RequirementAnalysisResult,
)


class FormulaCheckResult(BaseModel):
    """Formula registry & compiler compatibility check for one KPI formula."""

    formula_id: str
    alias: str
    compatible: bool
    strategy: str = ""
    target_layer: str = "CONSUMPTION"
    errors: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    missing_operands: List[str] = Field(default_factory=list)
    candidate_operands: Dict[str, List[str]] = Field(default_factory=dict)
    missing_parameters: List[str] = Field(default_factory=list)


class AnalyticalPlanResult(BaseModel):
    """Complete Slice 3B planning result (never contains rendered DDL)."""

    plan_id: str
    status: str  # PLANNED | PLANNED_WITH_WARNINGS | REQUIRES_VALIDATION | BLOCKED
    model_version: int = 1
    sap_release: str
    analytical_model: Optional[AnalyticalModel] = None
    model_validation: Optional[AnalyticalModelValidationResult] = None
    adapter_bundle: AdaptedMultiCDSBundle
    field_classifications: List[FieldClassificationResult] = Field(default_factory=list)
    relationship_report: RelationshipDiscoveryReport = Field(default_factory=RelationshipDiscoveryReport)
    association_closure: AssociationClosureReport = Field(default_factory=AssociationClosureReport)
    grain_report: GrainValidationReport = Field(default_factory=GrainValidationReport)
    formula_checks: List[FormulaCheckResult] = Field(default_factory=list)
    parameter_errors: List[str] = Field(default_factory=list)
    unresolved_fields: List[AdaptedFieldMapping] = Field(default_factory=list)
    analytical_requirements: List[AdaptedAnalyticalRequirement] = Field(default_factory=list)
    blocking_reasons: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    evidence_summary: Dict[str, Any] = Field(default_factory=dict)
    plan_hash: Optional[str] = None
    requires_human_approval: bool = True


_AUTO_FORMULA_SPECS: Dict[str, tuple[str, str, str]] = {
    # formula_id: (operation, calculation_phase, result_semantics)
    "FORMULA_GROSS_PROFIT": ("SUBTRACT", "ROW_LEVEL", "AMOUNT"),
    "FORMULA_MARGIN": ("SUBTRACT", "ROW_LEVEL", "AMOUNT"),
    "FORMULA_TARGET_GAP": ("SUBTRACT", "ROW_LEVEL", "AMOUNT"),
    "FORMULA_VARIANCE": ("VARIANCE", "ROW_LEVEL", "AMOUNT"),
    "FORMULA_GROSS_MARGIN_PCT": ("PERCENTAGE", "POST_AGGREGATION", "DIMENSIONLESS"),
    "FORMULA_REVENUE_TO_COST_RATIO": ("PERCENTAGE", "POST_AGGREGATION", "DIMENSIONLESS"),
    "FORMULA_AVG_SELLING_PRICE": ("RATIO", "POST_AGGREGATION", "QUANTITY"),
    "FORMULA_AVG_INVOICE_VALUE": ("RATIO", "POST_AGGREGATION", "AMOUNT"),
    "FORMULA_YOY_GROWTH_PCT": ("PERCENTAGE", "POST_AGGREGATION", "DIMENSIONLESS"),
    "FORMULA_TARGET_ATTAINMENT_PCT": ("PERCENTAGE", "POST_AGGREGATION", "DIMENSIONLESS"),
    "FORMULA_VARIANCE_PCT": ("PERCENTAGE", "POST_AGGREGATION", "DIMENSIONLESS"),
    "FORMULA_PERCENTAGE": ("PERCENTAGE", "POST_AGGREGATION", "DIMENSIONLESS"),
    "FORMULA_RATIO": ("RATIO", "POST_AGGREGATION", "DIMENSIONLESS"),
    "FORMULA_AVERAGE": ("RATIO", "POST_AGGREGATION", "DIMENSIONLESS"),
    "FORMULA_SAFE_DIVISION": ("SAFE_DIVIDE", "ROW_LEVEL", "DIMENSIONLESS"),
    "FORMULA_DISTINCT_COUNT": ("DISTINCT_COUNT", "POST_AGGREGATION", "COUNT"),
}

_QUALIFIED_REF_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\b")
_PROJECTION_REF_RE = re.compile(r"\$projection\.([A-Za-z_][A-Za-z0-9_]*)\b", re.IGNORECASE)


def _extract_source_parameters(raw_params: List[Dict[str, Any]]) -> tuple[List[str], Dict[str, str]]:
    """Extract deduplicated canonical parameter names and actual SAP data types without inventing types."""
    names: List[str] = []
    types: Dict[str, str] = {}
    canon_by_low: Dict[str, str] = {}

    for entry in raw_params or []:
        if not isinstance(entry, dict):
            continue
        pname = str(entry.get("name") or entry.get("parameter_name") or "").strip()
        if not pname:
            continue
        ptype = str(entry.get("data_type") or entry.get("type") or "").strip()
        pl = pname.lower()
        if pl not in canon_by_low:
            canon_by_low[pl] = pname
            names.append(pname)
        canon = canon_by_low[pl]
        if ptype and canon not in types:
            types[canon] = ptype

    return names, types


def _build_planner_field_context(
    source_views: List[AnalyticalSourceView],
    keys: List[AnalyticalFieldRef],
    dims: List[AnalyticalFieldRef],
    currs: List[AnalyticalFieldRef],
    units: List[AnalyticalFieldRef],
    measures: List[AnalyticalMeasureSpec],
) -> tuple[Set[str], Dict[str, str], Set[str], Dict[str, Dict[str, Optional[str]]]]:
    """Build available fields, qualifier map, qualified-path set, and operand metadata map."""
    primary = next((sv for sv in source_views if sv.role == "PRIMARY"), source_views[0] if source_views else None)
    primary_u = primary.cds_view_name.upper() if primary else ""
    alias_by_view: Dict[str, str] = {}
    for sv in source_views:
        alias_by_view[sv.cds_view_name.upper()] = sv.alias or (
            "Source" if sv.role == "PRIMARY" else f"_{re.sub(r'[^A-Za-z0-9]', '', sv.cds_view_name)[:16]}"
        )

    available: Set[str] = set()
    qmap: Dict[str, str] = {}
    qmap_low: Set[str] = set()
    known_qualified_low: Set[str] = set()
    operand_meta: Dict[str, Dict[str, Optional[str]]] = {}

    def _add_item(
        view_name: str,
        field_name: str,
        source_field: str,
        data_type: str,
        currency_ref: Optional[str] = None,
        quantity_ref: Optional[str] = None,
    ) -> None:
        if not field_name:
            return
        alias = alias_by_view.get((view_name or "").upper(), "Source")
        src_fld = source_field or field_name
        qualified = f"{alias}.{src_fld}"
        available.add(field_name)
        if src_fld:
            available.add(src_fld)
        known_qualified_low.add(qualified.lower())
        if view_name:
            known_qualified_low.add(f"{view_name}.{src_fld}".lower())
            known_qualified_low.add(f"{view_name}.{field_name}".lower())
        known_qualified_low.add(f"{alias}.{field_name}".lower())
        for key in (field_name, src_fld):
            if key and key.lower() not in qmap_low:
                qmap_low.add(key.lower())
                qmap[key] = qualified
        meta = {
            "field_name": field_name,
            "source_cds_view": view_name,
            "source_field": src_fld,
            "data_type": (data_type or "").upper(),
            "currency_reference": currency_ref,
            "quantity_reference": quantity_ref,
        }
        operand_meta.setdefault(field_name.lower(), meta)
        if src_fld:
            operand_meta.setdefault(src_fld.lower(), meta)

    entries: List[tuple[str, str, str, str, Optional[str], Optional[str]]] = []
    for f in keys + dims + currs + units:
        entries.append((f.source_cds_view, f.field_name, f.source_field, f.data_type, f.currency_reference, f.quantity_reference))
    for m in measures:
        if m.source_cds_view and m.source_field:
            entries.append((m.source_cds_view, m.field_name, m.source_field, m.data_type, m.currency_reference, m.quantity_reference))

    for e in [x for x in entries if (x[0] or "").upper() == primary_u]:
        _add_item(*e)
    for e in [x for x in entries if (x[0] or "").upper() != primary_u]:
        _add_item(*e)

    return available, qmap, known_qualified_low, operand_meta


def _extract_formula_dependencies(
    fir: FormulaIR,
    candidate_aliases_low: Dict[str, str],
    base_fields_low: Set[str],
) -> List[str]:
    """Return canonical aliases of other candidate formulas referenced by ``fir``."""
    deps: List[str] = []
    for expr in (fir.numerator, fir.denominator):
        if not expr:
            continue
        for tok in _extract_bare_identifiers(expr):
            tl = tok.lower()
            if tl in candidate_aliases_low and tl not in base_fields_low:
                canon = candidate_aliases_low[tl]
                if canon not in deps:
                    deps.append(canon)
        for m in _PROJECTION_REF_RE.finditer(expr):
            tl = m.group(1).lower()
            if tl in candidate_aliases_low and tl not in base_fields_low:
                canon = candidate_aliases_low[tl]
                if canon not in deps:
                    deps.append(canon)
    return deps


def _validate_qualified_refs(
    fir: FormulaIR,
    known_qualified_low: Set[str],
    available_fields_low: Set[str],
) -> List[str]:
    """Validate explicit ``Alias.Field`` and ``$projection.Field`` references during planning."""
    errs: List[str] = []
    for expr in (fir.numerator, fir.denominator):
        if not expr:
            continue
        cleaned = re.sub(r"'[^']*'", " ", expr)
        for pm in _PROJECTION_REF_RE.finditer(cleaned):
            pf = pm.group(1)
            if pf.lower() not in available_fields_low:
                errs.append(f"Formula '{fir.formula_id}' ('{fir.alias}') references unresolved projection field '$projection.{pf}'.")
        cleaned_no_sys = re.sub(r"\$[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z0-9_]+", " ", cleaned)
        for qm in _QUALIFIED_REF_RE.finditer(cleaned_no_sys):
            full = f"{qm.group(1)}.{qm.group(2)}"
            if full.lower() not in known_qualified_low:
                errs.append(f"Formula '{fir.formula_id}' ('{fir.alias}') references unresolved qualified field '{full}'.")
    return errs


_OP_REVENUE_KEYS = ("revenue", "netamount", "netrevenue", "salesamount", "netsales", "totalnetamount")
_OP_COST_KEYS = ("costamount", "totalcost", "costofgoodssold", "cogs", "wavwr", "cost")
_OP_PROFIT_KEYS = ("grossprofit", "grossprofitamount", "marginamount")
_OP_ORDER_KEY_TOKENS = ("salesorder", "ordernumber", "vbeln", "purchaseorder", "ebeln")
_OP_INVOICE_KEY_TOKENS = ("billingdocument", "invoicedocument", "supplierinvoice")
_OP_CUSTOMER_KEY_TOKENS = ("soldtoparty", "customer", "businesspartner", "kunnr")
_OP_PRODUCT_KEY_TOKENS = ("material", "product", "matnr")
_OP_TIME_TOKENS = ("fiscalyear", "fiscalperiod", "fiscalyearperiod", "calendaryear", "calendarmonth", "postingdate", "billingdocumentdate", "billingdate")
_OP_PRIOR_KEYS = ("prioryear", "previousyear", "prevyear", "pyrevenue", "pyamount")
_OP_CURR_KEYS = ("currentyear", "curryear", "cyrevenue", "cyamount")


def _norm_ident(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (value or "").lower())


def _find_operand_candidates(
    operand_meta: Dict[str, Dict[str, Optional[str]]],
    derived_meta: Dict[str, Dict[str, Optional[str]]],
    role: str,
) -> List[Dict[str, Optional[str]]]:
    """Conservatively discover mapped physical/derived field candidates for a KPI operand role.

    NEVER treats ``GrossAmount`` as Revenue without explicit evidence.
    """
    seen_fields: Set[str] = set()
    hits: List[Dict[str, Optional[str]]] = []

    for src_map in (derived_meta, operand_meta):
        for _k, meta in src_map.items():
            fname = str(meta.get("field_name") or _k).strip()
            fnorm = _norm_ident(fname)
            if not fname or fname.lower() in seen_fields:
                continue
            dtype = str(meta.get("data_type") or "").upper()
            matched = False

            if role == "Revenue":
                # Explicitly exclude GrossAmount, cost, profit, tax, and ratio/pct fields
                matched = (
                    "grossamount" not in fnorm
                    and not any(bad in fnorm for bad in ("cost", "cogs", "profit", "tax", "pct", "percent", "ratio"))
                    and any(tok in fnorm for tok in _OP_REVENUE_KEYS)
                    and dtype in ("CURR", "DEC", "DECFLOAT34", "FLTP", "UNKNOWN", "")
                )
            elif role == "Cost":
                matched = (
                    not any(bad in fnorm for bad in ("profit", "revenue", "pct", "percent", "ratio", "center"))
                    and any(tok in fnorm for tok in _OP_COST_KEYS)
                    and dtype in ("CURR", "DEC", "DECFLOAT34", "FLTP", "UNKNOWN", "")
                )
            elif role == "GrossProfit":
                matched = (
                    not any(bad in fnorm for bad in ("pct", "percent", "ratio"))
                    and any(tok in fnorm for tok in _OP_PROFIT_KEYS)
                    and dtype in ("CURR", "DEC", "DECFLOAT34", "FLTP", "UNKNOWN", "")
                )
            elif role == "OrderKey":
                matched = (
                    any(tok in fnorm for tok in _OP_ORDER_KEY_TOKENS)
                    and "item" not in fnorm
                    and "amount" not in fnorm
                    and "quantity" not in fnorm
                    and "date" not in fnorm
                )
            elif role == "InvoiceKey":
                matched = (
                    any(tok in fnorm for tok in _OP_INVOICE_KEY_TOKENS)
                    and "item" not in fnorm
                    and "amount" not in fnorm
                    and "date" not in fnorm
                )
            elif role == "CustomerKey":
                matched = (
                    any(tok in fnorm for tok in _OP_CUSTOMER_KEY_TOKENS)
                    and not any(bad in fnorm for bad in ("group", "classification", "name", "text", "address", "country", "city", "region", "project", "hierarchy", "date", "amount"))
                )
            elif role == "ProductKey":
                matched = (
                    any(tok in fnorm for tok in _OP_PRODUCT_KEY_TOKENS)
                    and not any(bad in fnorm for bad in ("group", "type", "category", "text", "description", "name", "hierarchy", "date", "amount"))
                )
            elif role == "Quantity":
                matched = (
                    dtype == "QUAN"
                    or any(tok in fnorm for tok in ("billingquantity", "orderquantity", "quantity", "fkimg", "kwmeng", "menge"))
                ) and "unit" not in fnorm
            elif role == "TimePeriod":
                matched = dtype == "DATS" or any(tok in fnorm for tok in _OP_TIME_TOKENS)
            elif role == "PriorYearKPI":
                matched = any(tok in fnorm for tok in _OP_PRIOR_KEYS)
            elif role == "CurrentPeriodKPI":
                matched = any(tok in fnorm for tok in _OP_CURR_KEYS)

            if matched:
                seen_fields.add(fname.lower())
                hits.append(meta)

    return hits


def _format_operand_candidates(hits: List[Dict[str, Optional[str]]]) -> List[str]:
    out: List[str] = []
    for h in hits:
        v = str(h.get("source_cds_view") or "").strip()
        f = str(h.get("field_name") or "").strip()
        if f:
            out.append(f"{v}.{f}" if v else f)
    return out


def _describe_unmapped_kpi(cc: Any, operand_meta: Dict[str, Dict[str, Optional[str]]], derived_meta: Dict[str, Dict[str, Optional[str]]]) -> tuple[str, str, List[str], Dict[str, List[str]]]:
    """Produce precise diagnostics for KPIs without an unambiguous registered formula mapping.

    Returns ``(formula_id_tag, message, missing_operands, candidate_operands)``.
    """
    norm = _norm_ident(cc.name)
    # Average Order Value must NEVER be conflated with ordinary row average (FORMULA_AVERAGE)
    if any(k in norm for k in ("averageordervalue", "avgordervalue", "aov")):
        rev_hits = _find_operand_candidates(operand_meta, derived_meta, "Revenue")
        ord_hits = _find_operand_candidates(operand_meta, derived_meta, "OrderKey")
        cand_map = {
            "Revenue": _format_operand_candidates(rev_hits),
            "DistinctOrderCount": _format_operand_candidates(ord_hits),
        }
        missing: List[str] = []
        if not rev_hits:
            missing.append("Revenue (verified net revenue amount — GrossAmount is not assumed)")
        if not ord_hits:
            missing.append("DistinctOrderCount (SalesOrder / Order header key for #COUNT_DISTINCT)")
        if not missing:
            missing.append("Explicit FormulaIR contract (Aggregated Revenue / Distinct Order Count)")
        msg = (
            f"KPI '{cc.name}' requires Average Order Value = Aggregated Revenue / Distinct Order Count "
            "(#COUNT_DISTINCT over order header key), NOT an ordinary average (FORMULA_AVERAGE). "
            f"Missing/unconfirmed: {', '.join(missing)} (REQUIRES_VALIDATION)."
        )
        return "UNMAPPED_AOV", msg, missing, cand_map

    # Open / Cleared Items monitoring KPIs require explicit snapshot/status definition
    if any(k in norm for k in ("opencleared", "openitem", "cleareditem", "monitoropen")):
        date_hits = _find_operand_candidates(operand_meta, derived_meta, "TimePeriod")
        cand_map = {
            "PostingDate / ClearingDate": _format_operand_candidates(date_hits),
            "AmountOrCountMeasure": [],
        }
        missing = [
            "ClearingDate & PostingDate (or ClearingStatus indicator)",
            "Target measure (open/cleared amount with currency reference or distinct item count)",
            "Key-date parameter (P_KeyDate) and explicit open vs cleared business rule",
        ]
        msg = (
            f"Calculated candidate '{cc.name}' has no unambiguous registered formula mapping and cannot "
            "be forced onto an unrelated formula (such as FORMULA_SNAPSHOT). Define whether this KPI is "
            "a key-date open/cleared amount snapshot, item count, or status filter, and supply explicit "
            "operands (PostingDate, ClearingDate/ClearingStatus, Amount/Count measure, P_KeyDate) "
            "(REQUIRES_VALIDATION)."
        )
        return "UNMAPPED", msg, missing, cand_map

    # Generic unsupported calculated KPI
    hint = f" Declared formula context: '{cc.formula}'." if getattr(cc, "formula", None) else ""
    msg = (
        f"Calculated candidate '{cc.name}' has no unambiguous registered formula mapping; "
        f"provide an explicit FormulaIR (REQUIRES_VALIDATION).{hint}"
    )
    return "UNMAPPED", msg, ["Explicit FormulaIR and operand mapping"], {}


def _build_evidence_summary(sources: List[AdaptedSourceView]) -> Dict[str, Any]:
    """Summarize exact metadata provenance honestly (never claiming live ADT for local data)."""
    per_view: List[Dict[str, Any]] = []
    live_count = 0
    local_count = 0
    for s in sources:
        ev = (s.evidence_source or "").strip() or "UNSPECIFIED"
        ev_u = ev.upper()
        is_live = s.verification_status == MetadataVerificationStatus.VERIFIED_IN_ADT or ev_u.startswith("SAP_ADT") or ev_u in ("LIVE_SAP_ADT", "LIVE_ADT")
        if is_live:
            live_count += 1
        else:
            local_count += 1
        per_view.append({
            "cds_view_name": s.view_name,
            "evidence_source": ev,
            "verification_status": s.verification_status.value if hasattr(s.verification_status, "value") else str(s.verification_status),
            "live_adt_verified": is_live,
        })
    all_live = bool(per_view) and live_count == len(per_view)
    return {
        "source_views": per_view,
        "live_adt_verified_count": live_count,
        "local_or_unverified_count": local_count,
        "all_live_adt_verified": all_live,
        "uses_local_metadata": local_count > 0,
        "disclaimer": (
            "All source CDS views carry live SAP ADT metadata."
            if all_live
            else "One or more source CDS views rely on local catalog/DDL metadata and have NOT been verified against live SAP ADT."
        ),
    }


def _derive_formula_ir_from_candidate(
    cc: Any,
    rec: Any,
    operand_meta: Dict[str, Dict[str, Optional[str]]],
    derived_meta: Dict[str, Dict[str, Optional[str]]],
    available_param_names: Optional[Set[str]] = None,
) -> tuple[Optional[FormulaIR], Optional[Dict[str, Any]]]:
    """Deterministically map a ``SemanticFieldCandidate`` to an authoritative ``FormulaIR``.

    Uses explicit operands first. For a narrow subset of unambiguous contracts
    (Gross Profit, Gross Margin %), attempts safe resolution solely from mapped
    physical CDS fields (never assuming ``GrossAmount`` is Revenue). Never guesses
    missing operands, never forces ``FORMULA_AVERAGE`` onto Average Order Value,
    and keeps ambiguous or incomplete KPIs as ``REQUIRES_VALIDATION`` with exact
    missing/candidate operand diagnostics.

    Returns ``(FormulaIR, None)`` on success or ``(None, diag_dict)`` on failure.
    """
    spec = _AUTO_FORMULA_SPECS.get(rec.formula_id)
    if spec is None:
        cand_map_ytd: Dict[str, List[str]] = {}
        missing_ops_ytd = list(getattr(rec, "required_inputs", []) or [])
        if rec.formula_id == "FORMULA_YTD":
            rev_hits = _find_operand_candidates(operand_meta, derived_meta, "Revenue")
            time_hits = _find_operand_candidates(operand_meta, derived_meta, "TimePeriod")
            cand_map_ytd = {
                "Measure": _format_operand_candidates(rev_hits),
                "TimePeriod": _format_operand_candidates(time_hits),
            }
            if rev_hits:
                missing_ops_ytd = [m for m in missing_ops_ytd if m.lower() != "measure"]
        return None, {
            "message": (
                f"KPI '{cc.name}' matched '{rec.formula_id}', which requires an explicit FormulaIR "
                "definition rather than automatic inference."
            ),
            "missing_operands": missing_ops_ytd,
            "candidate_operands": cand_map_ytd,
            "missing_parameters": list(getattr(rec, "required_parameters", []) or []),
        }
    op, phase, sem = spec
    num = str(cc.numerator or "").strip()
    den = str(cc.denominator or "").strip()
    params_low = {p.lower() for p in (available_param_names or set())}
    missing_params = [
        p for p in (getattr(rec, "required_parameters", None) or [])
        if p.lower() not in params_low
    ]

    # When explicit operands are absent, perform conservative candidate discovery
    if (op == "DISTINCT_COUNT" and not num) or (op != "DISTINCT_COUNT" and (not num or not den)):
        cand_map: Dict[str, List[str]] = {}
        missing_ops: List[str] = []

        if rec.formula_id in ("FORMULA_GROSS_PROFIT", "FORMULA_MARGIN"):
            rev_hits = _find_operand_candidates(operand_meta, derived_meta, "Revenue")
            cost_hits = _find_operand_candidates(operand_meta, derived_meta, "Cost")
            cand_map = {
                "Revenue": _format_operand_candidates(rev_hits),
                "Cost": _format_operand_candidates(cost_hits),
            }
            if len(rev_hits) == 1 and len(cost_hits) == 1:
                rc = rev_hits[0].get("currency_reference")
                cc_ref = cost_hits[0].get("currency_reference")
                if rc and cc_ref and rc.lower() != cc_ref.lower():
                    return None, {
                        "message": (
                            f"KPI '{cc.name}' ({rec.formula_id}) cannot subtract '{cost_hits[0].get('field_name')}' "
                            f"({cc_ref}) from '{rev_hits[0].get('field_name')}' ({rc}): incompatible currencies."
                        ),
                        "missing_operands": [],
                        "candidate_operands": cand_map,
                        "missing_parameters": missing_params,
                    }
                num = str(rev_hits[0]["field_name"])
                den = str(cost_hits[0]["field_name"])
            else:
                if not rev_hits:
                    missing_ops.append("Revenue (verified net revenue amount — GrossAmount is not assumed)")
                elif len(rev_hits) > 1:
                    missing_ops.append(f"Disambiguate Revenue operand among {cand_map['Revenue']}")
                if not cost_hits:
                    missing_ops.append("Cost / COGS (e.g. CostAmount / VBRP.WAVWR / ACDOCA.HSL)")
                elif len(cost_hits) > 1:
                    missing_ops.append(f"Disambiguate Cost operand among {cand_map['Cost']}")
                return None, {
                    "message": (
                        f"KPI '{cc.name}' matched {rec.formula_id} (Revenue - COGS), but explicit operands "
                        f"could not be unambiguously resolved. Missing/ambiguous: {', '.join(missing_ops)}."
                    ),
                    "missing_operands": missing_ops,
                    "candidate_operands": cand_map,
                    "missing_parameters": missing_params,
                }

        elif rec.formula_id == "FORMULA_GROSS_MARGIN_PCT":
            gp_hits = _find_operand_candidates(operand_meta, derived_meta, "GrossProfit")
            rev_hits = _find_operand_candidates(operand_meta, derived_meta, "Revenue")
            cost_hits = _find_operand_candidates(operand_meta, derived_meta, "Cost")
            cand_map = {
                "GrossProfit": _format_operand_candidates(gp_hits),
                "Revenue": _format_operand_candidates(rev_hits),
                "Cost": _format_operand_candidates(cost_hits),
            }
            if len(gp_hits) == 1 and len(rev_hits) == 1:
                num = str(gp_hits[0]["field_name"])
                den = str(rev_hits[0]["field_name"])
            elif len(rev_hits) == 1 and len(cost_hits) == 1:
                rc = rev_hits[0].get("currency_reference")
                cc_ref = cost_hits[0].get("currency_reference")
                if rc and cc_ref and rc.lower() != cc_ref.lower():
                    return None, {
                        "message": (
                            f"KPI '{cc.name}' ({rec.formula_id}) found Revenue '{rev_hits[0].get('field_name')}' "
                            f"({rc}) and Cost '{cost_hits[0].get('field_name')}' ({cc_ref}) with incompatible currencies."
                        ),
                        "missing_operands": [],
                        "candidate_operands": cand_map,
                        "missing_parameters": missing_params,
                    }
                num = f"( {rev_hits[0]['field_name']} - {cost_hits[0]['field_name']} )"
                den = str(rev_hits[0]["field_name"])
            else:
                if not rev_hits:
                    missing_ops.append("Revenue (verified net revenue amount — GrossAmount is not assumed)")
                elif len(rev_hits) > 1:
                    missing_ops.append(f"Disambiguate Revenue operand among {cand_map['Revenue']}")
                if not gp_hits and not cost_hits:
                    missing_ops.append("GrossProfit or Cost/COGS operand (needed for (Revenue - COGS) / Revenue * 100)")
                elif len(gp_hits) > 1 or len(cost_hits) > 1:
                    missing_ops.append("Disambiguate GrossProfit/Cost operand candidates")
                return None, {
                    "message": (
                        f"KPI '{cc.name}' matched {rec.formula_id} (Gross Profit / Revenue * 100), but explicit "
                        f"numerator/denominator operands are not mapped. Missing/ambiguous: {', '.join(missing_ops)}."
                    ),
                    "missing_operands": missing_ops,
                    "candidate_operands": cand_map,
                    "missing_parameters": missing_params,
                }

        elif rec.formula_id == "FORMULA_YOY_GROWTH_PCT":
            rev_hits = _find_operand_candidates(operand_meta, derived_meta, "Revenue")
            time_hits = _find_operand_candidates(operand_meta, derived_meta, "TimePeriod")
            cy_hits = _find_operand_candidates(operand_meta, derived_meta, "CurrentPeriodKPI")
            py_hits = _find_operand_candidates(operand_meta, derived_meta, "PriorYearKPI")
            cand_map = {
                "BaseKPI": _format_operand_candidates(rev_hits),
                "TimePeriod": _format_operand_candidates(time_hits),
                "CurrentPeriodKPI": _format_operand_candidates(cy_hits),
                "PriorYearKPI": _format_operand_candidates(py_hits),
            }
            if not cy_hits:
                missing_ops.append("CurrentPeriodKPI (period-restricted measure for P_CurrentYear)")
            if not py_hits:
                missing_ops.append("PriorYearKPI (period-restricted measure for P_PreviousYear)")
            if not time_hits:
                missing_ops.append("Fiscal/Calendar Year or Period dimension")
            param_note = (
                f" Missing parameters: {', '.join(missing_params)}." if missing_params else ""
            )
            return None, {
                "message": (
                    f"KPI '{cc.name}' matched {rec.formula_id} ((Current Period KPI - Prior Year KPI) / "
                    f"Prior Year KPI * 100), but explicit numerator/denominator operands are not mapped. "
                    f"Missing: {', '.join(missing_ops) or 'explicit FormulaIR'}.{param_note}"
                ),
                "missing_operands": missing_ops or ["CurrentPeriodKPI", "PriorYearKPI"],
                "candidate_operands": cand_map,
                "missing_parameters": missing_params,
            }

        elif rec.formula_id == "FORMULA_REVENUE_TO_COST_RATIO":
            rev_hits = _find_operand_candidates(operand_meta, derived_meta, "Revenue")
            cost_hits = _find_operand_candidates(operand_meta, derived_meta, "Cost")
            cand_map = {
                "Revenue": _format_operand_candidates(rev_hits),
                "Cost": _format_operand_candidates(cost_hits),
            }
            if not rev_hits:
                missing_ops.append("Revenue")
            if not cost_hits:
                missing_ops.append("Cost")
            if not missing_ops:
                missing_ops.append("Explicit numerator/denominator confirmation (distinct from Gross Margin %)")
            return None, {
                "message": (
                    f"KPI '{cc.name}' matched {rec.formula_id}, but explicit numerator/denominator "
                    f"operands are not yet mapped. Missing/unconfirmed: {', '.join(missing_ops)}."
                ),
                "missing_operands": missing_ops,
                "candidate_operands": cand_map,
                "missing_parameters": missing_params,
            }

        elif rec.formula_id == "FORMULA_AVG_INVOICE_VALUE":
            rev_hits = _find_operand_candidates(operand_meta, derived_meta, "Revenue")
            inv_hits = _find_operand_candidates(operand_meta, derived_meta, "InvoiceKey")
            cand_map = {
                "Revenue": _format_operand_candidates(rev_hits),
                "DistinctInvoiceCount": _format_operand_candidates(inv_hits),
            }
            if len(rev_hits) == 1 and len(inv_hits) == 1:
                num = str(rev_hits[0]["field_name"])
                den = "DistinctInvoiceCount"
                helper_ir = FormulaIR(
                    formula_id="FORMULA_DISTINCT_COUNT",
                    alias="DistinctInvoiceCount",
                    operation="DISTINCT_COUNT",
                    numerator=str(inv_hits[0]["field_name"]),
                    denominator="",
                    calculation_phase="POST_AGGREGATION",
                    result_semantics="COUNT",
                    source_requirement_id=cc.source_requirement_id,
                )
                rev_curr_ref = rev_hits[0].get("currency_reference")
                return (
                    FormulaIR(
                        formula_id="FORMULA_AVG_INVOICE_VALUE",
                        alias=cc.name,
                        operation="RATIO",
                        numerator=num,
                        denominator=den,
                        calculation_phase="POST_AGGREGATION",
                        result_semantics="AMOUNT" if rev_curr_ref else "DIMENSIONLESS",
                        currency_reference=rev_curr_ref,
                        numerator_is_currency=(str(rev_hits[0].get("data_type") or "").upper() == "CURR"),
                        denominator_is_currency=False,
                        required_parameters=list(rec.required_parameters),
                        source_requirement_id=cc.source_requirement_id,
                    ),
                    {"__helper_formula__": helper_ir},
                )
            if not rev_hits:
                missing_ops.append("Revenue")
            if not inv_hits:
                missing_ops.append("BillingDocument key for distinct invoice count")
            return None, {
                "message": (
                    f"KPI '{cc.name}' matched {rec.formula_id}, but explicit numerator/denominator "
                    f"operands are not yet mapped. Missing/unconfirmed: {', '.join(missing_ops or ['explicit FormulaIR'])}."
                ),
                "missing_operands": missing_ops or ["Revenue", "DistinctInvoiceCount"],
                "candidate_operands": cand_map,
                "missing_parameters": missing_params,
            }

        elif rec.formula_id == "FORMULA_AVG_SELLING_PRICE":
            rev_hits = _find_operand_candidates(operand_meta, derived_meta, "Revenue")
            qty_hits = _find_operand_candidates(operand_meta, derived_meta, "Quantity")
            cand_map = {
                "Revenue": _format_operand_candidates(rev_hits),
                "Quantity": _format_operand_candidates(qty_hits),
            }
            if not rev_hits:
                missing_ops.append("Revenue")
            if not qty_hits:
                missing_ops.append("Quantity")
            return None, {
                "message": (
                    f"KPI '{cc.name}' matched {rec.formula_id}, but explicit numerator/denominator "
                    f"operands are not yet mapped. Missing/unconfirmed: {', '.join(missing_ops or ['explicit FormulaIR'])}."
                ),
                "missing_operands": missing_ops or ["Revenue", "Quantity"],
                "candidate_operands": cand_map,
                "missing_parameters": missing_params,
            }

        elif op == "DISTINCT_COUNT":
            alias_norm = _norm_ident(cc.name)
            dc_role = ""
            if any(k in alias_norm for k in ("customer", "soldto", "buyer", "client", "account")):
                dc_role = "CustomerKey"
            elif any(k in alias_norm for k in ("invoice", "billing")):
                dc_role = "InvoiceKey"
            elif any(k in alias_norm for k in ("order", "salesorder", "purchaseorder")):
                dc_role = "OrderKey"
            elif any(k in alias_norm for k in ("product", "material")):
                dc_role = "ProductKey"

            dc_hits = _find_operand_candidates(operand_meta, derived_meta, dc_role) if dc_role else []
            if len(dc_hits) == 1:
                target_field = str(dc_hits[0]["field_name"])
                return (
                    FormulaIR(
                        formula_id="FORMULA_DISTINCT_COUNT",
                        alias=cc.name,
                        operation="DISTINCT_COUNT",
                        numerator=target_field,
                        denominator="",
                        calculation_phase="POST_AGGREGATION",
                        result_semantics="COUNT",
                        required_parameters=list(rec.required_parameters),
                        source_requirement_id=cc.source_requirement_id,
                    ),
                    None,
                )
            return None, {
                "message": f"KPI '{cc.name}' ({rec.formula_id}) is missing required target element in 'numerator'.",
                "missing_operands": ["Target distinct key element"],
                "candidate_operands": {dc_role: _format_operand_candidates(dc_hits)} if dc_hits else {},
                "missing_parameters": missing_params,
            }
        else:
            return None, {
                "message": (
                    f"KPI '{cc.name}' matched {rec.formula_id}, but explicit numerator/denominator "
                    "operands are not yet mapped."
                ),
                "missing_operands": list(getattr(rec, "required_inputs", []) or ["numerator", "denominator"]),
                "candidate_operands": {},
                "missing_parameters": missing_params,
            }

    def _meta_for(expr: str) -> Dict[str, Optional[str]]:
        bare = re.sub(r"[()]", " ", expr or "").strip()
        # Handle simple subtraction expressions like "NetAmount - CostAmount"
        if "-" in bare:
            parts = [p.strip().split(".")[-1].lower() for p in bare.split("-") if p.strip()]
            metas = [operand_meta.get(p) or derived_meta.get(p) for p in parts]
            if metas and all(m and m.get("data_type") == "CURR" for m in metas):
                currs = {m.get("currency_reference") for m in metas if m and m.get("currency_reference")}
                return {
                    "data_type": "CURR",
                    "currency_reference": next(iter(currs)) if len(currs) == 1 else None,
                    "quantity_reference": None,
                }
            return {}
        key = bare.split(".")[-1].lower()
        return operand_meta.get(key) or derived_meta.get(key) or {}

    num_meta = _meta_for(num)
    den_meta = _meta_for(den) if den else {}
    num_is_curr = (num_meta.get("data_type") or "").upper() == "CURR"
    den_is_curr = (den_meta.get("data_type") or "").upper() == "CURR"

    curr_ref: Optional[str] = None
    unit_ref: Optional[str] = None
    if sem == "AMOUNT":
        num_c = num_meta.get("currency_reference")
        den_c = den_meta.get("currency_reference")
        if op in ("SUBTRACT", "VARIANCE") and num_c and den_c:
            if num_c.lower() == den_c.lower():
                curr_ref = num_c
            else:
                return None, {
                    "message": (
                        f"KPI '{cc.name}' ({rec.formula_id}) combines incompatible currencies "
                        f"'{num_c}' and '{den_c}'."
                    ),
                    "missing_operands": [],
                    "candidate_operands": {},
                    "missing_parameters": missing_params,
                }
        else:
            curr_ref = num_c or den_c or (str(cc.currency_or_unit).strip() if getattr(cc, "currency_or_unit", None) else None)
    elif sem == "QUANTITY":
        unit_ref = None  # Modern transient analytical queries synthesize virtual dd_cds_calculated_unit

    return (
        FormulaIR(
            formula_id=rec.formula_id,
            alias=cc.name,
            operation=op,  # type: ignore[arg-type]
            numerator=num,
            denominator=den,
            calculation_phase=phase,  # type: ignore[arg-type]
            result_semantics=sem,  # type: ignore[arg-type]
            currency_reference=curr_ref,
            unit_reference=unit_ref,
            numerator_is_currency=num_is_curr,
            denominator_is_currency=den_is_curr,
            required_parameters=list(rec.required_parameters),
            source_requirement_id=cc.source_requirement_id,
        ),
        None,
    )


def _clean_cube_name(domain: str, desired_name: Optional[str]) -> str:
    if desired_name:
        clean = re.sub(r"[^A-Z0-9_]", "_", desired_name.strip().upper()).strip("_")
        if clean and clean[0] in ("Z", "Y"):
            return clean[:30].rstrip("_")
        if clean:
            return f"ZI_{clean}"[:30].rstrip("_")
    dom = re.sub(r"[^A-Z0-9]+", "_", (domain or "ANALYTICS").strip().upper()).strip("_")
    if not dom:
        dom = "ANALYTICS"
    return f"ZI_{dom[:20]}_CUBE"[:30].rstrip("_")


def _clean_query_name(cube_name: str, desired_query_name: Optional[str]) -> str:
    if desired_query_name:
        return re.sub(r"[^A-Z0-9_]", "_", desired_query_name.strip().upper())[:30].rstrip("_")
    stem = cube_name.removeprefix("ZI_").removeprefix("Z_").removesuffix("_CUBE").strip("_") or "ANALYTICS"
    return f"ZC_{stem[:24]}_Q"[:30].rstrip("_")


def _map_role_to_analytical_role(role: ClassifiedFieldRole) -> AnalyticalRole:
    return {
        ClassifiedFieldRole.KEY: AnalyticalRole.KEY,
        ClassifiedFieldRole.DIMENSION: AnalyticalRole.DIMENSION,
        ClassifiedFieldRole.DATE: AnalyticalRole.TIME_DIMENSION,
        ClassifiedFieldRole.TEXT: AnalyticalRole.TEXT,
        ClassifiedFieldRole.CURRENCY: AnalyticalRole.CURRENCY_CODE,
        ClassifiedFieldRole.UNIT: AnalyticalRole.UNIT_OF_MEASURE,
        ClassifiedFieldRole.MEASURE: AnalyticalRole.MEASURE,
        ClassifiedFieldRole.CALCULATED_MEASURE: AnalyticalRole.CALCULATED_MEASURE,
        ClassifiedFieldRole.TECHNICAL: AnalyticalRole.TECHNICAL_FIELD,
    }.get(role, AnalyticalRole.UNKNOWN)


def _select_primary_view(
    sources: List[AdaptedSourceView],
    mappings: List[AdaptedFieldMapping],
) -> Optional[AdaptedSourceView]:
    """Select primary transactional source deterministically using measure/mapping coverage + score."""
    if not sources:
        return None
    mapping_counts: Dict[str, int] = {}
    for m in mappings:
        if m.cds_view_name and m.match_type != FieldMatchType.UNRESOLVED:
            mapping_counts[m.cds_view_name] = mapping_counts.get(m.cds_view_name, 0) + 1

    def _rank(src: AdaptedSourceView) -> tuple[int, int, float, int]:
        return (
            1 if src.has_measures else 0,
            1 if not src.is_text_view and not src.is_dimension_view else 0,
            src.discovery_score if src.discovery_score is not None else 0.0,
            mapping_counts.get(src.view_name, 0),
        )

    return max(sources, key=_rank)


class AnalyticalModelPlanner:
    """Orchestrates multi-CDS analytical model planning without generating DDL."""

    def __init__(self, formula_registry: Optional[FormulaRegistry] = None) -> None:
        self.formula_registry = formula_registry or FormulaRegistry()

    def plan(
        self,
        requirement_result: RequirementAnalysisResult,
        discovered_views: List[CDSViewMetadata],
        *,
        sap_release: Optional[str] = None,
        desired_cube_name: Optional[str] = None,
        desired_query_name: Optional[str] = None,
        query_type: str = "TRANSIENT_ANALYTICAL_QUERY",
        discovery_scores: Optional[Dict[str, float]] = None,
        discovery_evidence: Optional[Dict[str, List[str]]] = None,
        ddic_foreign_keys: Optional[List[Dict[str, Any]]] = None,
        extra_formulas: Optional[List[FormulaIR]] = None,
        authorization_check: str = "#CHECK",
    ) -> AnalyticalPlanResult:
        plan_id = f"ap-{uuid.uuid4().hex[:10]}"
        raw_release = str(
            sap_release
            or requirement_result.s4hana_release
            or get_settings().SAP_S4HANA_RELEASE
            or "2023"
        ).strip()

        bundle = MultiCDSAdapter.adapt(
            requirement_result,
            discovered_views,
            discovery_scores=discovery_scores,
            discovery_evidence=discovery_evidence,
            sap_release=raw_release,
        )

        blocking: List[str] = []
        warnings: List[str] = list(bundle.warnings)

        if not CompatibilityEngine.is_supported_release(raw_release):
            blocking.append(
                f"Unsupported SAP S/4HANA release '{raw_release}'. Supported releases: {', '.join(SUPPORTED_RELEASES)}."
            )
            return AnalyticalPlanResult(
                plan_id=plan_id,
                status="BLOCKED",
                sap_release=raw_release,
                adapter_bundle=bundle,
                unresolved_fields=list(bundle.unresolved_fields),
                blocking_reasons=blocking,
                warnings=warnings,
            )

        if not bundle.source_views:
            blocking.append("At least one discovered CDSViewMetadata object is required for planning.")
            return AnalyticalPlanResult(
                plan_id=plan_id,
                status="BLOCKED",
                sap_release=raw_release,
                adapter_bundle=bundle,
                unresolved_fields=list(bundle.unresolved_fields),
                blocking_reasons=blocking,
                warnings=warnings,
            )

        # 1. Select primary view
        primary_view = _select_primary_view(bundle.source_views, bundle.field_mappings)
        assert primary_view is not None

        # 2. Classify mapped fields + primary keys
        classifications: List[FieldClassificationResult] = []
        cls_by_mapping: Dict[int, FieldClassificationResult] = {}
        sources_by_name = {s.view_name: s for s in bundle.source_views}
        fk_assoc_refs: Set[str] = set()

        for idx, m in enumerate(bundle.field_mappings):
            if m.match_type == FieldMatchType.UNRESOLVED or not m.cds_view_name or not m.cds_field_name:
                continue
            src = sources_by_name.get(m.cds_view_name)
            phys_meta = next(
                (f for f in (src.fields if src else []) if (f.alias or f.name) == m.cds_field_name),
                None,
            )
            if phys_meta is not None:
                fk_val = phys_meta.annotations.get("ObjectModel.foreignKey.association") or phys_meta.annotations.get("objectmodel.foreignkey.association")
                txt_val = phys_meta.annotations.get("ObjectModel.text.association") or phys_meta.annotations.get("objectmodel.text.association")
                if fk_val:
                    fk_assoc_refs.add(str(fk_val).strip("'\""))
                if txt_val:
                    fk_assoc_refs.add(str(txt_val).strip("'\""))

            f_cls = AnalyticalFieldClassifier.classify(
                phys_meta,
                field_name=m.cds_field_name,
                abap_type=m.abap_type,
                is_key=m.is_key,
                requirement_semantic_type=m.semantic_type,
                requirement_field_type=m.field_type,
            )
            classifications.append(f_cls)
            cls_by_mapping[idx] = f_cls
            if f_cls.role == ClassifiedFieldRole.UNRESOLVED:
                warnings.append(
                    f"Field '{m.cds_view_name}.{m.cds_field_name}' classification is UNRESOLVED: "
                    f"{'; '.join(f_cls.conflicts or f_cls.evidence)}"
                )

        # 3. Discover relationships across all supplied CDS views
        rel_report = RelationshipDiscoveryService.discover(
            bundle.source_views,
            ddic_foreign_keys=ddic_foreign_keys,
        )
        warnings.extend(rel_report.warnings)

        # 4. Bounded association dependency closure & cycle check
        # Flag association targets as REQUIRED only when referenced by an UNRESOLVED
        # requirement field (not already satisfied by the selected discovered views).
        required_target_hints: Set[str] = set()
        unresolved_names_low = {
            (getattr(uf, "requirement_field", None) or getattr(uf, "field_name", None) or "").strip().lower()
            for uf in (bundle.unresolved_fields or [])
        }
        for rf in requirement_result.required_fields or []:
            rf_name_low = (rf.name or "").strip().lower()
            if rf_name_low not in unresolved_names_low:
                continue
            for cand_v in (rf.verified_cds_view, rf.suggested_cds_view if hasattr(rf, "suggested_cds_view") else None):
                cv_clean = str(cand_v or "").strip().upper()
                if cv_clean and cv_clean not in sources_by_name:
                    required_target_hints.add(cv_clean)
        for cc in bundle.calculated_candidates or []:
            cc_name_low = (getattr(cc, "name", "") or "").strip().lower()
            if cc_name_low not in unresolved_names_low:
                continue
            cv_clean = str(getattr(cc, "suggested_cds_view", None) or "").strip().upper()
            if cv_clean and cv_clean not in sources_by_name:
                required_target_hints.add(cv_clean)

        assoc_closure = AssociationDependencyResolver.analyze(
            bundle.source_views,
            referenced_fk_or_text_assocs=fk_assoc_refs,
            required_target_hints=required_target_hints,
        )
        warnings.extend(assoc_closure.warnings)
        blocking.extend(assoc_closure.blocking_errors)

        # 5. Grain & fan-out validation
        grain_report = GrainValidator.validate(
            bundle.source_views,
            primary_view,
            rel_report.relationships,
        )
        warnings.extend(grain_report.warnings)
        blocking.extend(grain_report.blocking_errors)

        # 6. Build AnalyticalSourceView list preserving roles
        union_mode = grain_report.integration_strategy == "UNION_CANDIDATE"
        model_sources: List[AnalyticalSourceView] = []
        for s in bundle.source_views:
            if union_mode and s.has_measures:
                role = "UNION_BRANCH"
            elif s.view_name == primary_view.view_name:
                role = "PRIMARY"
            elif s.is_text_view:
                role = "TEXT"
            elif s.is_dimension_view or not s.has_measures:
                role = "MASTER_DATA"
            else:
                role = "JOINED"
            p_names, p_types = _extract_source_parameters(s.parameters)
            model_sources.append(
                AnalyticalSourceView(
                    cds_view_name=s.view_name,
                    alias="Source" if role == "PRIMARY" else f"_{re.sub(r'[^A-Za-z0-9]', '', s.view_name)[:16]}",
                    role=role,  # type: ignore[arg-type]
                    vdm_layer=s.vdm_layer,
                    is_parameterized=bool(p_names),
                    parameters=p_names,
                    parameter_types=p_types,
                    verification_status=s.verification_status,
                )
            )

        # 7. Populate keys, dimensions, currency/unit refs, and measures (never dropping missing fields silently)
        model_keys: List[AnalyticalFieldRef] = []
        model_dims: List[AnalyticalFieldRef] = []
        model_currs: List[AnalyticalFieldRef] = []
        model_units: List[AnalyticalFieldRef] = []
        model_measures: List[AnalyticalMeasureSpec] = []
        seen_aliases: Set[str] = set()

        def _register_ref(
            target: List[AnalyticalFieldRef],
            field_name: str,
            src_view: str,
            src_field: str,
            data_type: str,
            role: AnalyticalRole,
            *,
            is_key: bool = False,
            fk_assoc: Optional[str] = None,
            txt_assoc: Optional[str] = None,
            req_id: Optional[str] = None,
            verif: MetadataVerificationStatus = MetadataVerificationStatus.VERIFIED_IN_CATALOG,
        ) -> None:
            low = field_name.strip().lower()
            if low in seen_aliases:
                return
            seen_aliases.add(low)
            target.append(
                AnalyticalFieldRef(
                    field_name=field_name,
                    source_cds_view=src_view,
                    source_field=src_field,
                    data_type=data_type,
                    is_key=is_key,
                    semantic_role=role,
                    foreign_key_association=fk_assoc,
                    text_association=txt_assoc,
                    source_requirement_id=req_id,
                    verification_status=verif,
                )
            )

        def _ensure_support_field(src_name: str, ref_field_name: str, expect_role: str) -> None:
            if not ref_field_name or ref_field_name.strip().lower() in seen_aliases:
                return
            src_obj = sources_by_name.get(src_name)
            if not src_obj:
                return
            hit = next(
                (f for f in src_obj.fields if (f.alias or f.name).lower() == ref_field_name.strip().lower()),
                None,
            )
            if not hit:
                warnings.append(
                    f"Referenced {expect_role} field '{ref_field_name}' was not found in '{src_name}'."
                )
                return
            if expect_role == "CURRENCY":
                _register_ref(
                    model_currs,
                    hit.alias or hit.name,
                    src_name,
                    hit.alias or hit.name,
                    (hit.abap_type or "CUKY").upper(),
                    AnalyticalRole.CURRENCY_CODE,
                    verif=src_obj.verification_status,
                )
            else:
                _register_ref(
                    model_units,
                    hit.alias or hit.name,
                    src_name,
                    hit.alias or hit.name,
                    (hit.abap_type or "UNIT").upper(),
                    AnalyticalRole.UNIT_OF_MEASURE,
                    verif=src_obj.verification_status,
                )

        # Always preserve primary source key fields to protect Cube grain
        for fmeta in primary_view.fields:
            if fmeta.is_key:
                fn = fmeta.alias or fmeta.name
                _register_ref(
                    model_keys,
                    fn,
                    primary_view.view_name,
                    fn,
                    (fmeta.abap_type or "CHAR").upper(),
                    AnalyticalRole.KEY,
                    is_key=True,
                    verif=primary_view.verification_status,
                )

        for idx, m in enumerate(bundle.field_mappings):
            f_cls = cls_by_mapping.get(idx)
            if not f_cls or not m.cds_view_name or not m.cds_field_name:
                continue
            if f_cls.role == ClassifiedFieldRole.UNRESOLVED:
                continue
            src_obj = sources_by_name.get(m.cds_view_name)
            phys_meta = next(
                (f for f in (src_obj.fields if src_obj else []) if (f.alias or f.name) == m.cds_field_name),
                None,
            )
            fk_assoc = None
            txt_assoc = None
            if phys_meta:
                fk_raw = phys_meta.annotations.get("ObjectModel.foreignKey.association") or phys_meta.annotations.get("objectmodel.foreignkey.association")
                txt_raw = phys_meta.annotations.get("ObjectModel.text.association") or phys_meta.annotations.get("objectmodel.text.association")
                fk_assoc = str(fk_raw).strip("'\"") if fk_raw else None
                txt_assoc = str(txt_raw).strip("'\"") if txt_raw else None

            if f_cls.role == ClassifiedFieldRole.KEY:
                _register_ref(
                    model_keys, m.cds_field_name, m.cds_view_name, m.cds_field_name,
                    m.abap_type, AnalyticalRole.KEY, is_key=True,
                    fk_assoc=fk_assoc, txt_assoc=txt_assoc,
                    req_id=m.source_requirement_id, verif=m.verification_status,
                )
            elif f_cls.role == ClassifiedFieldRole.CURRENCY:
                _register_ref(
                    model_currs, m.cds_field_name, m.cds_view_name, m.cds_field_name,
                    m.abap_type, AnalyticalRole.CURRENCY_CODE,
                    req_id=m.source_requirement_id, verif=m.verification_status,
                )
            elif f_cls.role == ClassifiedFieldRole.UNIT:
                _register_ref(
                    model_units, m.cds_field_name, m.cds_view_name, m.cds_field_name,
                    m.abap_type, AnalyticalRole.UNIT_OF_MEASURE,
                    req_id=m.source_requirement_id, verif=m.verification_status,
                )
            elif f_cls.role in (ClassifiedFieldRole.MEASURE, ClassifiedFieldRole.CALCULATED_MEASURE):
                if m.cds_field_name.lower() in seen_aliases:
                    continue
                seen_aliases.add(m.cds_field_name.lower())
                if f_cls.currency_reference:
                    _ensure_support_field(m.cds_view_name, f_cls.currency_reference, "CURRENCY")
                if f_cls.quantity_reference:
                    _ensure_support_field(m.cds_view_name, f_cls.quantity_reference, "UNIT")
                # Never emit an orphan #FORMULA base measure without an expression or formula_id.
                is_calc = f_cls.role == ClassifiedFieldRole.CALCULATED_MEASURE
                agg_beh = f_cls.aggregation_behavior
                agg_def = f_cls.aggregation_default if f_cls.aggregation_default in ("#SUM", "#MIN", "#MAX", "#NONE", "#FORMULA", "#COUNT_DISTINCT") else "#NONE"
                meas_cat = f_cls.measure_category or MeasureCategory.ADDITIVE
                if agg_def == "#FORMULA" or is_calc:
                    if (m.abap_type or "").upper() in ("CURR", "QUAN") and (f_cls.currency_reference or f_cls.quantity_reference):
                        agg_beh = AggregationBehavior.ADDITIVE
                        agg_def = "#SUM"
                        meas_cat = MeasureCategory.ADDITIVE
                        is_calc = False
                        warnings.append(
                            f"Physical {m.abap_type} measure '{m.cds_field_name}' had no formula/expression; "
                            f"classified as base additive measure (#SUM) using ref '{f_cls.currency_reference or f_cls.quantity_reference}'."
                        )
                    else:
                        agg_beh = AggregationBehavior.NONE
                        agg_def = "#NONE"
                        is_calc = False
                        warnings.append(
                            f"Measure '{m.cds_field_name}' had #FORMULA with no expression or formula_id; "
                            "downgraded to #NONE pending explicit formula definition."
                        )
                model_measures.append(
                    AnalyticalMeasureSpec(
                        field_name=m.cds_field_name,
                        source_cds_view=m.cds_view_name,
                        source_field=m.cds_field_name,
                        data_type=m.abap_type,
                        aggregation_behavior=agg_beh,
                        aggregation_default=agg_def,  # type: ignore[arg-type]
                        measure_category=meas_cat,
                        currency_reference=f_cls.currency_reference,
                        quantity_reference=f_cls.quantity_reference,
                        is_calculated=is_calc,
                        source_requirement_id=m.source_requirement_id,
                        verification_status=m.verification_status,
                    )
                )
            else:
                _register_ref(
                    model_dims, m.cds_field_name, m.cds_view_name, m.cds_field_name,
                    m.abap_type, _map_role_to_analytical_role(f_cls.role),
                    fk_assoc=fk_assoc, txt_assoc=txt_assoc,
                    req_id=m.source_requirement_id, verif=m.verification_status,
                )

        # 8. Build safe joins & associations from RelationshipDiscoveryService BEFORE finalizing FK/text refs
        model_joins: List[AnalyticalJoinSpec] = []
        model_assocs: List[AnalyticalAssociationSpec] = []
        seen_assoc_names: Set[str] = set()
        unsafe_text_targets: Set[str] = {
            r.target_view
            for r in rel_report.relationships
            if (r.is_to_many or r.language_filter)
            and r.target_view in sources_by_name
            and (sources_by_name[r.target_view].is_text_view or sources_by_name[r.target_view].has_language_key)
        }
        for rel in rel_report.relationships:
            if rel.relationship_type == RelationshipType.JOIN and not rel.is_to_many and rel.on_condition:
                tgt_src = sources_by_name.get(rel.target_view)
                is_lang_text_tgt = bool(
                    tgt_src and (tgt_src.is_text_view or tgt_src.has_language_key)
                )
                if rel.target_view in unsafe_text_targets or (is_lang_text_tgt and rel.language_filter):
                    warnings.append(
                        f"Skipped flattening language-dependent text target '{rel.target_view}' into an "
                        f"analytical join from '{rel.source_view}'; relationship metadata retained in report."
                    )
                    continue
                model_joins.append(
                    AnalyticalJoinSpec(
                        source_cds_view=rel.source_view,
                        target_cds_view=rel.target_view,
                        alias=f"_{re.sub(r'[^A-Za-z0-9]', '', rel.target_view)[:16]}",
                        join_type=rel.join_type or "LEFT OUTER",  # type: ignore[arg-type]
                        on_condition=rel.on_condition,
                        source_fields=rel.source_fields,
                        target_fields=rel.target_fields,
                        cardinality=rel.cardinality if rel.cardinality != "UNKNOWN" else "0..1",
                        verified=(rel.status == "VERIFIED_METADATA"),
                        fanout_risk=rel.fanout_risk if rel.fanout_risk in ("NONE", "LOW", "MEDIUM", "HIGH", "UNKNOWN") else "UNKNOWN",  # type: ignore[arg-type]
                    )
                )
            elif rel.relationship_type == RelationshipType.ASSOCIATION and rel.association_name:
                if rel.association_name.lower() in seen_assoc_names:
                    continue
                seen_assoc_names.add(rel.association_name.lower())
                model_assocs.append(
                    AnalyticalAssociationSpec(
                        name=rel.association_name,
                        source_cds_view=rel.source_view,
                        target_cds_view=rel.target_view,
                        cardinality=rel.cardinality if rel.cardinality != "UNKNOWN" else "0..1",
                        on_condition=rel.on_condition,
                        expose=True,
                        verified_target=(rel.target_view in sources_by_name),
                    )
                )

        # Strip dangling optional FK/text association pointers whose targets are not in model_assocs
        for fld in model_keys + model_dims:
            if fld.foreign_key_association and fld.foreign_key_association.lower() not in seen_assoc_names:
                warnings.append(
                    f"Optional FK association '{fld.foreign_key_association}' on '{fld.field_name}' omitted "
                    "from AnalyticalModel because its target view is not among the selected CDS views."
                )
                fld.foreign_key_association = None
            if fld.text_association and fld.text_association.lower() not in seen_assoc_names:
                warnings.append(
                    f"Optional text association '{fld.text_association}' on '{fld.field_name}' omitted "
                    "from AnalyticalModel because its target view is not among the selected CDS views."
                )
                fld.text_association = None

        # 9. Validate KPI formulas via FormulaRegistry & FormulaCompiler (Cube vs Consumption)
        # Build field context strictly from planned physical fields (never unresolved candidates).
        base_available_fields, field_qualifier_map, known_qualified_low, operand_meta = _build_planner_field_context(
            model_sources,
            model_keys,
            model_dims,
            model_currs,
            model_units,
            model_measures,
        )
        base_fields_low = {f.lower() for f in base_available_fields}

        cube_formulas: List[FormulaIR] = []
        query_formulas: List[FormulaIR] = []
        formula_checks: List[FormulaCheckResult] = []
        candidate_formulas: List[FormulaIR] = list(extra_formulas or [])
        derived_meta: Dict[str, Dict[str, Optional[str]]] = {}

        # Derive FormulaIR deterministically from calculated_candidates when not explicitly overridden.
        # Process ROW_LEVEL candidates before POST_AGGREGATION so derived currency metadata flows cleanly.
        available_param_names: Set[str] = {
            pname for sv in model_sources for pname in sv.parameters
        }
        existing_f_aliases = {f.alias.lower() for f in candidate_formulas}
        ordered_candidates = sorted(
            bundle.calculated_candidates,
            key=lambda c: (
                0
                if (
                    (r := self.formula_registry.recommend_for_kpi(c.name, release=raw_release)) is not None
                    and r.formula_id in _AUTO_FORMULA_SPECS
                    and _AUTO_FORMULA_SPECS[r.formula_id][1] == "ROW_LEVEL"
                )
                else 1
            ),
        )
        seen_candidate_aliases: Set[str] = set()
        for cc in ordered_candidates:
            cc_low = cc.name.lower()
            if cc_low in existing_f_aliases or cc_low in seen_candidate_aliases:
                continue
            seen_candidate_aliases.add(cc_low)
            rec = self.formula_registry.recommend_for_kpi(cc.name, release=raw_release)
            if not rec:
                fid_tag, err_msg, miss_ops, cand_ops = _describe_unmapped_kpi(cc, operand_meta, derived_meta)
                formula_checks.append(
                    FormulaCheckResult(
                        formula_id=fid_tag,
                        alias=cc.name,
                        compatible=False,
                        target_layer="CONSUMPTION",
                        errors=[err_msg],
                        missing_operands=miss_ops,
                        candidate_operands=cand_ops,
                    )
                )
                blocking.append(err_msg)
                continue
            derived_ir, derive_diag = _derive_formula_ir_from_candidate(
                cc,
                rec,
                operand_meta,
                derived_meta,
                available_param_names=available_param_names,
            )
            if derived_ir is not None and isinstance(derive_diag, dict) and "__helper_formula__" in derive_diag:
                helper_ir = derive_diag["__helper_formula__"]
                if helper_ir.alias.lower() not in existing_f_aliases:
                    candidate_formulas.append(helper_ir)
                    existing_f_aliases.add(helper_ir.alias.lower())
                derive_diag = None
            if derive_diag or derived_ir is None:
                diag = derive_diag or {}
                err_msg = str(diag.get("message") or f"Failed to map KPI '{cc.name}' to {rec.formula_id}.")
                formula_checks.append(
                    FormulaCheckResult(
                        formula_id=rec.formula_id,
                        alias=cc.name,
                        compatible=False,
                        target_layer=rec.applicable_layer.value,
                        errors=[err_msg],
                        missing_operands=list(diag.get("missing_operands") or []),
                        candidate_operands=dict(diag.get("candidate_operands") or {}),
                        missing_parameters=list(diag.get("missing_parameters") or []),
                    )
                )
                blocking.append(err_msg)
                continue
            candidate_formulas.append(derived_ir)
            existing_f_aliases.add(derived_ir.alias.lower())
            if derived_ir.result_semantics == "AMOUNT":
                derived_meta[derived_ir.alias.lower()] = {
                    "field_name": derived_ir.alias,
                    "source_cds_view": None,
                    "source_field": derived_ir.alias,
                    "data_type": "CURR",
                    "currency_reference": derived_ir.currency_reference,
                    "quantity_reference": None,
                }

        eff_query_type = (
            "CLASSIC_ANALYTICAL_QUERY"
            if query_type.upper() == "CLASSIC_ANALYTICAL_QUERY"
            else "TRANSIENT_ANALYTICAL_QUERY"
        )

        # Deterministic dependency ordering & cycle detection across candidate formulas
        by_alias_low: Dict[str, FormulaIR] = {}
        canon_aliases_low: Dict[str, str] = {}
        for fir in candidate_formulas:
            al = fir.alias.lower()
            by_alias_low.setdefault(al, fir)
            canon_aliases_low.setdefault(al, fir.alias)

        dep_map: Dict[str, List[str]] = {
            fir.alias.lower(): _extract_formula_dependencies(fir, canon_aliases_low, base_fields_low)
            for fir in candidate_formulas
        }

        visit_state: Dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
        cyclic_aliases: Set[str] = set()
        topo_order: List[str] = []
        dfs_stack: List[str] = []

        def _visit_formula(al: str) -> None:
            state = visit_state.get(al, 0)
            if state == 2:
                return
            if state == 1:
                idx = dfs_stack.index(al) if al in dfs_stack else 0
                cycle_nodes = dfs_stack[idx:] + [al]
                cycle_names = [canon_aliases_low.get(n, n) for n in cycle_nodes]
                for n in cycle_nodes:
                    cyclic_aliases.add(n)
                cyc_msg = f"Circular formula dependency detected: {' -> '.join(cycle_names)}."
                if cyc_msg not in blocking:
                    blocking.append(cyc_msg)
                return
            visit_state[al] = 1
            dfs_stack.append(al)
            for dep_canon in dep_map.get(al, []):
                _visit_formula(dep_canon.lower())
            dfs_stack.pop()
            visit_state[al] = 2
            topo_order.append(al)

        # Order ROW_LEVEL formulas first, then POST_AGGREGATION formulas, each honoring dependencies
        for phase_target in ("ROW_LEVEL", "POST_AGGREGATION"):
            for fir in candidate_formulas:
                if fir.calculation_phase == phase_target and fir.alias.lower() not in visit_state:
                    _visit_formula(fir.alias.lower())

        # Ensure every ROW_LEVEL formula runs before every POST_AGGREGATION formula
        # even if an invalid cross-phase dependency caused DFS to visit a POST_AGGREGATION node early.
        topo_order = [
            al for al in topo_order if by_alias_low[al].calculation_phase == "ROW_LEVEL"
        ] + [
            al for al in topo_order if by_alias_low[al].calculation_phase == "POST_AGGREGATION"
        ]

        validated_cube_aliases: Set[str] = set()
        validated_query_aliases: Set[str] = set()

        for al in topo_order:
            fir = by_alias_low[al]
            is_post_agg = fir.calculation_phase == "POST_AGGREGATION"
            target_layer = "CONSUMPTION" if is_post_agg else "CUBE"
            target_entity = eff_query_type if is_post_agg else "VIEW_ENTITY"

            if al in cyclic_aliases:
                err_msg = f"Formula '{fir.alias}' ({fir.formula_id}) skipped due to circular dependency."
                formula_checks.append(
                    FormulaCheckResult(
                        formula_id=fir.formula_id,
                        alias=fir.alias,
                        compatible=False,
                        strategy="BLOCKED_CYCLE",
                        target_layer=target_layer,
                        errors=[err_msg],
                    )
                )
                blocking.append(err_msg)
                continue

            # Layer dependency check: ROW_LEVEL formula cannot reference a POST_AGGREGATION formula
            if not is_post_agg:
                bad_phase_deps = [
                    dep_name
                    for dep_name in dep_map.get(al, [])
                    if by_alias_low.get(dep_name.lower())
                    and by_alias_low[dep_name.lower()].calculation_phase == "POST_AGGREGATION"
                ]
                if bad_phase_deps:
                    err_msg = (
                        f"ROW_LEVEL formula '{fir.alias}' ({fir.formula_id}) cannot depend on "
                        f"POST_AGGREGATION formula(s): {', '.join(bad_phase_deps)}."
                    )
                    formula_checks.append(
                        FormulaCheckResult(
                            formula_id=fir.formula_id,
                            alias=fir.alias,
                            compatible=False,
                            strategy="BLOCKED_PHASE_DEPENDENCY",
                            target_layer=target_layer,
                            errors=[err_msg],
                        )
                    )
                    blocking.append(err_msg)
                    continue

            available_for_formula = (
                base_available_fields | validated_cube_aliases | validated_query_aliases
                if is_post_agg
                else base_available_fields | validated_cube_aliases
            )
            qual_errors = _validate_qualified_refs(
                fir,
                known_qualified_low,
                {f.lower() for f in available_for_formula},
            )
            if qual_errors:
                formula_checks.append(
                    FormulaCheckResult(
                        formula_id=fir.formula_id,
                        alias=fir.alias,
                        compatible=False,
                        target_layer=target_layer,
                        errors=qual_errors,
                    )
                )
                blocking.extend(qual_errors)
                continue

            compile_kwargs: Dict[str, Any] = {
                "release": raw_release,
                "target_layer": target_layer,
                "entity_type": target_entity,
                "enforce_registry": True,
                "available_fields": available_for_formula,
            }
            if not is_post_agg:
                compile_kwargs["field_qualifier_map"] = field_qualifier_map

            compiled = FormulaCompiler.compile(fir, **compile_kwargs)
            fchk = FormulaCheckResult(
                formula_id=fir.formula_id,
                alias=fir.alias,
                compatible=bool(compiled.get("compiled")),
                strategy=str(compiled.get("strategy") or ""),
                target_layer=target_layer,
                errors=list(compiled.get("errors") or []),
                warnings=list(compiled.get("warnings") or []),
            )
            formula_checks.append(fchk)
            warnings.extend(fchk.warnings)
            if fchk.compatible:
                if is_post_agg:
                    query_formulas.append(fir)
                    validated_query_aliases.add(fir.alias)
                else:
                    cube_formulas.append(fir)
                    validated_cube_aliases.add(fir.alias)
            else:
                blocking.extend(fchk.errors)

        # 10. Collect source parameters (preserving canonical casing & real types) and validate propagation
        cube_params: List[AnalyticalParameterSpec] = []
        cube_param_by_low: Dict[str, AnalyticalParameterSpec] = {}
        cube_param_has_real_type: Dict[str, bool] = {}
        for sv in model_sources:
            for pname in sv.parameters:
                pl = pname.lower()
                real_type = sv.parameter_types.get(pname, "").strip()
                if pl not in cube_param_by_low:
                    spec = AnalyticalParameterSpec(
                        name=pname,
                        data_type=real_type or "abap.char(40)",
                        purpose=f"Forwarded from source CDS view {sv.cds_view_name}",
                        source_mappings={sv.cds_view_name: f"$parameters.{pname}"},
                    )
                    cube_param_by_low[pl] = spec
                    cube_param_has_real_type[pl] = bool(real_type)
                    cube_params.append(spec)
                else:
                    existing = cube_param_by_low[pl]
                    existing.source_mappings[sv.cds_view_name] = f"$parameters.{existing.name}"
                    if real_type and not cube_param_has_real_type[pl]:
                        existing.data_type = real_type
                        cube_param_has_real_type[pl] = True

        for pl, has_real in cube_param_has_real_type.items():
            if not has_real:
                warnings.append(
                    f"Parameter '{cube_param_by_low[pl].name}' has no source data type in CDSViewMetadata; "
                    "type compatibility requires validation (REQUIRES_VALIDATION)."
                )

        cube_name = _clean_cube_name(bundle.domain, desired_cube_name)
        query_name = _clean_query_name(cube_name, desired_query_name)

        param_objects: List[Dict[str, Any]] = [
            {
                "object_name": sv.cds_view_name,
                "cds_layer": sv.vdm_layer or "BASIC",
                "parameters": [
                    {"name": pn, "data_type": sv.parameter_types.get(pn, "")}
                    for pn in sv.parameters
                ],
                "source_objects": [],
            }
            for sv in model_sources
        ]
        param_objects.append({
            "object_name": cube_name,
            "cds_layer": "CUBE",
            "parameters": [{"name": p.name, "data_type": p.data_type} for p in cube_params],
            "parameter_forwarding": {p.name: f"$parameters.{p.name}" for p in cube_params},
            "source_objects": [sv.cds_view_name for sv in model_sources],
        })
        param_errors = ParameterDependencyPlanner.validate_propagation(param_objects)
        blocking.extend(param_errors)

        # 11. Construct & validate AnalyticalModel
        model = AnalyticalModel(
            model_id=plan_id,
            cube_name=cube_name,
            business_domain=bundle.domain,
            business_objective=bundle.business_objective,
            sap_release=raw_release,
            cube_grain=grain_report.proposed_grain,
            source_views=model_sources,
            keys=model_keys,
            dimensions=model_dims,
            currency_references=model_currs,
            quantity_references=model_units,
            measures=model_measures,
            formulas=cube_formulas,
            joins=model_joins,
            associations=model_assocs,
            parameters=cube_params,
            consumption_query=ConsumptionQuerySpec(
                query_name=query_name,
                query_type=eff_query_type,  # type: ignore[arg-type]
                expose_dimensions=[d.field_name for d in model_dims],
                expose_measures=[m.field_name for m in model_measures],
                kpi_formulas=query_formulas,
                parameters=list(cube_params),
                sac_live_ina_ready=(eff_query_type == "TRANSIENT_ANALYTICAL_QUERY"),
            ),
            authorization_check=authorization_check if authorization_check in ("#CHECK", "#NOT_REQUIRED", "#PRIVILEGED_ONLY") else "#CHECK",  # type: ignore[arg-type]
            dcl_required=(authorization_check == "#CHECK"),
            source_requirement_ids=list(bundle.source_requirement_ids),
            analytical_requirements=[ar.model_dump(mode="json") for ar in bundle.analytical_requirements],
        )
        if bundle.analytical_requirements:
            ar_names = ", ".join(ar.name for ar in bundle.analytical_requirements)
            warnings.append(
                f"Analytical requirement(s) preserved with REQUIRES_VALIDATION (not auto-converted to physical CDS fields): {ar_names}."
            )
        model_validation = model.validate_model()
        warnings.extend(model_validation.warnings)
        blocking.extend(model_validation.errors)

        # 12. Honest overall status classification (never force failing scenarios into PLANNED)
        has_unresolved = bool(bundle.unresolved_fields) or any(
            c.role == ClassifiedFieldRole.UNRESOLVED for c in classifications
        )
        has_unverified_formula = any(not fc.compatible for fc in formula_checks)
        has_semantic_only = any(
            m.match_type in (FieldMatchType.SEMANTIC_CONCEPT_MATCH, FieldMatchType.CANDIDATE_REQUIRES_VALIDATION)
            for m in bundle.field_mappings
        )
        # Filter out the standard offline profiling note from turning a clean plan into REQUIRES_VALIDATION
        needs_val = (
            has_unresolved
            or has_unverified_formula
            or rel_report.requires_validation
            or grain_report.requires_validation
            or has_semantic_only
        )

        if assoc_closure.blocking_errors or grain_report.blocking_errors or not model_validation.valid or param_errors:
            status = "REQUIRES_VALIDATION"
        elif needs_val:
            status = "REQUIRES_VALIDATION"
        elif warnings:
            status = "PLANNED_WITH_WARNINGS"
        else:
            status = "PLANNED"

        from src.services.analytical_cds_generation.approval.plan_approval import PlanApprovalService

        plan_hash = PlanApprovalService.compute_model_hash(model, model_version=1)
        evidence_summary = _build_evidence_summary(bundle.source_views)

        return AnalyticalPlanResult(
            plan_id=plan_id,
            status=status,
            model_version=1,
            sap_release=raw_release,
            analytical_model=model,
            model_validation=model_validation,
            adapter_bundle=bundle,
            field_classifications=classifications,
            relationship_report=rel_report,
            association_closure=assoc_closure,
            grain_report=grain_report,
            formula_checks=formula_checks,
            parameter_errors=param_errors,
            unresolved_fields=list(bundle.unresolved_fields),
            analytical_requirements=list(bundle.analytical_requirements),
            blocking_reasons=list(dict.fromkeys(blocking)),
            warnings=list(dict.fromkeys(warnings)),
            evidence_summary=evidence_summary,
            plan_hash=plan_hash,
            requires_human_approval=True,
        )
