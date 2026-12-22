"""Multi-CDS Adapter connecting standalone Requirement Intelligence and CDS Discovery.

Adapts existing ``RequirementAnalysisResult`` + multiple discovered ``CDSViewMetadata``
objects (``src.sap.models``) into structured source and field mappings ready for
analytical classification, relationship discovery, grain validation, and
``AnalyticalModel`` planning.

Guarantees:
- Never fabricates physical field names or joins.
- Never promotes semantic/concept matches to verified physical SAP fields.
- Preserves original CDS view names, field names, metadata verification status,
  discovery scores, and evidence provenance.
"""

from __future__ import annotations

import re
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from src.sap.models import CDSFieldMetadata, CDSViewMetadata
from src.services.requirement_intelligence.models import (
    MetadataVerificationStatus,
    RequiredFieldPayload,
    RequirementAnalysisResult,
    SemanticFieldCandidate,
)


class FieldMatchType(str, Enum):
    """Distinguishes exact physical matches from semantic, candidate, and unresolved fields."""

    EXACT_METADATA_MATCH = "EXACT_METADATA_MATCH"
    SEMANTIC_CONCEPT_MATCH = "SEMANTIC_CONCEPT_MATCH"
    CANDIDATE_REQUIRES_VALIDATION = "CANDIDATE_REQUIRES_VALIDATION"
    UNRESOLVED = "UNRESOLVED"


class AdaptedSourceView(BaseModel):
    """Normalized snapshot of an existing discovered ``CDSViewMetadata`` view."""

    view_name: str
    description: str = ""
    vdm_layer: str = "BASIC"
    source_type: str = "view_entity"
    source_tables: List[str] = Field(default_factory=list)
    parameters: List[Dict[str, str]] = Field(default_factory=list)
    fields: List[CDSFieldMetadata] = Field(default_factory=list)
    associations: List[Dict[str, Any]] = Field(default_factory=list)
    annotations: Dict[str, Any] = Field(default_factory=dict)
    key_fields: List[str] = Field(default_factory=list)
    has_language_key: bool = False
    language_field: Optional[str] = None
    has_measures: bool = False
    is_text_view: bool = False
    is_dimension_view: bool = False
    discovery_score: Optional[float] = None
    discovery_evidence: List[str] = Field(default_factory=list)
    evidence_source: str = ""
    verification_status: MetadataVerificationStatus = MetadataVerificationStatus.VERIFIED_IN_CATALOG


class AdaptedFieldMapping(BaseModel):
    """Traceable mapping between a requested business/technical field and discovered CDS metadata."""

    requested_field: str
    semantic_type: str = "REQUIREMENT"  # MEASURE | DIMENSION | REQUIREMENT
    field_type: str = "DIRECT"  # DIRECT | DERIVED | CALCULATED | AGGREGATED | FILTER/CONDITION
    match_type: FieldMatchType = FieldMatchType.UNRESOLVED
    cds_view_name: Optional[str] = None
    cds_field_name: Optional[str] = None
    abap_type: str = "UNKNOWN"
    is_key: bool = False
    currency_reference: Optional[str] = None
    quantity_reference: Optional[str] = None
    alternatives: List[Dict[str, str]] = Field(default_factory=list)
    verification_status: MetadataVerificationStatus = MetadataVerificationStatus.REQUIRES_VALIDATION
    confidence: float = 0.0
    evidence: str = ""
    reason: str = ""
    source_requirement_id: Optional[str] = None
    underlying_concepts: List[str] = Field(default_factory=list)
    calculation_approach: str = ""


class AdaptedAnalyticalRequirement(BaseModel):
    """Analytical requirement intent preserved separately from physical CDS field mappings."""

    name: str
    original_text: str = ""
    requirement_type: str = "Analytical Requirement"
    classification: str = "Analytical Requirement"
    source_requirement_id: Optional[str] = None
    source_requirement_ids: List[str] = Field(default_factory=list)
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
    verification_status: MetadataVerificationStatus = MetadataVerificationStatus.REQUIRES_VALIDATION
    status: str = "REQUIRES_VALIDATION"
    resolution_note: str = ""


