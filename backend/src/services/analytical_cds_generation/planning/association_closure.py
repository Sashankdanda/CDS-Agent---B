"""Bounded association dependency analysis and closure for multiple CDS views.

Selectively adapted from ``cds-code-agent/backend/app/planning/association_closure.py``.
Resolves association targets against available discovered views, flags missing
targets, detects circular association graphs deterministically, and flags unsafe
to-many associations referenced as foreign-key or text targets.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Dict, List, Optional, Set

from pydantic import BaseModel, Field

from src.services.analytical_cds_generation.adapters.multi_cds_adapter import AdaptedSourceView


class ResolvedAssociation(BaseModel):
    """Association dependency with target resolution status and evidence."""

    name: str
    source_view: str
    target_view: str
    cardinality: str = "UNKNOWN"
    on_condition: str = ""
    target_resolved: bool = False
    is_to_many: bool = False
    is_self_association: bool = False
    used_as_fk_or_text: bool = False
    dependency_role: str = "OPTIONAL"  # REQUIRED_FK_OR_TEXT | REQUIRED_BY_REQUIREMENT | SELF_ASSOCIATION | OPTIONAL
    depth: int = 1
    evidence: str = ""


class AssociationClosureReport(BaseModel):
    """Structured result of bounded association closure analysis."""

    resolved_associations: List[ResolvedAssociation] = Field(default_factory=list)
    missing_targets: List[Dict[str, str]] = Field(default_factory=list)
    required_missing_targets: List[Dict[str, str]] = Field(default_factory=list)
    optional_missing_targets: List[Dict[str, str]] = Field(default_factory=list)
    self_associations: List[Dict[str, str]] = Field(default_factory=list)
    cycles: List[List[str]] = Field(default_factory=list)
    unsafe_to_many: List[Dict[str, str]] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    blocking_errors: List[str] = Field(default_factory=list)
    max_depth_applied: int = 3


def _norm_card(raw: str) -> str:
    clean = (raw or "").strip().strip("[]").strip()
    return clean if clean else "UNKNOWN"


def _is_to_many(card: str) -> bool:
    c = _norm_card(card)
    if "*" in c:
        return True
    if ".." in c:
        hi = c.split("..", 1)[1].strip()
        return hi.isdigit() and int(hi) > 1
    return False


class AssociationDependencyResolver:
    """Performs bounded, cycle-safe association dependency analysis."""

    @staticmethod
    def _detect_cycles(adj: Dict[str, List[str]]) -> List[List[str]]:
        cycles: List[List[str]] = []
        seen_sigs: Set[str] = set()
        visit_state: Dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
        stack: List[str] = []

        def dfs(node: str) -> None:
            visit_state[node] = 1
            stack.append(node)
            for nxt in adj.get(node, []):
                state = visit_state.get(nxt, 0)
                if state == 0:
                    dfs(nxt)
                elif state == 1:
                    idx = stack.index(nxt)
                    cyc = stack[idx:] + [nxt]
                    sig = "->".join(cyc)
                    if sig not in seen_sigs:
                        seen_sigs.add(sig)
                        cycles.append(cyc)
            stack.pop()
            visit_state[node] = 2

        for node in sorted(adj.keys()):
            if visit_state.get(node, 0) == 0:
                dfs(node)
        return cycles

    @classmethod
    def analyze(
        cls,
        sources: List[AdaptedSourceView],
        *,
        referenced_fk_or_text_assocs: Optional[Set[str]] = None,
        required_target_hints: Optional[Set[str]] = None,
        max_depth: int = 3,
    ) -> AssociationClosureReport:
        """Analyze association dependencies across ``sources`` with bounded recursion."""
        by_name: Dict[str, AdaptedSourceView] = {s.view_name: s for s in sources}
        fk_refs_low = {a.strip().lower() for a in (referenced_fk_or_text_assocs or set()) if a and a.strip()}
        req_targets_u = {t.strip().upper() for t in (required_target_hints or set()) if t and t.strip()}

        resolved: List[ResolvedAssociation] = []
        missing_targets: List[Dict[str, str]] = []
        required_missing: List[Dict[str, str]] = []
        optional_missing: List[Dict[str, str]] = []
        self_associations: List[Dict[str, str]] = []
        unsafe_to_many: List[Dict[str, str]] = []
        warnings: List[str] = []
        blocking: List[str] = []
        adj: Dict[str, List[str]] = defaultdict(list)
        seen_edges: Set[tuple[str, str, str]] = set()

        # Bounded traversal starting from every supplied source view (depth 1..max_depth)
        frontier: List[tuple[str, int]] = [(s.view_name, 0) for s in sources]
        visited_depth: Dict[str, int] = {}

        while frontier:
            current_name, depth = frontier.pop(0)
            if depth >= max_depth:
                continue
            prev_d = visited_depth.get(current_name)
            if prev_d is not None and prev_d <= depth:
                continue
            visited_depth[current_name] = depth

            src = by_name.get(current_name)
            if not src:
                continue

            for assoc in src.associations:
                aname = str(assoc.get("name") or "").strip()
                tgt = str(assoc.get("target_entity") or "").strip().upper()
                card = _norm_card(str(assoc.get("cardinality") or ""))
                on_cond = str(assoc.get("on_condition") or "").strip()
                if not aname or not tgt:
                    continue
                edge_sig = (current_name, aname.upper(), tgt)
                if edge_sig in seen_edges:
                    continue
                seen_edges.add(edge_sig)

                is_self = tgt == current_name
                target_ok = tgt in by_name
                to_many = _is_to_many(card)
                used_fk = aname.lower() in fk_refs_low
                required_by_req = tgt in req_targets_u

                if is_self:
                    dep_role = "SELF_ASSOCIATION"
                elif used_fk:
                    dep_role = "REQUIRED_FK_OR_TEXT"
                elif required_by_req:
                    dep_role = "REQUIRED_BY_REQUIREMENT"
                else:
                    dep_role = "OPTIONAL"

                ev = f"{current_name}.{aname} -> {tgt} [{card}] ({assoc.get('evidence_source', 'CDS_DDL')})"
                resolved.append(
                    ResolvedAssociation(
                        name=aname,
                        source_view=current_name,
                        target_view=tgt,
                        cardinality=card,
                        on_condition=on_cond,
                        target_resolved=target_ok,
                        is_to_many=to_many,
                        is_self_association=is_self,
                        used_as_fk_or_text=used_fk,
                        dependency_role=dep_role,
                        depth=depth + 1,
                        evidence=ev,
                    )
                )

                if is_self:
                    self_associations.append({
                        "source_view": current_name,
                        "association": aname,
                        "target_view": tgt,
                        "cardinality": card,
                        "on_condition": on_cond,
                        "used_as_fk_or_text": "true" if used_fk else "false",
                    })
                    warnings.append(
                        f"Self-association '{aname}' on '{current_name}' targets '{tgt}' [{card}]. "
                        "Retained for traceability and not treated as a multi-view circular dependency; "
                        "do not flatten into a self-join without explicit hierarchy/reference logic."
                    )
                    # Do NOT push self-edges into multi-view cycle adjacency or frontier.
                    # Multi-view cycles (e.g. A -> B -> A) remain fully detectable and blocking.
                    if to_many and used_fk:
                        unsafe_to_many.append({
                            "source_view": current_name,
                            "association": aname,
                            "target_view": tgt,
                            "cardinality": card,
                        })
                        blocking.append(
                            f"Association '{aname}' on '{current_name}' has to-many cardinality [{card}] "
                            "and cannot safely serve as a foreign-key/text target or flat join."
                        )
                    elif to_many:
                        warnings.append(
                            f"Association '{aname}' on '{current_name}' has to-many cardinality [{card}]; "
                            "do not flatten into a direct join with additive measures."
                        )
                    if not on_cond:
                        warnings.append(
                            f"Association '{aname}' on '{current_name}' is missing an ON condition in supplied metadata."
                        )
                    continue

                adj[current_name].append(tgt)
                if target_ok:
                    frontier.append((tgt, depth + 1))
                else:
                    entry = {
                        "source_view": current_name,
                        "association": aname,
                        "target_view": tgt,
                        "dependency_role": dep_role,
                        "cardinality": card,
                    }
                    missing_targets.append({
                        "source_view": current_name,
                        "association": aname,
                        "target_view": tgt,
                    })
                    if used_fk:
                        optional_missing.append(entry)
                        warnings.append(
                            f"[OPTIONAL] Association '{aname}' on '{current_name}' is referenced as a "
                            f"foreign-key/text annotation, but target view '{tgt}' is not among the "
                            "supplied discovered CDS views (omitted from Cube annotations unless target view is added)."
                        )
                    elif required_by_req:
                        required_missing.append(entry)
                        blocking.append(
                            f"[REQUIRED] Association '{aname}' on '{current_name}' references target "
                            f"'{tgt}' needed by the requirement/KPI mapping, but '{tgt}' is not among "
                            "the supplied discovered CDS views."
                        )
                    else:
                        optional_missing.append(entry)
                        warnings.append(
                            f"[OPTIONAL] Association '{aname}' on '{current_name}' references target "
                            f"'{tgt}', which is not among the supplied discovered CDS views (not required "
                            "unless its attributes or navigation are requested)."
                        )

                is_text_assoc = aname.lower().endswith("text") or tgt.endswith("TEXT")
                if to_many and used_fk and target_ok and not is_text_assoc:
                    unsafe_to_many.append({
                        "source_view": current_name,
                        "association": aname,
                        "target_view": tgt,
                        "cardinality": card,
                    })
                    blocking.append(
                        f"Association '{aname}' on '{current_name}' has to-many cardinality [{card}] "
                        "and cannot safely serve as a foreign-key/text target or flat join."
                    )
                elif to_many:
                    if is_text_assoc and used_fk:
                        warnings.append(
                            f"Text association '{aname}' on '{current_name}' has cardinality [{card}] "
                            "(language-dependent text view). Do not flatten without a Language = $session.system_language filter."
                        )
                    else:
                        warnings.append(
                            f"Association '{aname}' on '{current_name}' has to-many cardinality [{card}]; "
                            "do not flatten into a direct join with additive measures."
                        )

                if not on_cond:
                    warnings.append(
                        f"Association '{aname}' on '{current_name}' is missing an ON condition in supplied metadata."
                    )

        cycles = cls._detect_cycles(adj)
        blocking_cycles: List[List[str]] = []
        for cyc in cycles:
            # Standard SAP VDM header-item pairs have bidirectional navigation back-pointers
            # (e.g. I_SALESORDER._Item -> I_SALESORDERITEM and I_SALESORDERITEM._SalesOrder -> I_SALESORDER).
            # Treat 2-node bidirectional pairs as non-blocking warnings; keep 3+-node cycles blocking.
            if len(cyc) == 3 and cyc[0] == cyc[2]:
                warnings.append(
                    f"Bidirectional header/item association pair retained (not a blocking DAG cycle): "
                    f"{' -> '.join(cyc)}. Do not flatten both directions into a join."
                )
            else:
                blocking_cycles.append(cyc)
                blocking.append(f"Circular association dependency detected: {' -> '.join(cyc)}.")

        # Flag referenced FK/text associations not defined anywhere
        defined_low = {r.name.lower() for r in resolved}
        for fk_ref in sorted(fk_refs_low):
            if fk_ref not in defined_low:
                warnings.append(
                    f"Referenced association '{fk_ref}' was not found in the supplied CDS view definitions."
                )

        return AssociationClosureReport(
            resolved_associations=resolved,
            missing_targets=missing_targets,
            required_missing_targets=required_missing,
            optional_missing_targets=optional_missing,
            self_associations=self_associations,
            cycles=blocking_cycles,
            unsafe_to_many=unsafe_to_many,
            warnings=warnings,
            blocking_errors=blocking,
            max_depth_applied=max_depth,
        )
