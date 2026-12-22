"""Evidence-grounded relationship discovery across multiple existing CDS views.

Selectively adapted from ``cds-code-agent/backend/app/planning/relationship_discovery.py``.
Uses ONLY verifiable CDS metadata (existing CDS associations, composite key alignment,
language-dependent text keys, and explicit DDIC foreign-key hints if supplied).

Guarantees:
- Never fabricates relationships from similarly named non-key fields alone.
- Never invents cardinality (uses ``UNKNOWN`` when metadata cannot prove it).
- Records explicit evidence and flags incomplete relationships as ``REQUIRES_VALIDATION``.
"""

from __future__ import annotations

import re
from enum import Enum
from typing import Any, Dict, List, Optional, Set, Tuple

from pydantic import BaseModel, Field

from src.services.analytical_cds_generation.adapters.multi_cds_adapter import AdaptedSourceView


class RelationshipType(str, Enum):
    """Proposed integration strategy between two CDS views."""

    JOIN = "JOIN"
    ASSOCIATION = "ASSOCIATION"
    UNION = "UNION"
    UNRESOLVED = "UNRESOLVED"


class DiscoveredRelationship(BaseModel):
    """Structured relationship edge with evidence, cardinality confidence, and fan-out hints."""

    source_view: str
    target_view: str
    relationship_type: RelationshipType = RelationshipType.UNRESOLVED
    join_type: Optional[str] = None
    association_name: Optional[str] = None
    source_fields: List[str] = Field(default_factory=list)
    target_fields: List[str] = Field(default_factory=list)
    on_condition: str = ""
    cardinality: str = "UNKNOWN"
    cardinality_confidence: str = "UNKNOWN"  # METADATA_EXACT | METADATA_PARTIAL | UNKNOWN
    language_filter: Optional[str] = None
    evidence: List[str] = Field(default_factory=list)
    status: str = "REQUIRES_VALIDATION"  # VERIFIED_METADATA | REQUIRES_VALIDATION | UNRESOLVED
    is_fact_to_fact: bool = False
    is_to_many: bool = False
    fanout_risk: str = "UNKNOWN"  # NONE | LOW | MEDIUM | HIGH | UNKNOWN
    notes: List[str] = Field(default_factory=list)


class RelationshipDiscoveryReport(BaseModel):
    """Complete relationship discovery outcome across a set of source CDS views."""

    nodes: List[str] = Field(default_factory=list)
    relationships: List[DiscoveredRelationship] = Field(default_factory=list)
    disconnected_views: List[str] = Field(default_factory=list)
    ambiguous_paths: List[Dict[str, Any]] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    requires_validation: bool = False


_ON_EQ_RE = re.compile(
    r"(?:[A-Za-z0-9_$]+\.)?([A-Za-z0-9_]+)\s*=\s*(?:[A-Za-z0-9_$]+\.)?([A-Za-z0-9_]+)"
)


def _strip_brackets(cardinality: str) -> str:
    clean = (cardinality or "").strip().strip("[]").strip()
    return clean if clean else "UNKNOWN"


def _is_to_many_card(cardinality: str) -> bool:
    card = _strip_brackets(cardinality)
    if "*" in card:
        return True
    if ".." in card:
        hi = card.split("..", 1)[1].strip()
        return hi.isdigit() and int(hi) > 1
    return False


def _is_valid_card(cardinality: str) -> bool:
    card = _strip_brackets(cardinality)
    return bool(re.fullmatch(r"(\*|\d+)(?:\.\.(\*|\d+))?", card))


def _non_lang_keys(view: AdaptedSourceView) -> List[str]:
    lang_u = (view.language_field or "").upper()
    return [
        k for k in view.key_fields
        if k.upper() not in ("MANDT", "CLIENT") and (not lang_u or k.upper() != lang_u)
    ]


