"""Analytical grain inference, fan-out detection, and UNION suitability validator.

Enforces conservative metadata-based safety rules:
1. Never assumes a join is 1:1 without full target primary-key evidence.
2. Never joins two fact sources merely because they share a document number.
3. Evaluates UNION ALL suitability when multiple transactional sources have differing grains
   — never auto-proposes UNION if schemas or business semantics are incompatible.
4. Clearly separates metadata-based evidence from live SAP data-level uniqueness profiling.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set

from pydantic import BaseModel, Field

from src.services.analytical_cds_generation.adapters.multi_cds_adapter import AdaptedSourceView
from src.services.analytical_cds_generation.planning.relationship_discovery import (
    DiscoveredRelationship,
    RelationshipType,
)


class GrainValidationReport(BaseModel):
    """Detailed grain, fan-out, and integration-strategy assessment."""

    proposed_grain: str = ""
    integration_strategy: str = "SINGLE_SOURCE"  # SINGLE_SOURCE | JOIN_STAR | UNION_CANDIDATE | REQUIRES_VALIDATION
    grain_evidence: List[str] = Field(default_factory=list)
    cardinality_confidence: str = "UNKNOWN"  # METADATA_EXACT | METADATA_PARTIAL | UNKNOWN
    data_uniqueness_verified: bool = False  # Always False offline; no live SAP profiling in Slice 3B
    fanout_risks: List[Dict[str, Any]] = Field(default_factory=list)
    union_assessment: Optional[Dict[str, Any]] = None
    warnings: List[str] = Field(default_factory=list)
    blocking_errors: List[str] = Field(default_factory=list)
    requires_validation: bool = False


def _non_lang_keys(view: AdaptedSourceView) -> List[str]:
    lang_u = (view.language_field or "").upper()
    return [
        k for k in view.key_fields
        if k.upper() not in ("MANDT", "CLIENT") and (not lang_u or k.upper() != lang_u)
    ]


def _shared_non_measure_dims(views: List[AdaptedSourceView]) -> List[str]:
    if not views:
        return []
    dim_sets: List[Set[str]] = []
    for v in views:
        dims = {
            (f.alias or f.name).upper()
            for f in v.fields
            if (f.abap_type or "").upper() not in ("CURR", "QUAN", "CUKY", "UNIT", "CLNT", "LANG")
        }
        dim_sets.append(dims)
    return sorted(set.intersection(*dim_sets)) if dim_sets else []


class GrainValidator:
    """Infers analytical Cube grain and flags fan-out or incompatible multi-fact integrations."""

    @classmethod
    def validate(
        cls,
        sources: List[AdaptedSourceView],
        primary_view: Optional[AdaptedSourceView],
        relationships: List[DiscoveredRelationship],
        *,
        selected_dimension_fields: Optional[List[str]] = None,
    ) -> GrainValidationReport:
        grain_evidence: List[str] = []
        fanout_risks: List[Dict[str, Any]] = []
        warnings: List[str] = []
        blocking_errors: List[str] = []
        union_assessment: Optional[Dict[str, Any]] = None

        if not sources or primary_view is None:
            return GrainValidationReport(
                proposed_grain="",
                integration_strategy="REQUIRES_VALIDATION",
                cardinality_confidence="UNKNOWN",
                blocking_errors=["No primary CDS source view available to determine analytical grain."],
                requires_validation=True,
            )

        primary_keys = _non_lang_keys(primary_view)
        if primary_keys:
            proposed_grain = f"{primary_view.view_name} key grain ({', '.join(primary_keys)})"
            grain_evidence.append(
                f"Primary source '{primary_view.view_name}' declares key field(s): {', '.join(primary_keys)}."
            )
            confidence = "METADATA_EXACT"
        else:
            proposed_grain = f"{primary_view.view_name} unkeyed grain (requires verification)"
            warnings.append(
                f"Primary source '{primary_view.view_name}' declares no key fields; uniqueness cannot be verified from metadata."
            )
            confidence = "UNKNOWN"

        warnings.append(
            "Data-level uniqueness profiling against live SAP was NOT executed (metadata-based assessment only)."
        )

        # Inspect multiple transactional (fact) sources
        fact_sources = [s for s in sources if s.has_measures]
        if len(fact_sources) > 1:
            key_sets = {s.view_name: {k.upper() for k in _non_lang_keys(s)} for s in fact_sources}
            distinct_grains = len({frozenset(ks) for ks in key_sets.values()}) > 1
            if distinct_grains:
                # Assess whether UNION ALL is structurally plausible
                shared_dims = _shared_non_measure_dims(fact_sources)
                curr_types = {
                    (f.abap_type or "").upper()
                    for s in fact_sources
                    for f in s.fields
                    if (f.abap_type or "").upper() in ("CURR", "QUAN")
                }
                union_viable = len(shared_dims) >= 1 and bool(curr_types)
                union_assessment = {
                    "eligible": union_viable,
                    "fact_sources": [s.view_name for s in fact_sources],
                    "fact_grains": {k: sorted(v) for k, v in key_sets.items()},
                    "shared_dimensions": shared_dims,
                    "reason": (
                        f"Different fact grains detected; UNION ALL is structurally plausible over shared "
                        f"dimension(s) {shared_dims} with aligned measure streams."
                        if union_viable
                        else "Different fact grains detected, and sources lack sufficient shared dimensions/compatible "
                             "measure semantics for automatic UNION ALL."
                    ),
                }
                fanout_risks.append({
                    "risk_type": "MULTI_FACT_DIFFERENT_GRAINS",
                    "severity": "ERROR" if not union_viable else "WARNING",
                    "affected_views": [s.view_name for s in fact_sources],
                    "description": (
                        f"Multiple transactional views ({', '.join(s.view_name for s in fact_sources)}) "
                        "have incompatible key grains; joining them directly risks measure multiplication."
                    ),
                    "recommendation": (
                        "Model as separate-fact UNION ALL Composite or pre-aggregate before joining."
                        if union_viable
                        else "Separate into distinct analytical Cubes or obtain human-approved grain alignment."
                    ),
                })
                if not union_viable:
                    blocking_errors.append(
                        "Multiple transactional sources have incompatible grains and cannot be safely joined or unioned."
                    )
                else:
                    warnings.append(
                        "Multiple transactional sources have differing grains; UNION ALL recommended (requires human approval)."
                    )
                confidence = "METADATA_PARTIAL"
                return GrainValidationReport(
                    proposed_grain=(
                        f"UNION grain across {', '.join(s.view_name for s in fact_sources)} "
                        f"(shared dims: {', '.join(shared_dims) if shared_dims else 'none'})"
                    ),
                    integration_strategy="UNION_CANDIDATE" if union_viable else "REQUIRES_VALIDATION",
                    grain_evidence=grain_evidence + [
                        f"Fact grain mismatch: { {k: sorted(v) for k, v in key_sets.items()} }"
                    ],
                    cardinality_confidence=confidence,
                    data_uniqueness_verified=False,
                    fanout_risks=fanout_risks,
                    union_assessment=union_assessment,
                    warnings=warnings,
                    blocking_errors=blocking_errors,
                    requires_validation=True,
                )

        # Inspect individual join/association fan-out risks
        by_name = {s.view_name: s for s in sources}
        for rel in relationships:
            if rel.is_to_many:
                fanout_risks.append({
                    "risk_type": "TO_MANY_RELATIONSHIP",
                    "severity": "WARNING",
                    "affected_views": [rel.source_view, rel.target_view],
                    "description": f"Relationship {rel.source_view} -> {rel.target_view} has to-many cardinality [{rel.cardinality}].",
                    "recommendation": "Keep as unjoined association or pre-aggregate before joining.",
                })
                if rel.relationship_type == RelationshipType.JOIN:
                    blocking_errors.append(
                        f"Unsafe to-many JOIN proposed between {rel.source_view} and {rel.target_view} [{rel.cardinality}]."
                    )
            elif rel.relationship_type == RelationshipType.JOIN and rel.cardinality_confidence != "METADATA_EXACT":
                fanout_risks.append({
                    "risk_type": "UNVERIFIED_JOIN_CARDINALITY",
                    "severity": "WARNING",
                    "affected_views": [rel.source_view, rel.target_view],
                    "description": (
                        f"Join {rel.source_view} -> {rel.target_view} does not prove 1:1/N:1 uniqueness from full composite PK."
                    ),
                    "recommendation": "Verify target uniqueness before treating additive #SUM measures as fan-out safe.",
                })
                confidence = "METADATA_PARTIAL"
            elif rel.relationship_type == RelationshipType.UNRESOLVED:
                fanout_risks.append({
                    "risk_type": "UNRESOLVED_RELATIONSHIP",
                    "severity": "WARNING",
                    "affected_views": [rel.source_view, rel.target_view],
                    "description": f"Insufficient relationship evidence between {rel.source_view} and {rel.target_view}.",
                    "recommendation": "Provide verified association or composite FK join condition.",
                })
                confidence = "METADATA_PARTIAL"

            tgt = by_name.get(rel.target_view)
            if tgt and tgt.is_text_view and tgt.has_language_key and not rel.language_filter:
                fanout_risks.append({
                    "risk_type": "LANGUAGE_FANOUT_RISK",
                    "severity": "WARNING",
                    "affected_views": [rel.source_view, rel.target_view],
                    "description": f"Text view '{tgt.view_name}' has language key '{tgt.language_field}' without active language filter.",
                    "recommendation": f"Add filter {tgt.language_field} = $session.system_language.",
                })

        # Determine overall integration strategy
        if len(sources) == 1:
            strategy = "SINGLE_SOURCE"
        elif blocking_errors:
            strategy = "REQUIRES_VALIDATION"
        else:
            strategy = "JOIN_STAR"

        requires_val = bool(
            blocking_errors
            or any(f["severity"] in ("ERROR", "WARNING") for f in fanout_risks)
            or confidence != "METADATA_EXACT"
        )
        return GrainValidationReport(
            proposed_grain=proposed_grain,
            integration_strategy=strategy,
            grain_evidence=grain_evidence,
            cardinality_confidence=confidence,
            data_uniqueness_verified=False,
            fanout_risks=fanout_risks,
            union_assessment=union_assessment,
            warnings=warnings,
            blocking_errors=blocking_errors,
            requires_validation=requires_val,
        )