class AdaptedMultiCDSBundle(BaseModel):
    """Structured adapter output handed into classification, relationship discovery, and planning."""

    domain: str = ""
    business_objective: str = ""
    sap_release: str = "2023"
    source_views: List[AdaptedSourceView] = Field(default_factory=list)
    field_mappings: List[AdaptedFieldMapping] = Field(default_factory=list)
    unresolved_fields: List[AdaptedFieldMapping] = Field(default_factory=list)
    calculated_candidates: List[SemanticFieldCandidate] = Field(default_factory=list)
    analytical_requirements: List[AdaptedAnalyticalRequirement] = Field(default_factory=list)
    source_requirement_ids: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


# Conservative business-concept synonym hints (ALWAYS classified as SEMANTIC_CONCEPT_MATCH
# or CANDIDATE_REQUIRES_VALIDATION — never promoted to EXACT_METADATA_MATCH).
_CONCEPT_SYNONYMS: Dict[str, Tuple[str, ...]] = {
    "revenue": ("netamount", "netrevenue", "totalnetamount", "netwr", "salesamount"),
    "netrevenue": ("netamount", "totalnetamount", "billingdocumentnetamount", "netwr"),
    "salesvolume": ("netamount", "salesamount", "billingquantity", "orderquantity"),
    "cost": ("costamount", "totalcost", "wavwr", "stprs", "verpr"),
    "quantity": ("billingquantity", "orderquantity", "quantity", "fkimg", "kwmeng", "menge", "labst"),
    "billedquantity": ("billingquantity", "fkimg", "quantity"),
    "orderquantity": ("orderquantity", "kwmeng", "menge"),
    "stockquantity": ("matlwrhsstkqtyinmatlbaseunit", "stockquantity", "labst"),
    "customer": ("customer", "soldtoparty", "billtoparty", "kunnr", "kunag"),
    "soldtoparty": ("soldtoparty", "customer", "kunag"),
    "material": ("material", "product", "matnr"),
    "product": ("product", "material", "matnr"),
    "supplier": ("supplier", "vendor", "lifnr"),
    "companycode": ("companycode", "bukrs"),
    "salesorganization": ("salesorganization", "vkorg"),
    "plant": ("plant", "werks"),
    "storagelocation": ("storagelocation", "lgort"),
    "billingdocument": ("billingdocument", "vbeln"),
    "billingdocumentitem": ("billingdocumentitem", "posnr"),
    "billingdate": ("billingdocumentdate", "billingdate", "fkdat"),
    "postingdate": ("postingdate", "budat"),
    "period": ("fiscalperiod", "calendarmonth", "postingdate", "billingdocumentdate", "fiscalyearperiod", "poper", "monat"),
    "currency": ("transactioncurrency", "companycodecurrency", "documentcurrency", "waerk", "waers"),
    "unit": ("billingquantityunit", "baseunit", "orderquantityunit", "salesunit", "vrkme", "meins"),
    "customername": ("customername", "organizationbpname1", "name1"),
    "materialdescription": ("productname", "productdescription", "materialname", "maktx"),
}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _extract_ref(anns: Dict[str, Any], *keys: str) -> Optional[str]:
    lower_map = {str(k).lower().lstrip("@"): v for k, v in (anns or {}).items()}
    for key in keys:
        val = lower_map.get(key.lower())
        if val is not None and str(val).strip():
            return str(val).strip().strip("'\"")
    return None


def _is_language_field(fld: CDSFieldMetadata) -> bool:
    anns = {str(k).lower().lstrip("@"): v for k, v in (fld.annotations or {}).items()}
    if anns.get("semantics.language") is True or str(anns.get("semantics.language", "")).lower() == "true":
        return True
    abap_u = (fld.abap_type or "").upper()
    name_u = (fld.alias or fld.name).upper()
    return abap_u == "LANG" or name_u in ("SPRAS", "LANGU", "LANGUAGE")