class RelationshipDiscoveryService:
    """Discovers evidence-grounded relationships among discovered CDS views."""

    @classmethod
    def discover(
        cls,
        sources: List[AdaptedSourceView],
        *,
        ddic_foreign_keys: Optional[List[Dict[str, Any]]] = None,
    ) -> RelationshipDiscoveryReport:
        by_name: Dict[str, AdaptedSourceView] = {s.view_name: s for s in sources}
        nodes = [s.view_name for s in sources]
        rels: List[DiscoveredRelationship] = []
        warnings: List[str] = []
        seen_pairs: Set[Tuple[str, str, str]] = set()

        # 1. Existing CDS Associations defined in source DDL metadata
        for src in sources:
            for assoc in src.associations:
                tgt_name = str(assoc.get("target_entity") or "").strip().upper()
                if tgt_name not in by_name or tgt_name == src.view_name:
                    continue
                tgt = by_name[tgt_name]
                on_cond = str(assoc.get("on_condition") or "").strip()
                assoc_name = str(assoc.get("name") or "").strip()
                raw_card = _strip_brackets(str(assoc.get("cardinality") or ""))
                has_valid_card = _is_valid_card(raw_card)
                card = raw_card if has_valid_card else "UNKNOWN"
                to_many = _is_to_many_card(card) if has_valid_card else False

                src_flds: List[str] = []
                tgt_flds: List[str] = []
                for lf, rf in _ON_EQ_RE.findall(on_cond):
                    if lf.upper() not in ("SYSTEM_LANGUAGE", "SYSTEM_DATE", "CLIENT"):
                        src_flds.append(lf)
                    if rf.upper() not in ("SYSTEM_LANGUAGE", "SYSTEM_DATE", "CLIENT"):
                        tgt_flds.append(rf)

                sig = (src.view_name, tgt_name, assoc_name.upper())
                if sig in seen_pairs:
                    continue
                seen_pairs.add(sig)

                is_fact_pair = src.has_measures and tgt.has_measures
                lang_filter = None
                if tgt.is_text_view and tgt.has_language_key and tgt.language_field:
                    if tgt.language_field.lower() not in on_cond.lower():
                        lang_filter = f"{assoc_name or tgt_name}.{tgt.language_field} = $session.system_language"

                evidence = [
                    f"Existing CDS association {src.view_name}.{assoc_name} -> {tgt_name} "
                    f"(source: {assoc.get('evidence_source', 'SAP_ADT_DDL_SOURCE')})."
                ]
                notes: List[str] = []
                if on_cond:
                    evidence.append(f"ON condition from CDS DDL: {on_cond}")
                if lang_filter:
                    notes.append(f"Language-dependent text target requires filter: {lang_filter}")

                # Decide safe relationship type
                if is_fact_pair:
                    rel_type = RelationshipType.ASSOCIATION
                    fanout = "HIGH" if to_many or not has_valid_card else "MEDIUM"
                    status = "REQUIRES_VALIDATION"
                    notes.append(
                        "Both source and target contain measures (fact-to-fact); keep as association "
                        "or evaluate UNION / pre-aggregation rather than direct join."
                    )
                elif to_many:
                    rel_type = RelationshipType.ASSOCIATION
                    fanout = "HIGH"
                    status = "REQUIRES_VALIDATION"
                    notes.append(f"To-many cardinality [{card}] is unsafe for direct flat join with additive measures.")
                elif tgt.is_text_view and tgt.has_language_key and lang_filter:
                    rel_type = RelationshipType.ASSOCIATION
                    fanout = "MEDIUM"
                    status = "REQUIRES_VALIDATION"
                    notes.append("Language filter must be applied to prevent duplicate rows across languages.")
                elif has_valid_card and on_cond:
                    rel_type = RelationshipType.ASSOCIATION
                    fanout = "NONE" if card in ("1", "0..1", "1..1") else "MEDIUM"
                    status = "VERIFIED_METADATA" if fanout == "NONE" else "REQUIRES_VALIDATION"
                else:
                    rel_type = RelationshipType.ASSOCIATION
                    fanout = "UNKNOWN"
                    status = "REQUIRES_VALIDATION"
                    notes.append("Incomplete cardinality or ON condition evidence; human verification required.")

                rels.append(
                    DiscoveredRelationship(
                        source_view=src.view_name,
                        target_view=tgt_name,
                        relationship_type=rel_type,
                        association_name=assoc_name,
                        source_fields=src_flds,
                        target_fields=tgt_flds,
                        on_condition=on_cond,
                        cardinality=card,
                        cardinality_confidence="METADATA_EXACT" if (has_valid_card and on_cond) else "UNKNOWN",
                        language_filter=lang_filter,
                        evidence=evidence,
                        status=status,
                        is_fact_to_fact=is_fact_pair,
                        is_to_many=to_many,
                        fanout_risk=fanout,
                        notes=notes,
                    )
                )

        # 2. Optional explicit DDIC foreign-key metadata (when supplied by caller)
        for fk in ddic_foreign_keys or []:
            src_name = str(fk.get("source_view") or fk.get("source_table") or "").strip().upper()
            tgt_name = str(fk.get("target_view") or fk.get("target_table") or "").strip().upper()
            if src_name not in by_name or tgt_name not in by_name or src_name == tgt_name:
                continue
            src_flds = list(fk.get("source_fields") or ([fk["source_field"]] if fk.get("source_field") else []))
            tgt_flds = list(fk.get("target_fields") or ([fk["target_field"]] if fk.get("target_field") else src_flds))
            if not src_flds or not tgt_flds:
                continue
            sig = (src_name, tgt_name, f"FK:{','.join(sorted(f.upper() for f in src_flds))}")
            if sig in seen_pairs:
                continue
            seen_pairs.add(sig)
            src_v, tgt_v = by_name[src_name], by_name[tgt_name]
            tgt_pks = _non_lang_keys(tgt_v)
            tgt_fld_set = {f.upper() for f in tgt_flds}
            covers_full_pk = bool(tgt_pks) and all(pk.upper() in tgt_fld_set for pk in tgt_pks)
            is_fact_pair = src_v.has_measures and tgt_v.has_measures
            on_cond = " and ".join(f"{src_name}.{sf} = {tgt_name}.{tf}" for sf, tf in zip(src_flds, tgt_flds))
            lang_filter = None
            if tgt_v.has_language_key and tgt_v.language_field:
                lang_filter = f"{tgt_name}.{tgt_v.language_field} = $session.system_language"
                on_cond = f"{on_cond} and {lang_filter}" if on_cond else lang_filter

            card = "0..1" if covers_full_pk else "UNKNOWN"
            rel_type = RelationshipType.UNRESOLVED if is_fact_pair else RelationshipType.JOIN
            fanout = "HIGH" if is_fact_pair else ("NONE" if covers_full_pk else "MEDIUM")
            status = "REQUIRES_VALIDATION" if (is_fact_pair or not covers_full_pk) else "VERIFIED_METADATA"
            rels.append(
                DiscoveredRelationship(
                    source_view=src_name,
                    target_view=tgt_name,
                    relationship_type=rel_type,
                    join_type="LEFT OUTER TO ONE" if (rel_type == RelationshipType.JOIN and covers_full_pk) else "LEFT OUTER",
                    source_fields=src_flds,
                    target_fields=tgt_flds,
                    on_condition=on_cond,
                    cardinality=card,
                    cardinality_confidence="METADATA_EXACT" if covers_full_pk else "METADATA_PARTIAL",
                    language_filter=lang_filter,
                    evidence=[f"DDIC foreign-key metadata {src_name}({src_flds}) -> {tgt_name}({tgt_flds})."],
                    status=status,
                    is_fact_to_fact=is_fact_pair,
                    is_to_many=False,
                    fanout_risk=fanout,
                    notes=(
                        ["Fact-to-fact relationship requires grain/UNION check."]
                        if is_fact_pair
                        else (["Partial target primary key match; uniqueness not proven."] if not covers_full_pk else [])
                    ),
                )
            )

        # 3. Composite primary-key alignment across views NOT already linked (never matches non-key field names!)
        linked_unordered: Set[Tuple[str, str]] = {
            tuple(sorted((r.source_view, r.target_view))) for r in rels  # type: ignore[misc]
        }
        # Track views already targeted by a to-many or language-dependent text association so we never
        # bypass that association with a competing direct composite-PK JOIN (fan-out prevention).
        unsafe_text_assoc_targets: Set[str] = {
            r.target_view
            for r in rels
            if (r.is_to_many or r.language_filter)
            and r.target_view in by_name
            and (by_name[r.target_view].is_text_view or by_name[r.target_view].has_language_key)
        }

        def _append_composite_pk_non_fact_rel(
            src_view: AdaptedSourceView,
            tgt_view: AdaptedSourceView,
            src_fields_map: Dict[str, str],
            tgt_fields_map: Dict[str, str],
            shared_pks: List[str],
        ) -> None:
            lang_filter = (
                f"{tgt_view.view_name}.{tgt_view.language_field} = $session.system_language"
                if (tgt_view.has_language_key and tgt_view.language_field)
                else None
            )
            conds = [
                f"{src_view.view_name}.{src_fields_map[k.upper()]} = {tgt_view.view_name}.{tgt_fields_map[k.upper()]}"
                for k in shared_pks
            ]
            if lang_filter:
                conds.append(lang_filter)

            if tgt_view.is_text_view and tgt_view.has_language_key:
                # Never flatten a language-dependent text target into a normal analytical JOIN.
                # Without a verified unique language filter, cardinality is multi-row (UNKNOWN).
                rels.append(
                    DiscoveredRelationship(
                        source_view=src_view.view_name,
                        target_view=tgt_view.view_name,
                        relationship_type=RelationshipType.ASSOCIATION,
                        source_fields=[src_fields_map[k.upper()] for k in shared_pks],
                        target_fields=[tgt_fields_map[k.upper()] for k in shared_pks],
                        on_condition=" and ".join(conds),
                        cardinality="UNKNOWN",
                        cardinality_confidence="UNKNOWN",
                        language_filter=lang_filter,
                        evidence=[
                            f"Language-dependent text target {tgt_view.view_name} matches key(s) {shared_pks} "
                            f"in {src_view.view_name}."
                        ],
                        status="REQUIRES_VALIDATION",
                        is_fact_to_fact=False,
                        is_to_many=True,
                        fanout_risk="HIGH",
                        notes=[
                            "Language-dependent text view is not flattened into an analytical JOIN to prevent "
                            "transactional measure duplication.",
                            f"Apply language filter '{lang_filter}' and verify cardinality before consumption.",
                        ],
                    )
                )
                return

            rels.append(
                DiscoveredRelationship(
                    source_view=src_view.view_name,
                    target_view=tgt_view.view_name,
                    relationship_type=RelationshipType.JOIN,
                    join_type="LEFT OUTER TO ONE",
                    source_fields=[src_fields_map[k.upper()] for k in shared_pks],
                    target_fields=[tgt_fields_map[k.upper()] for k in shared_pks],
                    on_condition=" and ".join(conds),
                    cardinality="0..1",
                    cardinality_confidence="METADATA_EXACT",
                    language_filter=lang_filter,
                    evidence=[f"Full composite target primary key {shared_pks} matched in {src_view.view_name}."],
                    status="VERIFIED_METADATA" if not lang_filter else "REQUIRES_VALIDATION",
                    is_fact_to_fact=False,
                    is_to_many=False,
                    fanout_risk="NONE" if not lang_filter else "LOW",
                    notes=(
                        [f"Apply language filter '{lang_filter}' to prevent duplicate rows."]
                        if lang_filter
                        else []
                    ),
                )
            )

        for i, view_a in enumerate(sources):
            for view_b in sources[i + 1 :]:
                pair_key = tuple(sorted((view_a.view_name, view_b.view_name)))
                if pair_key in linked_unordered:
                    continue
                a_pks = _non_lang_keys(view_a)
                b_pks = _non_lang_keys(view_b)
                if not a_pks or not b_pks:
                    continue

                a_fields_u = {(f.alias or f.name).upper(): (f.alias or f.name) for f in view_a.fields}
                b_fields_u = {(f.alias or f.name).upper(): (f.alias or f.name) for f in view_b.fields}
                a_key_u = {k.upper() for k in a_pks}
                b_key_u = {k.upper() for k in b_pks}

                b_pk_in_a = [pk for pk in b_pks if pk.upper() in a_fields_u]
                a_pk_in_b = [pk for pk in a_pks if pk.upper() in b_fields_u]
                both_facts = view_a.has_measures and view_b.has_measures

                # Case 3a: Both are fact views sharing IDENTICAL full composite key set
                if both_facts and a_key_u == b_key_u:
                    shared = a_pks
                    on_cond = " and ".join(
                        f"{view_a.view_name}.{a_fields_u[k.upper()]} = {view_b.view_name}.{b_fields_u[k.upper()]}"
                        for k in shared
                    )
                    rels.append(
                        DiscoveredRelationship(
                            source_view=view_a.view_name,
                            target_view=view_b.view_name,
                            relationship_type=RelationshipType.JOIN,
                            join_type="LEFT OUTER TO ONE",
                            source_fields=[a_fields_u[k.upper()] for k in shared],
                            target_fields=[b_fields_u[k.upper()] for k in shared],
                            on_condition=on_cond,
                            cardinality="0..1",
                            cardinality_confidence="METADATA_PARTIAL",
                            evidence=[
                                f"Identical composite primary-key set {shared} across both fact views (requires live uniqueness check)."
                            ],
                            status="REQUIRES_VALIDATION",
                            is_fact_to_fact=True,
                            is_to_many=False,
                            fanout_risk="LOW",
                            notes=[
                                "Compatible key grain detected from metadata, but live SAP data uniqueness is NOT verified."
                            ],
                        )
                    )
                    linked_unordered.add(pair_key)  # type: ignore[arg-type]
                # Case 3b: Master-data / Dimension / Text target whose FULL non-language PK is embedded in source
                elif not both_facts and len(b_pk_in_a) == len(b_pks) and not view_b.has_measures:
                    if view_b.view_name in unsafe_text_assoc_targets:
                        continue
                    _append_composite_pk_non_fact_rel(view_a, view_b, a_fields_u, b_fields_u, b_pks)
                    linked_unordered.add(pair_key)  # type: ignore[arg-type]
                elif not both_facts and len(a_pk_in_b) == len(a_pks) and not view_a.has_measures:
                    if view_a.view_name in unsafe_text_assoc_targets:
                        continue
                    _append_composite_pk_non_fact_rel(view_b, view_a, b_fields_u, a_fields_u, a_pks)
                    linked_unordered.add(pair_key)  # type: ignore[arg-type]
                elif both_facts:
                    # Two fact views with DIFFERENT key grains — NEVER join merely because of shared field names
                    rels.append(
                        DiscoveredRelationship(
                            source_view=view_a.view_name,
                            target_view=view_b.view_name,
                            relationship_type=RelationshipType.UNRESOLVED,
                            cardinality="UNKNOWN",
                            cardinality_confidence="UNKNOWN",
                            evidence=[
                                f"Both {view_a.view_name} (PK={a_pks}) and {view_b.view_name} (PK={b_pks}) "
                                "contain measures at different key grains."
                            ],
                            status="REQUIRES_VALIDATION",
                            is_fact_to_fact=True,
                            is_to_many=False,
                            fanout_risk="HIGH",
                            notes=[
                                "Direct join refused to prevent measure multiplication; evaluate UNION ALL or pre-aggregation."
                            ],
                        )
                    )
                    linked_unordered.add(pair_key)  # type: ignore[arg-type]

        # 4. Graph diagnostics: disconnected views & ambiguous multiple paths
        connected: Set[str] = set()
        pair_counts: Dict[Tuple[str, str], int] = {}
        for rel in rels:
            if rel.relationship_type != RelationshipType.UNRESOLVED:
                connected.add(rel.source_view)
                connected.add(rel.target_view)
                pk = (rel.source_view, rel.target_view)
                pair_counts[pk] = pair_counts.get(pk, 0) + 1

        disconnected = [n for n in nodes if len(nodes) > 1 and n not in connected]
        for dn in disconnected:
            warnings.append(
                f"View '{dn}' has no verified association, foreign-key, or composite-key link to other selected views."
            )

        ambiguous = [
            {"source": s, "target": t, "path_count": cnt}
            for (s, t), cnt in pair_counts.items()
            if cnt > 1
        ]
        for amb in ambiguous:
            warnings.append(
                f"Multiple candidate relationship paths ({amb['path_count']}) between {amb['source']} and {amb['target']}."
            )

        req_val = bool(disconnected) or any(r.status != "VERIFIED_METADATA" for r in rels)
        return RelationshipDiscoveryReport(
            nodes=nodes,
            relationships=rels,
            disconnected_views=disconnected,
            ambiguous_paths=ambiguous,
            warnings=warnings,
            requires_validation=req_val,
        )
