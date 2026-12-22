"""Slice 3F.3: Multi-CDS Requirement Coverage & Evidence-Based Recommendation Engine.

Connects existing standalone components strictly read-only without duplicating
formula registries, metadata resolvers, field classifiers, or relationship engines:
- ``FormulaRegistry`` (40 registered definitions; zero duplicates)
- ``MultiCDSAdapter`` (source adaptation & ``FieldMatchType`` semantics)
- ``RelationshipDiscoveryService`` (associations, composite PKs, fan-out & text guards)
- ``AssociationDependencyResolver`` (self-assoc, cycles, optional vs required targets)
- ``GrainValidator`` (grain compatibility & UNION suitability)
- ``cds_metadata_resolver`` helpers (strictly read-only ``?mode=ro`` catalog access)

Guarantees:
- NEVER automatically adds recommended views to the ``AnalyticalModel``.
- NEVER fabricates CDS views, fields, data types, associations, or cardinalities.
- NEVER treats ``GrossAmount`` as ``Revenue`` without explicit evidence.
- NEVER maps ``AverageOrderValue`` to ordinary ``FORMULA_AVERAGE``.
- NEVER promotes semantic/synonym matches to ``EXACT_METADATA_MATCH`` or live ADT verified.
- NEVER writes to ``backend/data/sap_cds.db`` or performs SAP writes/activations.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from pydantic import BaseModel, Field

from src.sap.models import CDSViewMetadata
from src.sap.parser import CDSDDLParser
from src.services.analytical_cds_generation.adapters.multi_cds_adapter import (
    AdaptedSourceView,
    FieldMatchType,
    MultiCDSAdapter,
)
from src.services.analytical_cds_generation.formulas.formula_registry import FormulaRegistry
from src.services.analytical_cds_generation.planning.analytical_model_planner import (
    AnalyticalPlanResult,
    _build_evidence_summary,
    _find_operand_candidates,
    _format_operand_candidates,
    _norm_ident,
)
from src.services.analytical_cds_generation.planning.association_closure import (
    AssociationDependencyResolver,
)
from src.services.analytical_cds_generation.planning.grain_validator import GrainValidator
from src.services.analytical_cds_generation.planning.relationship_discovery import (
    RelationshipDiscoveryService,
    RelationshipType,
)
from src.services.cds_metadata_resolver import (
    _reconstruct_from_indexed_rows,
    _table_columns,
    is_meaningful_ddl,
)
from src.services.requirement_intelligence.config import get_cds_db_path
from src.services.requirement_intelligence.models import (
    MetadataVerificationStatus,
    RequirementAnalysisResult,
)

logger = logging.getLogger("sap_cds_platform.requirement_coverage")


class CoverageStatus(str, Enum):
    """Honest KPI-level requirement coverage status."""

    COMPLETE = "COMPLETE"
    PARTIALLY_COVERED = "PARTIALLY_COVERED"
    MISSING_FIELDS = "MISSING_FIELDS"
    MISSING_PARAMETERS = "MISSING_PARAMETERS"
    REQUIRES_VALIDATION = "REQUIRES_VALIDATION"
    UNMAPPED = "UNMAPPED"


class OperandGap(BaseModel):
    """Detailed availability & evidence breakdown for one KPI business operand."""

    operand_role: str
    description: str = ""
    required: bool = True
    available_fields: List[str] = Field(default_factory=list)
    ambiguous_candidates: List[str] = Field(default_factory=list)
    evidence: List[str] = Field(default_factory=list)
    satisfied: bool = False


class CandidateViewRelationshipEval(BaseModel):
    """Relationship & grain validation for adding one candidate view to selected sources."""

    candidate_view: str
    relationship_count: int = 0
    relationships: List[Dict[str, Any]] = Field(default_factory=list)
    integration_strategy: str = "REQUIRES_VALIDATION"
    grain_compatible: bool = False
    has_to_many_risk: bool = False
    has_language_text_risk: bool = False
    has_fact_to_fact_risk: bool = False
    has_measure_duplication_risk: bool = False
    has_cycle_risk: bool = False
    fanout_risks: List[Dict[str, Any]] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    blocking_errors: List[str] = Field(default_factory=list)
    status: str = "REQUIRES_VALIDATION"


class RecommendedCDSView(BaseModel):
    """Evidence-backed candidate CDS view recommendation (never auto-added)."""

    cds_view_name: str
    description: str = ""
    layer: str = "BASIC"
    matching_fields: List[Dict[str, Any]] = Field(default_factory=list)
    missing_operands_addressed: List[str] = Field(default_factory=list)
    kpis_helped: List[str] = Field(default_factory=list)
    match_type: FieldMatchType = FieldMatchType.CANDIDATE_REQUIRES_VALIDATION
    match_score: float = 0.0
    score_breakdown: Dict[str, float] = Field(default_factory=dict)
    evidence_source: str = "LOCAL_SQLITE_CATALOG"
    verification_status: MetadataVerificationStatus = MetadataVerificationStatus.REQUIRES_VALIDATION
    live_adt_verified: bool = False
    relevant_associations: List[Dict[str, str]] = Field(default_factory=list)
    relationship_evaluation: Optional[CandidateViewRelationshipEval] = None
    explanation: str = ""
    warnings: List[str] = Field(default_factory=list)
    auto_added: bool = False


class KPICoverageReport(BaseModel):
    """Per-KPI coverage, operand availability, parameter, relationship, and grain status."""

    kpi_name: str
    formula_id: str = "UNMAPPED"
    formula_status: str = "UNMAPPED"
    business_definition: str = ""
    can_compile: bool = False
    required_operands: List[str] = Field(default_factory=list)
    available_operands: List[str] = Field(default_factory=list)
    missing_operands: List[str] = Field(default_factory=list)
    operand_details: List[OperandGap] = Field(default_factory=list)
    required_parameters: List[str] = Field(default_factory=list)
    missing_parameters: List[str] = Field(default_factory=list)
    parameter_completeness: str = "NOT_REQUIRED"
    candidate_views: List[str] = Field(default_factory=list)
    recommended_views: List[str] = Field(default_factory=list)
    relationship_completeness: str = "REQUIRES_VALIDATION"
    currency_unit_compatibility: str = "UNKNOWN"
    grain_compatibility: str = "UNKNOWN"
    coverage_status: CoverageStatus = CoverageStatus.REQUIRES_VALIDATION
    notes: List[str] = Field(default_factory=list)


class ModelReadinessSummary(BaseModel):
    """Aggregate readiness verdict — never marks READY merely because some fields exist."""

    readiness_status: str  # READY_FOR_REVIEW | REQUIRES_ADDITIONAL_VIEWS | REQUIRES_VALIDATION | BLOCKED
    total_kpis: int = 0
    complete_kpis: int = 0
    partially_covered_kpis: int = 0
    missing_field_kpis: int = 0
    missing_parameter_kpis: int = 0
    requires_validation_kpis: int = 0
    unmapped_kpis: int = 0
    total_unresolved_fields: int = 0
    recommended_additional_view_count: int = 0
    has_blocking_issues: bool = False
    all_live_adt_verified: bool = False
    uses_local_metadata: bool = True
    ready_for_approval: bool = False
    summary: str = ""


class RequirementCoverageReport(BaseModel):
    """Complete Slice 3F.3 Multi-CDS Requirement Coverage & Recommendation report."""

    plan_id: Optional[str] = None
    model_version: int = 1
    sap_release: str = "2023"
    selected_views: List[str] = Field(default_factory=list)
    kpi_coverage: List[KPICoverageReport] = Field(default_factory=list)
    missing_operands_summary: List[str] = Field(default_factory=list)
    recommended_views: List[RecommendedCDSView] = Field(default_factory=list)
    relationship_evidence: List[CandidateViewRelationshipEval] = Field(default_factory=list)
    evidence_summary: Dict[str, Any] = Field(default_factory=dict)
    readiness: ModelReadinessSummary
    auto_added_views: List[str] = Field(default_factory=list)
    user_selection_required: bool = True
    warnings: List[str] = Field(default_factory=list)


# ==============================================================================
# Evidence-Based Operand Match Specifications (Zero GrossAmount-as-Revenue!)
# ==============================================================================

_OPERAND_SEARCH_SPECS: Dict[str, Dict[str, Any]] = {
    "Revenue": {
        "exact_names": ("NETAMOUNT", "NETREVENUE", "SALESAMOUNT", "TOTALNETAMOUNT"),
        "semantic_tokens": ("NETWR", "NETSALES", "REVENUE", "BILLINGDOCNETAMOUNT"),
        "excluded_tokens": ("GROSSAMOUNT", "COST", "COGS", "PROFIT", "TAX", "PCT", "PERCENT", "RATIO"),
        "expected_types": ("CURR", "DEC", "DECFLOAT34", "FLTP"),
        "description": "Verified net revenue amount with compatible currency reference (GrossAmount excluded without explicit evidence).",
    },
    "Cost": {
        "exact_names": ("COSTAMOUNT", "TOTALCOST", "COSTOFGOODSSOLD", "COGSAMOUNT"),
        "semantic_tokens": ("COST", "COGS", "WAVWR", "STPRS", "VERPR", "EXPENSEAMOUNT"),
        "excluded_tokens": ("PROFIT", "REVENUE", "PCT", "PERCENT", "RATIO", "COSTCENTER", "ELEMENT", "GROUP"),
        "expected_types": ("CURR", "DEC", "DECFLOAT34", "FLTP"),
        "description": "Cost / COGS amount (e.g., CostAmount, VBRP.WAVWR, or ACDOCA COGS amount) with compatible currency.",
    },
    "GrossProfit": {
        "exact_names": ("GROSSPROFITAMOUNT", "GROSSPROFIT", "MARGINAMOUNT"),
        "semantic_tokens": ("PROFITAMOUNT", "CONTRIBUTIONMARGIN"),
        "excluded_tokens": ("PCT", "PERCENT", "RATIO"),
        "expected_types": ("CURR", "DEC", "DECFLOAT34", "FLTP"),
        "description": "Pre-computed Gross Profit amount (Revenue - COGS) with compatible currency.",
    },
    "DistinctOrderCount": {
        "exact_names": ("SALESORDER", "PURCHASEORDER", "ORDERNUMBER"),
        "semantic_tokens": ("SALESDOCUMENT", "VBELN", "EBELN"),
        "excluded_tokens": ("ITEM", "AMOUNT", "QUANTITY", "DATE", "TYPE", "CATEGORY", "STATUS", "REASON", "GROUP"),
        "expected_types": ("CHAR", "NUMC"),
        "description": "Order header key (e.g., SalesOrder) for #COUNT_DISTINCT exception aggregation.",
    },
    "DistinctInvoiceCount": {
        "exact_names": ("BILLINGDOCUMENT", "INVOICEDOCUMENT", "SUPPLIERINVOICE"),
        "semantic_tokens": ("INVOICE", "BILLINGDOC"),
        "excluded_tokens": ("ITEM", "AMOUNT", "DATE", "TYPE", "CATEGORY", "STATUS"),
        "expected_types": ("CHAR", "NUMC"),
        "description": "Invoice header key (e.g., BillingDocument) for #COUNT_DISTINCT exception aggregation.",
    },
    "Quantity": {
        "exact_names": ("BILLINGQUANTITY", "ORDERQUANTITY", "QUANTITY"),
        "semantic_tokens": ("FKIMG", "KWMENG", "MENGE", "QTY"),
        "excluded_tokens": ("UNIT", "AMOUNT", "PRICE"),
        "expected_types": ("QUAN", "DEC"),
        "description": "Compatible quantity measure with unit-of-measure reference.",
    },
    "TimePeriod": {
        "exact_names": ("FISCALYEAR", "FISCALPERIOD", "FISCALYEARPERIOD", "POSTINGDATE", "BILLINGDOCUMENTDATE", "BILLINGDATE", "CALENDARYEAR", "CALENDARMONTH"),
        "semantic_tokens": ("GJAHR", "POPER", "BUDAT", "FKDAT", "ERDAT", "YEARMONTH"),
        "excluded_tokens": ("AMOUNT", "QUANTITY", "COUNT"),
        "expected_types": ("DATS", "NUMC", "CHAR"),
        "description": "Fiscal or calendar year/period/date dimension for period comparison.",
    },
    "CurrentPeriodKPI": {
        "exact_names": ("CURRENTYEARREVENUE", "CURRENTPERIODAMOUNT"),
        "semantic_tokens": ("CURRENTYEAR", "CURRYEAR", "CYREVENUE"),
        "excluded_tokens": ("PRIOR", "PREV", "PCT", "RATIO"),
        "expected_types": ("CURR", "DEC", "DECFLOAT34"),
        "description": "Period-restricted KPI measure for current reporting year (P_CurrentYear).",
    },
    "PriorYearKPI": {
        "exact_names": ("PREVIOUSYEARREVENUE", "PRIORYEARREVENUE", "PRIORYEARAMOUNT"),
        "semantic_tokens": ("PRIORYEAR", "PREVIOUSYEAR", "PREVYEAR", "PYREVENUE"),
        "excluded_tokens": ("CURRENT", "PCT", "RATIO"),
        "expected_types": ("CURR", "DEC", "DECFLOAT34"),
        "description": "Period-restricted KPI measure for prior reporting year (P_PreviousYear).",
    },
    "PostingDate": {
        "exact_names": ("POSTINGDATE", "BUDAT"),
        "semantic_tokens": ("POSTINGDT",),
        "excluded_tokens": ("AMOUNT", "CLEARING"),
        "expected_types": ("DATS",),
        "description": "Accounting posting date (e.g., ACDOCA.BUDAT / PostingDate).",
    },
    "ClearingDate": {
        "exact_names": ("CLEARINGDATE", "AUGDT", "CLEARINGSTATUS"),
        "semantic_tokens": ("CLEARING", "ISCLEARED", "AUGBL"),
        "excluded_tokens": ("POSTING",),
        "expected_types": ("DATS", "CHAR"),
        "description": "Clearing date or clearing status indicator distinguishing open vs cleared items.",
    },
    "AmountOrCountMeasure": {
        "exact_names": ("AMOUNTINCOMPANYCODECURRENCY", "NETAMOUNT", "OPENAMOUNT", "BALANCEAMOUNT"),
        "semantic_tokens": ("AMOUNT", "HSL", "DMBTR", "WRBTR"),
        "excluded_tokens": ("GROSSAMOUNT", "PCT", "PERCENT", "RATIO", "CURRENCY"),
        "expected_types": ("CURR", "DEC", "INT4"),
        "description": "Explicit target measure (open/cleared amount with currency or distinct item count).",
    },
}

_MATCH_PRIORITY: Dict[FieldMatchType, int] = {
    FieldMatchType.EXACT_METADATA_MATCH: 3,
    FieldMatchType.CANDIDATE_REQUIRES_VALIDATION: 2,
    FieldMatchType.SEMANTIC_CONCEPT_MATCH: 1,
    FieldMatchType.UNRESOLVED: 0,
}

_MATCH_SCORE_MAP: Dict[FieldMatchType, float] = {
    FieldMatchType.EXACT_METADATA_MATCH: 45.0,
    FieldMatchType.CANDIDATE_REQUIRES_VALIDATION: 32.0,
    FieldMatchType.SEMANTIC_CONCEPT_MATCH: 25.0,
    FieldMatchType.UNRESOLVED: 0.0,
}


def _classify_field_for_operand(
    field_name: str,
    field_label: str,
    data_type: str,
    operand_role: str,
) -> Optional[FieldMatchType]:
    """Classify one real CDS field against an operand role without inflating match strength."""
    spec = _OPERAND_SEARCH_SPECS.get(operand_role)
    if spec is None:
        return None
    fnorm = _norm_ident(field_name).upper()
    lnorm = _norm_ident(field_label).upper()
    dtype_u = (data_type or "").upper()
    if not fnorm:
        return None

    # Reject excluded tokens strictly (e.g., GrossAmount for Revenue!)
    for bad in spec["excluded_tokens"]:
        if bad in fnorm:
            return None

    # Basic type compatibility check when a concrete ABAP type is known
    base_type = dtype_u.split("(", 1)[0].replace("ABAP.", "").strip()
    if base_type and base_type != "UNKNOWN" and spec["expected_types"]:
        if base_type not in spec["expected_types"]:
            return None

    if fnorm in spec["exact_names"]:
        return FieldMatchType.EXACT_METADATA_MATCH
    if any(tok in fnorm for tok in spec["semantic_tokens"]):
        return FieldMatchType.SEMANTIC_CONCEPT_MATCH
    if lnorm and any(tok in lnorm for tok in spec["exact_names"]):
        return FieldMatchType.CANDIDATE_REQUIRES_VALIDATION
    return None


def _is_live_adt_source(evidence_source: str) -> bool:
    ev_u = (evidence_source or "").strip().upper()
    return ev_u.startswith("SAP_ADT") or ev_u in ("LIVE_SAP_ADT", "LIVE_ADT")


def _search_catalog_for_operand(
    db_path: Path,
    operand_role: str,
    excluded_views_u: Set[str],
    *,
    limit_views: int = 10,
) -> List[CDSViewMetadata]:
    """Strictly read-only search in standalone ``sap_cds.db`` for views matching ``operand_role``.

    Never writes to the DB, never fabricates fields/associations, and preserves
    exact provenance (``LOCAL_SQLITE_DDL_SOURCE`` vs ``LOCAL_SQLITE_CATALOG``).
    """
    spec = _OPERAND_SEARCH_SPECS.get(operand_role)
    if spec is None or not db_path.is_file():
        return []

    patterns: List[str] = []
    for tok in list(spec["exact_names"]) + list(spec["semantic_tokens"]):
        clean = re.sub(r"[^A-Z0-9_]", "", tok.upper())
        if len(clean) >= 4:
            patterns.append(f"%{clean}%")
    patterns = list(dict.fromkeys(patterns))
    if not patterns:
        return []

    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.cursor()
        field_cols = _table_columns(cur, "cds_fields")
        view_cols = _table_columns(cur, "cds_views")
        assoc_cols = _table_columns(cur, "cds_associations")
        if "cds_name" not in field_cols or "fieldname" not in field_cols:
            return []

        where_parts = ["UPPER(fieldname) LIKE ?" for _ in patterns]
        params: List[Any] = list(patterns)
        if "field_label" in field_cols:
            where_parts.extend("UPPER(COALESCE(field_label, '')) LIKE ?" for _ in patterns)
            params.extend(patterns)

        sql_where = f"({' OR '.join(where_parts)})"
        if excluded_views_u:
            excl_sorted = sorted(excluded_views_u)
            placeholders = ", ".join("?" for _ in excl_sorted)
            sql_where = f"{sql_where} AND UPPER(cds_name) NOT IN ({placeholders})"
            params.extend(excl_sorted)

        cur.execute(
            f"SELECT cds_name, fieldname, "
            f"{'field_label' if 'field_label' in field_cols else 'NULL AS field_label'}, "
            f"{'data_type' if 'data_type' in field_cols else 'NULL AS data_type'} "
            f"FROM cds_fields WHERE {sql_where} LIMIT 2000",
            params,
        )
        matched_view_names: List[str] = []
        seen_v: Set[str] = set()
        for row in cur.fetchall():
            vn = str(row["cds_name"] or "").strip().upper()
            if not vn or vn in excluded_views_u or vn in seen_v:
                continue
            mt = _classify_field_for_operand(
                str(row["fieldname"] or ""),
                str(row["field_label"] or ""),
                str(row["data_type"] or ""),
                operand_role,
            )
            if mt is None:
                continue
            seen_v.add(vn)
            matched_view_names.append(vn)
            if len(matched_view_names) >= limit_views:
                break

        results: List[CDSViewMetadata] = []
        for vn in matched_view_names:
            view_row: Optional[Dict[str, Any]] = None
            if "cds_name" in view_cols:
                cur.execute(
                    "SELECT * FROM cds_views WHERE UPPER(cds_name) = UPPER(?) LIMIT 1",
                    (vn,),
                )
                vr = cur.fetchone()
                if vr is not None:
                    view_row = dict(vr)

            select_f = [
                col
                for col in ("cds_name", "fieldname", "field_label", "data_type", "length", "decimals", "is_key", "source", "data_element")
                if col in field_cols
            ]
            cur.execute(
                f"SELECT {', '.join(select_f)} FROM cds_fields WHERE UPPER(cds_name) = UPPER(?)",
                (vn,),
            )
            field_rows = [dict(fr) for fr in cur.fetchall()]
            if not field_rows:
                continue

            assoc_rows: List[Dict[str, Any]] = []
            if "cds_name" in assoc_cols and "target_entity" in assoc_cols:
                select_a = [
                    col
                    for col in ("cds_name", "target_entity", "association_name", "cardinality", "on_condition")
                    if col in assoc_cols
                ]
                cur.execute(
                    f"SELECT {', '.join(select_a)} FROM cds_associations WHERE UPPER(cds_name) = UPPER(?)",
                    (vn,),
                )
                assoc_rows = [dict(ar) for ar in cur.fetchall()]

            raw_ddl = str((view_row or {}).get("source_code") or "")
            if view_row is not None and is_meaningful_ddl(raw_ddl):
                meta = CDSDDLParser.parse_cds_metadata(raw_ddl, object_name=vn)
                if meta.fields:
                    meta.view_name = str(meta.view_name or vn).strip().upper()
                    meta.evidence_source = "LOCAL_SQLITE_DDL_SOURCE"
                    if not meta.package and view_row.get("package"):
                        meta.package = str(view_row["package"])
                    if (not meta.description or meta.description.startswith("CDS View ")) and view_row.get("label"):
                        meta.description = str(view_row["label"])
                    results.append(meta)
                    continue

            meta = _reconstruct_from_indexed_rows(vn, view_row, field_rows, assoc_rows)
            if meta.fields:
                results.append(meta)

        return results
    except (sqlite3.Error, OSError) as exc:
        logger.warning("Read-only catalog recommendation search failed for operand '%s': %s", operand_role, exc)
        return []
    finally:
        conn.close()


def _evaluate_candidate_relationships(
    existing_sources: List[AdaptedSourceView],
    candidate: AdaptedSourceView,
    primary_source: Optional[AdaptedSourceView],
) -> CandidateViewRelationshipEval:
    """Reuse existing RelationshipDiscoveryService, AssociationDependencyResolver, and GrainValidator."""
    combined = list(existing_sources) + [candidate]
    rel_report = RelationshipDiscoveryService.discover(combined)
    cand_rels = [
        r for r in rel_report.relationships
        if r.source_view == candidate.view_name or r.target_view == candidate.view_name
    ]
    assoc_report = AssociationDependencyResolver.analyze(combined)
    eff_primary = primary_source or (existing_sources[0] if existing_sources else candidate)
    grain_report = GrainValidator.validate(combined, eff_primary, rel_report.relationships)

    has_to_many = any(r.is_to_many for r in cand_rels)
    has_lang_text = any(
        r.language_filter is not None
        or (r.target_view == candidate.view_name and candidate.is_text_view and candidate.has_language_key)
        for r in cand_rels
    )
    has_fact_to_fact = any(r.is_fact_to_fact for r in cand_rels)
    has_dup_risk = has_to_many or has_lang_text or (
        has_fact_to_fact and grain_report.integration_strategy in ("UNION_CANDIDATE", "REQUIRES_VALIDATION")
    )
    has_cycle = any(candidate.view_name in cyc for cyc in assoc_report.cycles)

    cand_fanout = [
        fr for fr in grain_report.fanout_risks
        if candidate.view_name in (fr.get("affected_views") or [])
    ]
    warnings: List[str] = []
    blocking: List[str] = []
    for r in cand_rels:
        warnings.extend(r.notes)
    for w in grain_report.warnings:
        if candidate.view_name in w and w not in warnings:
            warnings.append(w)
    for b in assoc_report.blocking_errors:
        if candidate.view_name in b and b not in blocking:
            blocking.append(b)
    if has_cycle and not any("cycle" in b.lower() or "circular" in b.lower() for b in blocking):
        blocking.append(f"Adding '{candidate.view_name}' introduces a multi-view circular association dependency.")
    if not cand_rels and len(existing_sources) >= 1:
        warnings.append(
            f"No verified association, foreign-key, or composite-key link found between "
            f"'{candidate.view_name}' and the currently selected source view(s)."
        )

    grain_ok = (
        grain_report.integration_strategy in ("JOIN_STAR", "SINGLE_SOURCE")
        and not has_fact_to_fact
        and not has_to_many
        and not has_lang_text
        and not has_cycle
        and bool(cand_rels)
    )
    if blocking:
        rel_status = "BLOCKED"
    elif grain_ok and any(r.status == "VERIFIED_METADATA" for r in cand_rels):
        rel_status = "VERIFIED_METADATA"
    else:
        rel_status = "REQUIRES_VALIDATION"

    return CandidateViewRelationshipEval(
        candidate_view=candidate.view_name,
        relationship_count=len(cand_rels),
        relationships=[r.model_dump(mode="json") for r in cand_rels],
        integration_strategy=grain_report.integration_strategy,
        grain_compatible=grain_ok,
        has_to_many_risk=has_to_many,
        has_language_text_risk=has_lang_text,
        has_fact_to_fact_risk=has_fact_to_fact,
        has_measure_duplication_risk=has_dup_risk,
        has_cycle_risk=has_cycle,
        fanout_risks=cand_fanout,
        warnings=list(dict.fromkeys(warnings)),
        blocking_errors=list(dict.fromkeys(blocking)),
        status=rel_status,
    )


def _score_recommendation(
    best_match_type: FieldMatchType,
    operands_addressed_count: int,
    rel_eval: CandidateViewRelationshipEval,
    evidence_source: str,
) -> Tuple[float, Dict[str, float]]:
    """Transparent deterministic rubric (0..100)."""
    match_pts = _MATCH_SCORE_MAP.get(best_match_type, 0.0)
    multi_pts = min(20.0, max(0, operands_addressed_count - 1) * 10.0)

    rel_pts = 0.0
    if rel_eval.status == "VERIFIED_METADATA":
        rel_pts = 20.0
    elif rel_eval.relationship_count > 0:
        rel_pts = 10.0
    if (
        rel_eval.has_to_many_risk
        or rel_eval.has_language_text_risk
        or rel_eval.has_cycle_risk
        or rel_eval.has_measure_duplication_risk
    ):
        rel_pts = max(0.0, rel_pts - 10.0)

    if _is_live_adt_source(evidence_source):
        prov_pts = 15.0
    elif "DDL_SOURCE" in (evidence_source or "").upper():
        prov_pts = 10.0
    elif "SQLITE" in (evidence_source or "").upper() or "CATALOG" in (evidence_source or "").upper():
        prov_pts = 5.0
    else:
        prov_pts = 0.0

    total = round(min(100.0, match_pts + multi_pts + rel_pts + prov_pts), 1)
    return total, {
        "operand_match_quality": match_pts,
        "multi_operand_bonus": multi_pts,
        "relationship_safety": rel_pts,
        "metadata_provenance": prov_pts,
    }


def _expected_operands_for_kpi(
    kpi_name: str,
    formula_id: str,
    reg: FormulaRegistry,
) -> Tuple[List[str], str, List[str]]:
    """Return ``(operand_roles, business_definition, required_parameters)`` for a KPI."""
    norm = _norm_ident(kpi_name)
    if any(k in norm for k in ("averageordervalue", "avgordervalue", "aov")):
        return (
            ["Revenue", "DistinctOrderCount"],
            "Aggregated Revenue / Distinct Order Count (#COUNT_DISTINCT over order header key, NOT ordinary FORMULA_AVERAGE).",
            [],
        )
    if any(k in norm for k in ("opencleared", "openitem", "cleareditem", "monitoropen")):
        return (
            ["PostingDate", "ClearingDate", "AmountOrCountMeasure"],
            "Unmapped operational KPI — define whether open/cleared items represent a key-date snapshot amount, count, or status filter.",
            ["P_KeyDate"],
        )

    fdef = reg.get(formula_id)
    if formula_id == "FORMULA_GROSS_MARGIN_PCT":
        return (
            ["Revenue", "Cost"],
            fdef.business_definition if fdef else "(Aggregated Revenue - Aggregated Cost) / Aggregated Revenue * 100",
            list(fdef.required_parameters) if fdef else [],
        )
    if formula_id == "FORMULA_GROSS_PROFIT":
        return (
            ["Revenue", "Cost"],
            fdef.business_definition if fdef else "Revenue - Cost",
            list(fdef.required_parameters) if fdef else [],
        )
    if formula_id == "FORMULA_REVENUE_TO_COST_RATIO":
        return (
            ["Revenue", "Cost"],
            fdef.business_definition if fdef else "Aggregated Revenue / Aggregated Cost * 100 (distinct from Gross Margin %).",
            list(fdef.required_parameters) if fdef else [],
        )
    if formula_id == "FORMULA_YOY_GROWTH_PCT":
        return (
            ["CurrentPeriodKPI", "PriorYearKPI", "TimePeriod"],
            fdef.business_definition if fdef else "(Current Period KPI - Prior Year KPI) / Prior Year KPI * 100",
            list(fdef.required_parameters) if fdef else ["P_CurrentYear", "P_PreviousYear"],
        )
    if formula_id == "FORMULA_AVG_INVOICE_VALUE":
        return (
            ["Revenue", "DistinctInvoiceCount"],
            fdef.business_definition if fdef else "Aggregated Revenue / Distinct Invoice Count",
            list(fdef.required_parameters) if fdef else [],
        )
    if formula_id == "FORMULA_AVG_SELLING_PRICE":
        return (
            ["Revenue", "Quantity"],
            fdef.business_definition if fdef else "Aggregated Revenue / Compatible Aggregated Quantity",
            list(fdef.required_parameters) if fdef else [],
        )

    if fdef is not None:
        return (list(fdef.required_inputs), fdef.business_definition, list(fdef.required_parameters))
    return ([], "No unambiguous registered formula mapping found; explicit business definition and FormulaIR required.", [])


def _build_operand_meta_from_sources(
    sources: List[AdaptedSourceView],
) -> Dict[str, Dict[str, Optional[str]]]:
    meta: Dict[str, Dict[str, Optional[str]]] = {}
    for sv in sources:
        for f in sv.fields:
            fname = (f.alias or f.name).strip()
            if not fname:
                continue
            anns = {str(k).lower().lstrip("@"): v for k, v in (f.annotations or {}).items()}
            curr_ref = anns.get("semantics.amount.currencycode")
            unit_ref = anns.get("semantics.quantity.unitofmeasure")
            meta.setdefault(
                fname.lower(),
                {
                    "field_name": fname,
                    "source_cds_view": sv.view_name,
                    "source_field": fname,
                    "data_type": (f.abap_type or "UNKNOWN").upper(),
                    "currency_reference": str(curr_ref).strip("'\"") if curr_ref else None,
                    "quantity_reference": str(unit_ref).strip("'\"") if unit_ref else None,
                },
            )
    return meta


class RequirementCoverageService:
    """Computes Multi-CDS KPI requirement coverage and recommends additional CDS views read-only."""

    def __init__(self, formula_registry: Optional[FormulaRegistry] = None) -> None:
        self.formula_registry = formula_registry or FormulaRegistry()

    def analyze_from_plan_result(
        self,
        plan_result: AnalyticalPlanResult,
        *,
        db_path: Optional[Path] = None,
        candidate_views_pool: Optional[List[CDSViewMetadata]] = None,
        max_recommendations: int = 15,
    ) -> RequirementCoverageReport:
        """Analyze coverage directly from an ``AnalyticalPlanResult`` without mutating the model."""
        sources = list(plan_result.adapter_bundle.source_views)
        model = plan_result.analytical_model
        selected_names = [s.view_name for s in sources]
        excluded_u = {s.view_name.upper() for s in sources}
        primary = next(
            (
                s for s in sources
                if model and any(sv.cds_view_name == s.view_name and sv.role == "PRIMARY" for sv in model.source_views)
            ),
            sources[0] if sources else None,
        )
        operand_meta = _build_operand_meta_from_sources(sources)
        derived_meta: Dict[str, Dict[str, Optional[str]]] = {}
        if model:
            for f in model.formulas:
                if f.result_semantics == "AMOUNT":
                    derived_meta[f.alias.lower()] = {
                        "field_name": f.alias,
                        "source_cds_view": model.cube_name,
                        "source_field": f.alias,
                        "data_type": "CURR",
                        "currency_reference": f.currency_reference,
                        "quantity_reference": None,
                    }

        available_params_low: Set[str] = set()
        for sv in sources:
            for p in sv.parameters:
                pname = str(p.get("name") or p.get("parameter_name") or "").strip().lower()
                if pname:
                    available_params_low.add(pname)
        if model:
            for p in model.parameters:
                available_params_low.add(p.name.lower())

        evidence_summary = plan_result.evidence_summary or _build_evidence_summary(sources)
        rel_complete = (
            "COMPLETE"
            if not plan_result.relationship_report.disconnected_views
            and not plan_result.association_closure.required_missing_targets
            and not plan_result.association_closure.cycles
            and not plan_result.association_closure.unsafe_to_many
            else "REQUIRES_VALIDATION"
        )
        grain_compat_global = (
            "COMPATIBLE"
            if plan_result.grain_report.integration_strategy in ("SINGLE_SOURCE", "JOIN_STAR")
            and not plan_result.grain_report.blocking_errors
            else (
                "UNION_CANDIDATE"
                if plan_result.grain_report.integration_strategy == "UNION_CANDIDATE"
                else "MISMATCH"
            )
        )

        # 1. Inspect every KPI from formula_checks (plus any unresolved calculated candidates)
        kpi_reports: List[KPICoverageReport] = []
        missing_roles_needed: Dict[str, Set[str]] = {}  # operand_role -> set of KPI names needing it
        all_missing_summary: List[str] = []

        seen_kpis: Set[str] = set()
        for fc in plan_result.formula_checks:
            kpi_name = fc.alias
            seen_kpis.add(kpi_name.lower())
            roles, biz_def, req_params = _expected_operands_for_kpi(
                kpi_name, fc.formula_id, self.formula_registry
            )
            missing_params = list(
                dict.fromkeys(
                    list(fc.missing_parameters)
                    + [p for p in req_params if p.lower() not in available_params_low]
                )
            )
            param_status = (
                "NOT_REQUIRED"
                if not req_params and not missing_params
                else ("MISSING_PARAMETERS" if missing_params else "COMPLETE")
            )

            operand_details: List[OperandGap] = []
            avail_ops: List[str] = []
            miss_ops: List[str] = []
            curr_refs_seen: Set[str] = set()

            for role in roles:
                spec = _OPERAND_SEARCH_SPECS.get(role)
                if spec is None:
                    # Generic registered input role not in search table
                    satisfied = fc.compatible
                    if satisfied:
                        avail_ops.append(role)
                    else:
                        miss_ops.append(role)
                        missing_roles_needed.setdefault(role, set()).add(kpi_name)
                    operand_details.append(
                        OperandGap(
                            operand_role=role,
                            description=f"Required operand '{role}' for {fc.formula_id}.",
                            satisfied=satisfied,
                        )
                    )
                    continue

                hits = _find_operand_candidates(operand_meta, derived_meta, role)
                formatted = _format_operand_candidates(hits)
                if len(hits) == 1:
                    avail_ops.append(f"{role} ({formatted[0]})")
                    if hits[0].get("currency_reference"):
                        curr_refs_seen.add(str(hits[0]["currency_reference"]))
                    operand_details.append(
                        OperandGap(
                            operand_role=role,
                            description=spec["description"],
                            available_fields=formatted,
                            evidence=[f"Matched mapped field {formatted[0]} (type={hits[0].get('data_type')})."],
                            satisfied=True,
                        )
                    )
                elif len(hits) > 1:
                    avail_ops.append(f"{role} (ambiguous: {', '.join(formatted)})")
                    miss_ops.append(f"Disambiguate {role}")
                    missing_roles_needed.setdefault(role, set()).add(kpi_name)
                    operand_details.append(
                        OperandGap(
                            operand_role=role,
                            description=spec["description"],
                            available_fields=formatted,
                            ambiguous_candidates=formatted,
                            evidence=[f"{len(hits)} candidate fields match '{role}'; human disambiguation required."],
                            satisfied=False,
                        )
                    )
                else:
                    miss_ops.append(role)
                    missing_roles_needed.setdefault(role, set()).add(kpi_name)
                    operand_details.append(
                        OperandGap(
                            operand_role=role,
                            description=spec["description"],
                            evidence=[f"No verified field matching '{role}' found in selected source view(s)."],
                            satisfied=False,
                        )
                    )

            # Currency compatibility check for amount/margin KPIs
            if fc.formula_id in ("FORMULA_GROSS_MARGIN_PCT", "FORMULA_GROSS_PROFIT", "FORMULA_REVENUE_TO_COST_RATIO"):
                if len(curr_refs_seen) > 1:
                    curr_compat = "INCOMPATIBLE"
                elif len(curr_refs_seen) == 1:
                    curr_compat = "COMPATIBLE"
                else:
                    curr_compat = "MISSING_REFERENCE"
            else:
                curr_compat = "NOT_APPLICABLE" if fc.formula_id in ("UNMAPPED", "UNMAPPED_AOV") else "UNKNOWN"

            # Honest coverage status
            is_unmapped = fc.formula_id in ("UNMAPPED", "UNMAPPED_AOV")
            if is_unmapped:
                f_status = fc.formula_id
                cov_status = CoverageStatus.UNMAPPED
            elif fc.compatible and not missing_params and curr_compat != "INCOMPATIBLE":
                f_status = "COMPATIBLE"
                cov_status = CoverageStatus.COMPLETE
            elif missing_params and not any(not od.satisfied for od in operand_details):
                f_status = "INCOMPLETE"
                cov_status = CoverageStatus.MISSING_PARAMETERS
            elif avail_ops and miss_ops:
                f_status = "INCOMPLETE"
                cov_status = CoverageStatus.PARTIALLY_COVERED
            elif miss_ops:
                f_status = "INCOMPLETE"
                cov_status = CoverageStatus.MISSING_FIELDS
            elif curr_compat == "INCOMPATIBLE":
                f_status = "INCOMPATIBLE"
                cov_status = CoverageStatus.REQUIRES_VALIDATION
            else:
                f_status = "INCOMPLETE" if not fc.compatible else "COMPATIBLE"
                cov_status = CoverageStatus.REQUIRES_VALIDATION

            for mo in miss_ops:
                entry = f"{kpi_name}: {mo}"
                if entry not in all_missing_summary:
                    all_missing_summary.append(entry)

            kpi_reports.append(
                KPICoverageReport(
                    kpi_name=kpi_name,
                    formula_id=fc.formula_id,
                    formula_status=f_status,
                    business_definition=biz_def,
                    can_compile=bool(fc.compatible),
                    required_operands=roles,
                    available_operands=avail_ops,
                    missing_operands=miss_ops,
                    operand_details=operand_details,
                    required_parameters=req_params,
                    missing_parameters=missing_params,
                    parameter_completeness=param_status,
                    relationship_completeness=rel_complete,
                    currency_unit_compatibility=curr_compat,
                    grain_compatibility=grain_compat_global,
                    coverage_status=cov_status,
                    notes=list(fc.errors) + list(fc.warnings),
                )
            )

        # Also capture any unresolved non-calculated required fields in the summary
        for unf in plan_result.unresolved_fields:
            if unf.requested_field.lower() not in seen_kpis:
                all_missing_summary.append(f"Field '{unf.requested_field}' ({unf.reason or 'unresolved'})")

        # 2. Discover & evaluate candidate additional CDS views (strictly read-only, never auto-added!)
        target_db = Path(db_path) if db_path is not None else get_cds_db_path()
        pool_views: List[CDSViewMetadata] = []
        seen_pool: Set[str] = set()

        for cv in candidate_views_pool or []:
            cn = cv.view_name.strip().upper()
            if not cn or cn in excluded_u or cn in seen_pool:
                continue
            seen_pool.add(cn)
            pool_views.append(cv)

        for role in sorted(missing_roles_needed.keys()):
            if role not in _OPERAND_SEARCH_SPECS:
                continue
            found_views = _search_catalog_for_operand(target_db, role, excluded_u | seen_pool)
            for fv in found_views:
                cn = fv.view_name.strip().upper()
                if cn not in seen_pool and cn not in excluded_u:
                    seen_pool.add(cn)
                    pool_views.append(fv)

        recommendations: List[RecommendedCDSView] = []
        rel_evals: List[CandidateViewRelationshipEval] = []
        rec_by_role: Dict[str, List[str]] = {}

        for cand_meta in pool_views:
            if not cand_meta.fields:
                continue
            matching_fields: List[Dict[str, Any]] = []
            addressed_roles: List[str] = []
            kpis_helped: Set[str] = set()
            best_mt = FieldMatchType.UNRESOLVED

            for role, kpi_set in missing_roles_needed.items():
                if role not in _OPERAND_SEARCH_SPECS:
                    continue
                role_matched = False
                for fld in cand_meta.fields:
                    fname = (fld.alias or fld.name).strip()
                    mt = _classify_field_for_operand(
                        fname,
                        fld.description or "",
                        fld.data_type or fld.abap_type or "",
                        role,
                    )
                    if mt is None:
                        continue
                    role_matched = True
                    if _MATCH_PRIORITY[mt] > _MATCH_PRIORITY[best_mt]:
                        best_mt = mt
                    matching_fields.append({
                        "field_name": fname,
                        "data_type": fld.data_type or fld.abap_type or "UNKNOWN",
                        "field_label": fld.description or fname,
                        "is_key": bool(fld.is_key),
                        "match_type": mt.value,
                        "matched_operand": role,
                    })
                if role_matched:
                    addressed_roles.append(role)
                    kpis_helped.update(kpi_set)

            if not addressed_roles:
                continue

            adapted_bundle = MultiCDSAdapter.adapt(
                RequirementAnalysisResult(status="completed", s4hana_release=plan_result.sap_release),
                [cand_meta],
                sap_release=plan_result.sap_release,
            )
            if not adapted_bundle.source_views:
                continue
            cand_adapted = adapted_bundle.source_views[0]
            rel_eval = _evaluate_candidate_relationships(sources, cand_adapted, primary)
            rel_evals.append(rel_eval)

            ev_src = (cand_meta.evidence_source or "LOCAL_SQLITE_CATALOG").strip()
            live_verified = _is_live_adt_source(ev_src)
            verif_status = (
                MetadataVerificationStatus.VERIFIED_IN_ADT
                if live_verified and best_mt == FieldMatchType.EXACT_METADATA_MATCH
                else MetadataVerificationStatus.REQUIRES_VALIDATION
            )
            score, breakdown = _score_recommendation(best_mt, len(addressed_roles), rel_eval, ev_src)

            rel_assocs = [
                {
                    "name": a.name,
                    "target_entity": a.target_entity,
                    "cardinality": a.cardinality,
                    "on_condition": a.on_condition,
                }
                for a in (cand_meta.associations or [])[:10]
            ]
            rec_warnings = list(rel_eval.warnings) + list(rel_eval.blocking_errors)
            if not live_verified:
                rec_warnings.append(
                    f"Metadata from '{ev_src}' has NOT been verified against live SAP ADT."
                )
            if best_mt != FieldMatchType.EXACT_METADATA_MATCH:
                rec_warnings.append(
                    f"Match classification is '{best_mt.value}' (semantic/candidate) — human validation required."
                )

            explanation = (
                f"Recommended '{cand_adapted.view_name}' to address missing operand(s) "
                f"{', '.join(addressed_roles)} for KPI(s) {', '.join(sorted(kpis_helped))} "
                f"({best_mt.value}, score={score}, relationship={rel_eval.status})."
            )
            recommendations.append(
                RecommendedCDSView(
                    cds_view_name=cand_adapted.view_name,
                    description=cand_adapted.description,
                    layer=cand_adapted.vdm_layer,
                    matching_fields=matching_fields,
                    missing_operands_addressed=sorted(addressed_roles),
                    kpis_helped=sorted(kpis_helped),
                    match_type=best_mt,
                    match_score=score,
                    score_breakdown=breakdown,
                    evidence_source=ev_src,
                    verification_status=verif_status,
                    live_adt_verified=live_verified,
                    relevant_associations=rel_assocs,
                    relationship_evaluation=rel_eval,
                    explanation=explanation,
                    warnings=list(dict.fromkeys(rec_warnings)),
                    auto_added=False,
                )
            )
            for role in addressed_roles:
                rec_by_role.setdefault(role, []).append(cand_adapted.view_name)

        recommendations.sort(key=lambda r: (-r.match_score, r.cds_view_name))
        recommendations = recommendations[:max_recommendations]

        # Attach candidate/recommended view names back onto each KPI report
        for kr in kpi_reports:
            cands: List[str] = []
            for od in kr.operand_details:
                if not od.satisfied:
                    for v in rec_by_role.get(od.operand_role, []):
                        if v not in cands:
                            cands.append(v)
            kr.candidate_views = cands
            kr.recommended_views = [r.cds_view_name for r in recommendations if r.cds_view_name in cands]

        # 3. Build honest ModelReadinessSummary (never READY if anything is unresolved/missing/blocked!)
        complete_cnt = sum(1 for k in kpi_reports if k.coverage_status == CoverageStatus.COMPLETE)
        partial_cnt = sum(1 for k in kpi_reports if k.coverage_status == CoverageStatus.PARTIALLY_COVERED)
        miss_fld_cnt = sum(1 for k in kpi_reports if k.coverage_status == CoverageStatus.MISSING_FIELDS)
        miss_par_cnt = sum(1 for k in kpi_reports if k.coverage_status == CoverageStatus.MISSING_PARAMETERS)
        req_val_cnt = sum(1 for k in kpi_reports if k.coverage_status == CoverageStatus.REQUIRES_VALIDATION)
        unmapped_cnt = sum(1 for k in kpi_reports if k.coverage_status == CoverageStatus.UNMAPPED)
        has_blocking = bool(plan_result.blocking_reasons)

        if has_blocking and recommendations and (partial_cnt + miss_fld_cnt + unmapped_cnt > 0):
            readiness_status = "REQUIRES_ADDITIONAL_VIEWS"
        elif has_blocking:
            readiness_status = "BLOCKED"
        elif plan_result.status == "REQUIRES_VALIDATION" or req_val_cnt > 0 or miss_par_cnt > 0 or unmapped_cnt > 0 or partial_cnt > 0 or miss_fld_cnt > 0:
            readiness_status = "REQUIRES_VALIDATION"
        else:
            readiness_status = "READY_FOR_REVIEW"

        ready_for_approval = (
            readiness_status == "READY_FOR_REVIEW"
            and not has_blocking
            and len(plan_result.unresolved_fields) == 0
        )
        summary_msg = (
            f"{complete_cnt}/{len(kpi_reports)} KPI(s) fully covered; "
            f"{partial_cnt} partially covered, {miss_fld_cnt} missing fields, "
            f"{miss_par_cnt} missing parameters, {unmapped_cnt} unmapped, "
            f"{len(plan_result.unresolved_fields)} unresolved field(s). "
            f"{len(recommendations)} additional CDS view candidate(s) recommended "
            "(none auto-added; explicit user selection required)."
        )

        readiness = ModelReadinessSummary(
            readiness_status=readiness_status,
            total_kpis=len(kpi_reports),
            complete_kpis=complete_cnt,
            partially_covered_kpis=partial_cnt,
            missing_field_kpis=miss_fld_cnt,
            missing_parameter_kpis=miss_par_cnt,
            requires_validation_kpis=req_val_cnt,
            unmapped_kpis=unmapped_cnt,
            total_unresolved_fields=len(plan_result.unresolved_fields),
            recommended_additional_view_count=len(recommendations),
            has_blocking_issues=has_blocking,
            all_live_adt_verified=bool(evidence_summary.get("all_live_adt_verified", False)),
            uses_local_metadata=bool(evidence_summary.get("uses_local_metadata", True)),
            ready_for_approval=ready_for_approval,
            summary=summary_msg,
        )

        report_warnings = list(plan_result.warnings)
        if recommendations:
            report_warnings.append(
                "Recommended additional CDS views are informational candidates only and were NOT "
                "added to the AnalyticalModel. Review relationship/grain notes and explicitly select "
                "views to recalculate a new plan version."
            )

        return RequirementCoverageReport(
            plan_id=plan_result.plan_id,
            model_version=plan_result.model_version,
            sap_release=plan_result.sap_release,
            selected_views=selected_names,
            kpi_coverage=kpi_reports,
            missing_operands_summary=all_missing_summary,
            recommended_views=recommendations,
            relationship_evidence=rel_evals,
            evidence_summary=evidence_summary,
            readiness=readiness,
            auto_added_views=[],
            user_selection_required=True,
            warnings=list(dict.fromkeys(report_warnings)),
        )

    def analyze(
        self,
        requirement_result: RequirementAnalysisResult,
        selected_views: List[CDSViewMetadata],
        *,
        sap_release: Optional[str] = None,
        db_path: Optional[Path] = None,
        candidate_views_pool: Optional[List[CDSViewMetadata]] = None,
        extra_formulas: Optional[List[Any]] = None,
        max_recommendations: int = 15,
    ) -> RequirementCoverageReport:
        """Convenience wrapper running ``AnalyticalModelPlanner`` first, then computing coverage."""
        from src.services.analytical_cds_generation.planning.analytical_model_planner import (
            AnalyticalModelPlanner,
        )

        plan_res = AnalyticalModelPlanner(formula_registry=self.formula_registry).plan(
            requirement_result,
            selected_views,
            sap_release=sap_release,
            extra_formulas=extra_formulas,
        )
        return self.analyze_from_plan_result(
            plan_res,
            db_path=db_path,
            candidate_views_pool=candidate_views_pool,
            max_recommendations=max_recommendations,
        )