def _extract_source_view(
    view: CDSViewMetadata,
    *,
    discovery_score: Optional[float] = None,
    discovery_evidence: Optional[List[str]] = None,
) -> AdaptedSourceView:
    """Convert a standalone ``CDSViewMetadata`` DTO into ``AdaptedSourceView``."""
    header_anns: Dict[str, Any] = {}
    for ann in view.annotations or []:
        if (ann.scope or "HEADER").upper() == "HEADER":
            header_anns[ann.name.lstrip("@")] = ann.value

    header_low = {k.lower(): str(v).upper().replace("#", "") for k, v in header_anns.items()}
    data_cat = header_low.get("analytics.datacategory", "") or header_low.get("objectmodel.datacategory", "")
    is_text = data_cat == "TEXT" or (
        any(_is_language_field(f) for f in view.fields)
        and any(
            str({str(k).lower().lstrip("@"): v for k, v in (f.annotations or {}).items()}.get("semantics.text", "")).lower() == "true"
            for f in view.fields
        )
    )
    is_dim = data_cat == "DIMENSION"
    lang_fld = next((f.alias or f.name for f in view.fields if _is_language_field(f)), None)
    key_fields = [f.alias or f.name for f in view.fields if f.is_key]
    has_meas = any((f.abap_type or "").upper() in ("CURR", "QUAN") for f in view.fields)

    assocs = [
        {
            "name": a.name,
            "target_entity": a.target_entity,
            "cardinality": a.cardinality,
            "on_condition": a.on_condition,
            "is_exposed": a.is_exposed,
            "evidence_source": a.evidence_source,
            "evidence_detail": a.evidence_detail,
        }
        for a in (view.associations or [])
    ]

    raw_ev_src = (view.evidence_source or "").strip()
    ev_src_u = raw_ev_src.upper()
    is_live_adt = ev_src_u.startswith("SAP_ADT") or ev_src_u in ("LIVE_SAP_ADT", "LIVE_ADT")
    verif_status = (
        MetadataVerificationStatus.VERIFIED_IN_ADT
        if is_live_adt
        else MetadataVerificationStatus.VERIFIED_IN_CATALOG
    )

    return AdaptedSourceView(
        view_name=view.view_name.strip().upper(),
        description=view.description or "",
        vdm_layer=view.layer.value if hasattr(view.layer, "value") else str(view.layer),
        source_type=view.source_type or "view_entity",
        source_tables=[t.strip().upper() for t in (view.source_tables or []) if t and t.strip()],
        parameters=list(view.parameters or []),
        fields=list(view.fields or []),
        associations=assocs,
        annotations=header_anns,
        key_fields=key_fields,
        has_language_key=lang_fld is not None,
        language_field=lang_fld,
        has_measures=has_meas,
        is_text_view=is_text,
        is_dimension_view=is_dim,
        discovery_score=discovery_score,
        discovery_evidence=list(discovery_evidence or []),
        evidence_source=raw_ev_src,
        verification_status=verif_status,
    )


def _match_field_in_sources(
    req_field: RequiredFieldPayload,
    sources: List[AdaptedSourceView],
    existing_view_priority: Dict[str, int],
) -> AdaptedFieldMapping:
    """Resolve one ``RequiredFieldPayload`` against discovered ``AdaptedSourceView`` objects.

    Match hierarchy (never promotes semantic/candidate hits to EXACT_METADATA_MATCH):
    1. Verified CDS view/field match from Requirement Intelligence (if present in supplied views)
    2. Exact technical field name or alias match across discovered views
    3. Variant match (exact match on user/RI variant against physical field name/alias)
    4. Conservative concept synonym or description match (SEMANTIC_CONCEPT_MATCH / REQUIRES_VALIDATION)
    5. Otherwise UNRESOLVED with explicit explanation.
    """
    raw_name = req_field.name.strip()
    target_norm = _norm(raw_name)
    sem_type = req_field.semantic_type or "REQUIREMENT"
    ftype = req_field.field_type.value if hasattr(req_field.field_type, "value") else str(req_field.field_type)
    variant_norms = {_norm(v) for v in (req_field.variants or []) if v and _norm(v)}
    syn_norms = set(_CONCEPT_SYNONYMS.get(target_norm, ()))

    # Suggested explicit target from Requirement Intelligence
    pref_view = (req_field.verified_cds_view or "").strip().upper()
    pref_field = (req_field.verified_cds_field or req_field.suggested_sap_field or "").strip()

    exact_hits: List[Tuple[int, AdaptedSourceView, CDSFieldMetadata, str]] = []
    variant_hits: List[Tuple[int, AdaptedSourceView, CDSFieldMetadata, str]] = []
    semantic_hits: List[Tuple[int, AdaptedSourceView, CDSFieldMetadata, str]] = []

    for src in sources:
        prio = existing_view_priority.get(src.view_name, 999)
        for fld in src.fields:
            phys_name = (fld.alias or fld.name).strip()
            raw_fld_name = fld.name.strip()
            phys_norm = _norm(phys_name)
            raw_norm = _norm(raw_fld_name)
            desc_norm = _norm(fld.description)

            # Tier 1: Exact match against verified_cds_view + field OR exact field name/alias
            if pref_view and pref_field and src.view_name == pref_view and _norm(pref_field) in (phys_norm, raw_norm):
                exact_hits.append((prio - 100, src, fld, f"Exact verified mapping {src.view_name}.{phys_name}"))
            elif target_norm and target_norm in (phys_norm, raw_norm):
                exact_hits.append((prio, src, fld, f"Exact metadata field match {src.view_name}.{phys_name}"))
            elif phys_norm in variant_norms or raw_norm in variant_norms:
                variant_hits.append((prio, src, fld, f"Matched variant to {src.view_name}.{phys_name}"))
            elif (
                phys_norm in syn_norms
                or raw_norm in syn_norms
                or (len(target_norm) >= 4 and desc_norm and target_norm == desc_norm)
            ):
                semantic_hits.append((prio, src, fld, f"Semantic concept match to {src.view_name}.{phys_name}"))

    def _build_hit(
        hits: List[Tuple[int, AdaptedSourceView, CDSFieldMetadata, str]],
        match_type: FieldMatchType,
        verif_status: MetadataVerificationStatus,
        confidence: float,
    ) -> AdaptedFieldMapping:
        ordered = sorted(hits, key=lambda h: (h[0], h[1].view_name, h[2].alias or h[2].name))
        _, best_src, best_fld, ev = ordered[0]
        best_field_name = (best_fld.alias or best_fld.name).strip()
        alts = [
            {
                "cds_view": s.view_name,
                "cds_field": (f.alias or f.name).strip(),
                "abap_type": (f.abap_type or "UNKNOWN").upper(),
            }
            for _, s, f, _ in ordered[1:5]
        ]
        # Ambiguous if multiple distinct views/fields match semantically or via variants
        eff_match = match_type
        eff_status = verif_status
        reason = ev
        if match_type != FieldMatchType.EXACT_METADATA_MATCH and len(ordered) > 1:
            eff_match = FieldMatchType.CANDIDATE_REQUIRES_VALIDATION
            eff_status = MetadataVerificationStatus.REQUIRES_VALIDATION
            reason = f"{ev}; {len(ordered)} candidate matches found — human verification required."
        elif match_type == FieldMatchType.EXACT_METADATA_MATCH and len({(s.view_name, f.alias or f.name) for _, s, f, _ in ordered}) > 1:
            # Exact match exists in multiple views; pick highest-priority view cleanly while recording alternatives
            reason = f"{ev} (selected highest-priority source; {len(ordered) - 1} alternative(s) recorded)."

        curr_ref = _extract_ref(best_fld.annotations, "Semantics.amount.currencyCode")
        unit_ref = _extract_ref(best_fld.annotations, "Semantics.quantity.unitOfMeasure")
        return AdaptedFieldMapping(
            requested_field=raw_name,
            semantic_type=sem_type,
            field_type=ftype,
            match_type=eff_match,
            cds_view_name=best_src.view_name,
            cds_field_name=best_field_name,
            abap_type=(best_fld.abap_type or "UNKNOWN").upper(),
            is_key=bool(best_fld.is_key),
            currency_reference=curr_ref,
            quantity_reference=unit_ref,
            alternatives=alts,
            verification_status=eff_status,
            confidence=confidence,
            evidence=ev,
            reason=reason,
            source_requirement_id=req_field.source_requirement_id,
            underlying_concepts=list(req_field.underlying_concepts or []),
            calculation_approach=req_field.calculation_approach or "",
        )

    if exact_hits:
        _, best_src, _, _ = sorted(exact_hits, key=lambda h: h[0])[0]
        return _build_hit(
            exact_hits,
            FieldMatchType.EXACT_METADATA_MATCH,
            best_src.verification_status,
            1.0,
        )
    if variant_hits:
        return _build_hit(
            variant_hits,
            FieldMatchType.CANDIDATE_REQUIRES_VALIDATION,
            MetadataVerificationStatus.REQUIRES_VALIDATION,
            0.85,
        )
    if semantic_hits:
        return _build_hit(
            semantic_hits,
            FieldMatchType.SEMANTIC_CONCEPT_MATCH,
            MetadataVerificationStatus.REQUIRES_VALIDATION,
            0.7,
        )

    return AdaptedFieldMapping(
        requested_field=raw_name,
        semantic_type=sem_type,
        field_type=ftype,
        match_type=FieldMatchType.UNRESOLVED,
        verification_status=MetadataVerificationStatus.NOT_FOUND,
        confidence=0.0,
        evidence="No matching physical field found in any supplied CDSViewMetadata.",
        reason=f"Requested field '{raw_name}' could not be mapped to any discovered CDS view.",
        source_requirement_id=req_field.source_requirement_id,
        underlying_concepts=list(req_field.underlying_concepts or []),
        calculation_approach=req_field.calculation_approach or "",
    )


class MultiCDSAdapter:
    """Adapts Requirement Intelligence outputs + multiple discovered CDS views for Slice 3B planning."""

    @staticmethod
    def adapt(
        requirement_result: RequirementAnalysisResult,
        discovered_views: List[CDSViewMetadata],
        *,
        discovery_scores: Optional[Dict[str, float]] = None,
        discovery_evidence: Optional[Dict[str, List[str]]] = None,
        sap_release: Optional[str] = None,
    ) -> AdaptedMultiCDSBundle:
        """Build an ``AdaptedMultiCDSBundle`` without inventing views, fields, or verification claims."""
        warnings: List[str] = []
        scores_u = {k.strip().upper(): float(v) for k, v in (discovery_scores or {}).items()}
        ev_u = {k.strip().upper(): list(v) for k, v in (discovery_evidence or {}).items()}

        # Deduplicate views preserving caller order (case-insensitive)
        sources: List[AdaptedSourceView] = []
        seen_views: set[str] = set()
        for view in discovered_views or []:
            vname = view.view_name.strip().upper()
            if vname in seen_views:
                continue
            seen_views.add(vname)
            sources.append(
                _extract_source_view(
                    view,
                    discovery_score=scores_u.get(vname),
                    discovery_evidence=ev_u.get(vname),
                )
            )

        if not sources:
            warnings.append("No discovered CDSViewMetadata objects were supplied to MultiCDSAdapter.")

        # Priority: explicit score descending, then caller order
        if scores_u:
            ordered = sorted(
                enumerate(sources),
                key=lambda item: (-(item[1].discovery_score if item[1].discovery_score is not None else -1.0), item[0]),
            )
            priority = {src.view_name: rank for rank, (_, src) in enumerate(ordered)}
        else:
            priority = {src.view_name: idx for idx, src in enumerate(sources)}

        # Gather requirement IDs for traceability across both required_fields and analytical requirements
        req_ids: List[str] = []
        def _record_req_ids(single: Optional[str], multi: Optional[List[str]]) -> None:
            for rid in list(multi or []) + ([single] if single else []):
                clean_id = str(rid or "").strip()
                if clean_id and clean_id not in req_ids:
                    req_ids.append(clean_id)

        for rf in requirement_result.required_fields or []:
            _record_req_ids(rf.source_requirement_id, getattr(rf, "source_requirement_ids", None))

        # Preserve analytical requirements separately from physical CDS field mappings
        ar_items: List[AdaptedAnalyticalRequirement] = []
        ar_index: Dict[str, int] = {}

        def _upsert_adapted_ar(raw_entry: Dict[str, Any]) -> None:
            name_val = str(raw_entry.get("name") or "").strip()
            if not name_val:
                return
            key = _norm(name_val)
            entry_ids: List[str] = []
            for rid in list(raw_entry.get("source_requirement_ids") or []) + (
                [raw_entry.get("source_requirement_id")] if raw_entry.get("source_requirement_id") else []
            ):
                clean_id = str(rid or "").strip()
                if clean_id and clean_id not in entry_ids:
                    entry_ids.append(clean_id)
            _record_req_ids(None, entry_ids)

            doms = list(dict.fromkeys([
                str(d) for d in (raw_entry.get("domains") or ([raw_entry.get("domain")] if raw_entry.get("domain") else []))
                if d
            ]))
            raw_verif = raw_entry.get("verification_status")
            verif_status = (
                raw_verif
                if isinstance(raw_verif, MetadataVerificationStatus)
                else MetadataVerificationStatus.REQUIRES_VALIDATION
            )
            req_type = str(raw_entry.get("requirement_type") or raw_entry.get("classification") or "Analytical Requirement")
            note = str(
                raw_entry.get("validation_note")
                or f"Analytical intent ({req_type}) preserved for planning/validation; not auto-converted to a physical CDS field."
            )

            if key in ar_index:
                cur = ar_items[ar_index[key]]
                merged_ids = list(dict.fromkeys(cur.source_requirement_ids + entry_ids))
                cur.source_requirement_ids = merged_ids
                cur.source_requirement_id = merged_ids[0] if merged_ids else cur.source_requirement_id
                cur.domains = list(dict.fromkeys(cur.domains + doms))
                if not cur.domain and cur.domains:
                    cur.domain = cur.domains[0]
                if raw_entry.get("aging_intervals"):
                    cur.aging_intervals = list(dict.fromkeys(cur.aging_intervals + list(raw_entry["aging_intervals"])))
                if raw_entry.get("related_kpis"):
                    cur.related_kpis = list(dict.fromkeys(cur.related_kpis + list(raw_entry["related_kpis"])))
                if raw_entry.get("related_dimensions"):
                    cur.related_dimensions = list(dict.fromkeys(cur.related_dimensions + list(raw_entry["related_dimensions"])))
                for attr in ("original_text", "kpi_conditions", "ranking_details", "drill_down_details", "comparison_details", "filter_details"):
                    if raw_entry.get(attr) and not getattr(cur, attr):
                        setattr(cur, attr, raw_entry[attr])
                return

            ar_index[key] = len(ar_items)
            ar_items.append(
                AdaptedAnalyticalRequirement(
                    name=name_val,
                    original_text=str(raw_entry.get("original_text") or raw_entry.get("concept") or raw_entry.get("evidence") or name_val),
                    requirement_type=req_type,
                    classification=str(raw_entry.get("classification") or req_type),
                    source_requirement_id=entry_ids[0] if entry_ids else None,
                    source_requirement_ids=entry_ids,
                    domain=doms[0] if doms else None,
                    domains=doms,
                    kpi_conditions=str(raw_entry.get("kpi_conditions") or ""),
                    related_kpis=list(raw_entry.get("related_kpis") or []),
                    related_dimensions=list(raw_entry.get("related_dimensions") or []),
                    ranking_details=raw_entry.get("ranking_details"),
                    drill_down_details=raw_entry.get("drill_down_details"),
                    comparison_details=raw_entry.get("comparison_details"),
                    filter_details=raw_entry.get("filter_details"),
                    aging_intervals=list(raw_entry.get("aging_intervals") or []),
                    suggested_sap_table=raw_entry.get("suggested_sap_table") or raw_entry.get("sap_table") or None,
                    suggested_sap_field=raw_entry.get("suggested_sap_field") or raw_entry.get("sap_field") or None,
                    verification_status=verif_status,
                    status="REQUIRES_VALIDATION",
                    resolution_note=note,
                )
            )

        # 1) semantic_validation.analytical_requirements
        for ar in getattr(requirement_result.semantic_validation, "analytical_requirements", None) or []:
            if isinstance(ar, dict):
                _upsert_adapted_ar(ar)
        # 2) semantic_blueprint filters, ranking_requirements, drill_down_requirements
        bp = requirement_result.semantic_blueprint
        for bp_list in (
            getattr(bp, "filters", None) or [],
            getattr(bp, "ranking_requirements", None) or [],
            getattr(bp, "drill_down_requirements", None) or [],
        ):
            for cand in bp_list:
                c_meta = dict(getattr(cand, "metadata", None) or {})
                _upsert_adapted_ar({
                    "name": cand.name,
                    "original_text": c_meta.get("original_text") or cand.concept or cand.evidence or cand.name,
                    "requirement_type": c_meta.get("requirement_type") or cand.classification or "Analytical Requirement",
                    "classification": cand.classification or "Analytical Requirement",
                    "source_requirement_id": cand.source_requirement_id,
                    "source_requirement_ids": list(getattr(cand, "source_requirement_ids", None) or []),
                    "domain": c_meta.get("domain"),
                    "domains": list(c_meta.get("domains") or []),
                    "kpi_conditions": c_meta.get("kpi_conditions") or "",
                    "related_kpis": list(c_meta.get("related_kpis") or []),
                    "related_dimensions": list(c_meta.get("related_dimensions") or []),
                    "ranking_details": c_meta.get("ranking_details"),
                    "drill_down_details": c_meta.get("drill_down_details"),
                    "comparison_details": c_meta.get("comparison_details"),
                    "filter_details": c_meta.get("filter_details"),
                    "aging_intervals": list(c_meta.get("aging_intervals") or []),
                    "suggested_sap_table": cand.suggested_sap_table,
                    "suggested_sap_field": cand.suggested_sap_field,
                    "validation_note": cand.validation_note,
                    "verification_status": cand.verification_status,
                })
        # 3) Per-requirement analytical_requirement_details
        for rr in requirement_result.requirement_results or []:
            if isinstance(rr, dict):
                for ar in rr.get("analytical_requirement_details") or []:
                    if isinstance(ar, dict):
                        _upsert_adapted_ar(ar)

        # Map each RequiredFieldPayload against supplied discovered views
        mappings: List[AdaptedFieldMapping] = []
        unresolved: List[AdaptedFieldMapping] = []
        for rf in requirement_result.required_fields or []:
            # Calculated/KPI items with formula definitions are retained in calculated_candidates if no direct field matches
            mapping = _match_field_in_sources(rf, sources, priority)
            if mapping.match_type == FieldMatchType.UNRESOLVED:
                if mapping.field_type in ("CALCULATED", "DERIVED") and (
                    rf.underlying_concepts or rf.calculation_approach
                ):
                    mapping.reason = (
                        f"Calculated/derived field '{rf.name}' has no direct physical column; "
                        "validate via formula & input measure mappings."
                    )
                unresolved.append(mapping)
            mappings.append(mapping)

        # Build concise business objective without duplicating full requirement payloads
        objective_parts = [
            f"{requirement_result.domain} analytical model" if requirement_result.domain else "Analytical CDS model"
        ]
        if requirement_result.entities:
            objective_parts.append(f"covering {', '.join(requirement_result.entities[:5])}")
        business_objective = " ".join(objective_parts)

        effective_release = str(sap_release or requirement_result.s4hana_release or "2023").strip()

        return AdaptedMultiCDSBundle(
            domain=requirement_result.domain or (requirement_result.domains[0] if requirement_result.domains else ""),
            business_objective=business_objective,
            sap_release=effective_release,
            source_views=sources,
            field_mappings=mappings,
            unresolved_fields=unresolved,
            calculated_candidates=list(requirement_result.semantic_blueprint.calculated_measures or []),
            analytical_requirements=ar_items,
            source_requirement_ids=req_ids,
            warnings=warnings,
        )
