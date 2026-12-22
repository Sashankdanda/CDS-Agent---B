"""Deterministic ABAP CDS Analytical Consumption Query generator (Slice 3C).

Builds a Consumption layer strictly on top of a generated Cube CDS view:
- Default (S/4HANA 2023 & 2025): ``define transient view entity <QUERY> provider contract analytical_query as projection on <CUBE>``
  with mandatory ``@AccessControl.authorizationCheck: #NOT_ALLOWED``.
- Explicit legacy opt-in (2023; deprecation warning in 2025):
  classic DDIC ``@Analytics.query: true`` view.

Reuses ``FormulaCompiler``, ``CompatibilityEngine``, ``TemplateSelector``, and
``resolve_aggregation_annotation_name`` from Slice 3A.
Does NOT duplicate Cube row-level formulas or perform SAP activation/SAC calls.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
import re
import sqlite3
from typing import Dict, List, Optional, Set, Tuple

from src.services.analytical_cds_generation.compatibility import CompatibilityEngine
from src.services.analytical_cds_generation.formulas import FormulaCompiler
from src.services.analytical_cds_generation.generation.models import (
    ConsumptionGenerationResult,
    CubeGenerationResult,
    FormulaPlacementEntry,
    GeneratedCDSArtifact,
)
from src.services.analytical_cds_generation.models import (
    AnalyticalModel,
    ConsumptionQuerySpec,
)
from src.services.analytical_cds_generation.templates import TemplateSelector
from src.services.requirement_intelligence.config import get_ri_config


def _safe_label(text: str, fallback: str) -> str:
    clean = (text or fallback).replace("'", "''").strip()
    return clean[:60] if clean else fallback[:60]


def _default_query_name(cube_name: str) -> str:
    stem = cube_name.removeprefix("ZI_").removeprefix("Z_").removesuffix("_CUBE").strip("_") or "ANALYTICS"
    return f"ZC_{stem[:24]}_Q"[:30].rstrip("_")


def _classic_sql_view_name(query_name: str) -> str:
    cleaned = re.sub(r"[^A-Z0-9_]", "", query_name.upper())
    return cleaned[:16]


def _query_catalog_sql_names(
    candidate_names: Set[str],
    db_path: Optional[Path] = None,
) -> Tuple[Set[str], Optional[str]]:
    """Read-only lookup of candidate SQL/CDS view names in standalone ``sap_cds.db``."""
    if not candidate_names:
        return set(), None
    target_db = db_path or get_ri_config().cds_db_path
    if not target_db.is_file():
        return set(), (
            f"Standalone sap_cds.db not found at '{target_db}'; classic SQL view name "
            "uniqueness could not be checked against local catalog (REQUIRES_VALIDATION)."
        )
    ordered = sorted({c.strip().upper() for c in candidate_names if c and c.strip()})
    if not ordered:
        return set(), None
    placeholders = ",".join("?" for _ in ordered)
    found: Set[str] = set()
    try:
        conn = sqlite3.connect(f"file:{target_db.as_posix()}?mode=ro", uri=True, timeout=5.0)
        try:
            cur = conn.cursor()
            cur.execute("PRAGMA table_info(cds_views)")
            cols = {str(r[1]).lower() for r in cur.fetchall()}
            if "cds_name" in cols:
                cur.execute(
                    f"SELECT cds_name FROM cds_views WHERE UPPER(cds_name) IN ({placeholders})",
                    ordered,
                )
                found.update(str(r[0]).strip().upper() for r in cur.fetchall() if r[0])
            if "sql_view_name" in cols:
                cur.execute(
                    f"SELECT sql_view_name FROM cds_views WHERE UPPER(sql_view_name) IN ({placeholders})",
                    ordered,
                )
                found.update(str(r[0]).strip().upper() for r in cur.fetchall() if r[0])
        finally:
            conn.close()
    except (sqlite3.Error, OSError) as exc:
        return set(), (
            f"Read-only sap_cds.db lookup for classic SQL view name collisions failed: {exc} "
            "(REQUIRES_VALIDATION)."
        )
    return found, None


def _resolve_classic_sql_view_name(
    query_name: str,
    *,
    existing_sql_view_names: Optional[Set[str]] = None,
    check_catalog_sql_names: bool = False,
    catalog_db_path: Optional[Path] = None,
) -> Tuple[Optional[str], bool, Optional[str], List[str]]:
    """Resolve a deterministic <=16-char classic ABAP SQL view name avoiding collisions."""
    warnings: List[str] = []
    base = re.sub(r"[^A-Z0-9_]", "", query_name.upper())
    if not base:
        return None, False, f"Cannot derive a valid classic SQL view name from '{query_name}'.", warnings

    candidates: List[str] = [base[:16]]
    for salt in range(100):
        digest = hashlib.sha256(f"{query_name.upper()}:{salt}".encode("utf-8")).hexdigest().upper()[:4]
        hashed = f"{base[:11]}_{digest}"[:16]
        if hashed not in candidates:
            candidates.append(hashed)

    occupied_upper = {n.strip().upper() for n in (existing_sql_view_names or set()) if n and n.strip()}
    if check_catalog_sql_names:
        cat_hits, cat_warn = _query_catalog_sql_names(set(candidates), db_path=catalog_db_path)
        occupied_upper.update(cat_hits)
        if cat_warn:
            warnings.append(cat_warn)

    for idx, cand in enumerate(candidates):
        if cand not in occupied_upper:
            if idx > 0:
                warnings.append(
                    f"Classic SQL view name '{candidates[0]}' collided with an existing name; "
                    f"resolved deterministically to '{cand}'."
                )
            return cand, idx > 0, None, warnings

    return (
        None,
        True,
        f"Unable to resolve a collision-free 16-char classic SQL view name for '{query_name}' "
        "after 100 deterministic hash attempts.",
        warnings,
    )


def _is_to_many_card(card: str) -> bool:
    c = (card or "").strip().strip("[]").strip()
    if "*" in c:
        return True
    if ".." in c:
        hi = c.split("..", 1)[1].strip()
        return hi.isdigit() and int(hi) > 1
    return False


def _is_text_like_association(assoc_name: str, target_view: str, cardinality: str, on_condition: str, model: AnalyticalModel, text_views: Set[str]) -> bool:
    target_u = (target_view or "").strip().upper()
    if target_u in text_views:
        return True
    assoc_low = (assoc_name or "").strip().lower()
    for fld in model.keys + model.dimensions:
        if (fld.text_association or "").strip().lower() == assoc_low:
            return True
    on_low = (on_condition or "").lower()
    has_lang = any(tok in on_low for tok in ("$session.system_language", "spras", "language"))
    if re.search(r"text$", assoc_low) and (_is_to_many_card(cardinality) or has_lang):
        return True
    return has_lang and _is_to_many_card(cardinality)


def _extract_helper_alias(helper_sql: str) -> str:
    last_line = (helper_sql or "").strip().splitlines()[-1].strip()
    if re.search(r"\s+as\s+", last_line, flags=re.IGNORECASE):
        return re.split(r"\s+as\s+", last_line, flags=re.IGNORECASE)[-1].strip()
    m_virt = re.match(r"(?i)^virtual\s+([A-Za-z0-9_]+)\s*:", last_line)
    if m_virt:
        return m_virt.group(1)
    return last_line.split(":")[0].strip()


class ConsumptionCDSGenerator:
    """Deterministic generator producing ABAP CDS Consumption Query DDL over a Cube."""

    def __init__(self, template_selector: Optional[TemplateSelector] = None) -> None:
        self.template_selector = template_selector or TemplateSelector()

    def generate(
        self,
        model: AnalyticalModel,
        cube_result: CubeGenerationResult,
        *,
        existing_sql_view_names: Optional[Set[str]] = None,
        check_catalog_sql_names: bool = False,
        catalog_db_path: Optional[Path] = None,
    ) -> ConsumptionGenerationResult:
        errors: List[str] = []
        warnings: List[str] = []
        formula_placements: List[FormulaPlacementEntry] = []

        if not cube_result.success or cube_result.artifact is None:
            return ConsumptionGenerationResult(
                success=False,
                errors=["Cannot generate Consumption CDS without a successful Cube generation result."],
            )

        cube_art = cube_result.artifact
        cube_projected_low = {el.lower(): el for el in cube_art.projected_elements}

        cq: ConsumptionQuerySpec = model.consumption_query or ConsumptionQuerySpec(
            query_name=_default_query_name(cube_art.entity_name),
            query_type="TRANSIENT_ANALYTICAL_QUERY",
            expose_dimensions=[d.field_name for d in model.dimensions],
            expose_measures=[m.field_name for m in model.measures],
            parameters=list(model.parameters),
        )
        query_name = cq.query_name.strip().upper()
        is_classic = cq.query_type == "CLASSIC_ANALYTICAL_QUERY"

        # 1. Release compatibility check
        q_compat = CompatibilityEngine.check_query_type_compatibility(cq.query_type, model.sap_release)
        if q_compat.get("status") == "UNSUPPORTED":
            return ConsumptionGenerationResult(
                success=False,
                errors=[str(q_compat.get("reason") or f"Query type {cq.query_type} unsupported on {model.sap_release}.")],
            )
        if q_compat.get("status") == "DEPRECATED":
            warnings.append(
                f"CLASSIC_ANALYTICAL_QUERY is deprecated on S/4HANA {model.sap_release}; "
                "prefer TRANSIENT_ANALYTICAL_QUERY (provider contract analytical_query)."
            )

        if query_name == cube_art.entity_name.upper():
            return ConsumptionGenerationResult(
                success=False,
                errors=[f"Consumption query name '{query_name}' collides with Cube name '{cube_art.entity_name}'."],
            )

        # 2. Select template contracts deterministically
        has_distinct = any(f.operation == "DISTINCT_COUNT" for f in cq.kpi_formulas)
        selected_templates = self.template_selector.select_for_object(
            cds_layer="CONSUMPTION",
            object_type=cq.query_type,
            release=model.sap_release,
            has_parameters=bool(cq.parameters or cube_art.parameters_declared),
            has_formulas=bool(cq.kpi_formulas),
            has_distinct_count=has_distinct,
        )
        template_ids = [t.template_id for t in selected_templates]

        # 3. Compile POST_AGGREGATION KPI formulas (never duplicate Cube row-level formulas)
        helper_elements: List[str] = []
        formula_blocks: List[str] = []
        compiled_formula_aliases: List[str] = []
        seen_helpers: Set[str] = set()
        target_entity = "CLASSIC_ANALYTICAL_QUERY" if is_classic else "TRANSIENT_ANALYTICAL_QUERY"

        cube_available_fields = set(cube_art.projected_elements)
        for fir in cq.kpi_formulas:
            if fir.calculation_phase == "ROW_LEVEL":
                err_msg = (
                    f"Formula '{fir.alias}' ({fir.formula_id}) is ROW_LEVEL and cannot be placed in "
                    "Consumption query; move it to Cube formulas."
                )
                formula_placements.append(
                    FormulaPlacementEntry(
                        formula_id=fir.formula_id,
                        alias=fir.alias,
                        calculation_phase=fir.calculation_phase,
                        target_layer="CONSUMPTION",
                        strategy="BLOCKED_WRONG_LAYER",
                        compiled=False,
                        expression_preview="",
                        errors=[err_msg],
                    )
                )
                errors.append(err_msg)
                continue
            compiled = FormulaCompiler.compile(
                fir,
                release=model.sap_release,
                target_layer="CONSUMPTION",
                entity_type=target_entity,
                enforce_registry=True,
                available_fields=cube_available_fields,
            )
            entry = FormulaPlacementEntry(
                formula_id=fir.formula_id,
                alias=fir.alias,
                calculation_phase=fir.calculation_phase,
                target_layer="CONSUMPTION",
                strategy=str(compiled.get("strategy") or ""),
                compiled=bool(compiled.get("compiled")),
                expression_preview=str(compiled.get("expression") or ""),
                errors=list(compiled.get("errors") or []),
                warnings=list(compiled.get("warnings") or []),
            )
            formula_placements.append(entry)
            warnings.extend(entry.warnings)
            if not entry.compiled:
                errors.extend(entry.errors)
                continue
            for h in compiled.get("helper_elements") or []:
                h_sig = h.strip().lower()
                if h_sig not in seen_helpers:
                    seen_helpers.add(h_sig)
                    helper_elements.append(h.strip())
            f_anns = [f"  @AnalyticsDetails.query.axis: #COLUMNS"] + [
                f"  {a}" for a in (compiled.get("annotations") or [])
            ]
            f_anns.append(f"  {compiled['expression']}")
            formula_blocks.append("\n".join(f_anns))
            compiled_formula_aliases.append(fir.alias)

        if errors:
            return ConsumptionGenerationResult(
                success=False,
                formula_placements=formula_placements,
                errors=errors,
                warnings=warnings,
            )

        # 4. Header annotations (strictly distinct: modern transient vs classic DDIC)
        q_label = _safe_label(f"{model.business_domain} Analytical Query" if model.business_domain else f"Query for {cube_art.entity_name}", query_name)
        if is_classic:
            sql_name, _, sql_err, sql_warnings = _resolve_classic_sql_view_name(
                query_name,
                existing_sql_view_names=existing_sql_view_names,
                check_catalog_sql_names=check_catalog_sql_names,
                catalog_db_path=catalog_db_path,
            )
            warnings.extend(sql_warnings)
            if sql_err or not sql_name:
                return ConsumptionGenerationResult(
                    success=False,
                    formula_placements=formula_placements,
                    errors=[sql_err or f"Failed to resolve classic SQL view name for '{query_name}'."],
                    warnings=warnings,
                )
            warnings.append(
                f"Classic SQL view name '{sql_name}' requires live SAP DDIC (DD02L) uniqueness check before activation."
            )
            header_lines = [
                f"@AbapCatalog.sqlViewName: '{sql_name}'",
                "@AccessControl.authorizationCheck: #CHECK",
                f"@EndUserText.label: '{q_label}'",
                "@VDM.viewType: #CONSUMPTION",
                "@Analytics.query: true",
            ]
            auth_check = "#CHECK"
            lines = list(header_lines) + [f"define view {query_name}"]
        else:
            header_lines = [
                "@AccessControl.authorizationCheck: #NOT_ALLOWED",
                f"@EndUserText.label: '{q_label}'",
                "@VDM.viewType: #CONSUMPTION",
                "@ObjectModel.modelingPattern: #ANALYTICAL_QUERY",
                "@ObjectModel.supportedCapabilities: [#ANALYTICAL_QUERY]",
            ]
            auth_check = "#NOT_ALLOWED"
            lines = list(header_lines) + [
                f"define transient view entity {query_name}",
                "  provider contract analytical_query",
            ]
        header_ann_names = [line.split(":", 1)[0].strip() for line in header_lines]

        # 5. Merge Cube required parameters + Consumption query parameters (never drop Cube parameters!)
        merged_params: List[Tuple[str, str]] = []
        seen_p_low: Set[str] = set()
        cube_param_types = {p.name.lower(): p.data_type for p in model.parameters}
        for p_name in cube_art.parameters_declared:
            if p_name.lower() not in seen_p_low:
                seen_p_low.add(p_name.lower())
                merged_params.append((p_name, cube_param_types.get(p_name.lower(), "abap.char(40)")))
        for p in cq.parameters:
            if p.name.lower() not in seen_p_low:
                seen_p_low.add(p.name.lower())
                merged_params.append((p.name, p.data_type))

        declared_params = [p[0] for p in merged_params]
        param_fwd_map: Dict[str, str] = {}
        if merged_params:
            lines.append("  with parameters")
            for idx, (pname, ptype) in enumerate(merged_params):
                comma = "," if idx < len(merged_params) - 1 else ""
                lines.append(f"    {pname} : {ptype}{comma}")

        verb = "as select from" if is_classic else "as projection on"
        if cube_art.parameters_declared:
            bindings = []
            for p_name in cube_art.parameters_declared:
                bindings.append(f"{p_name} : $parameters.{p_name}")
                param_fwd_map[p_name] = f"$parameters.{p_name}"
            lines.append(f"  {verb} {cube_art.entity_name}( {', '.join(bindings)} )")
        else:
            lines.append(f"  {verb} {cube_art.entity_name}")

        # 6. Elements: Keys/Dimensions (#ROWS), Currency/Unit refs, Helpers, Measures (#COLUMNS), KPI Formulas (#COLUMNS)
        lines.append("{")
        elements: List[str] = []
        projected: List[str] = []
        seen_elems: Set[str] = set()

        def _add_ref(anns: List[str], name: str) -> None:
            low = name.strip().lower()
            if low in seen_elems:
                return
            seen_elems.add(low)
            elements.append("\n".join([f"  {a}" for a in anns] + [f"  {name}"]))
            projected.append(name)

        # Preserve Cube keys as #ROWS dimensions (transient analytical queries never declare `key`)
        for k in model.keys:
            if k.field_name.lower() not in cube_projected_low:
                errors.append(f"Consumption query references missing Cube key '{k.field_name}'.")
                continue
            anns = ["@AnalyticsDetails.query.axis: #ROWS"]
            if k.label:
                anns.insert(0, f"@EndUserText.label: '{_safe_label(k.label, k.field_name)}'")
            _add_ref(anns, cube_projected_low[k.field_name.lower()])

        # Exposed dimensions
        dims_to_expose = cq.expose_dimensions or [d.field_name for d in model.dimensions]
        dim_meta = {d.field_name.lower(): d for d in model.dimensions}
        for d_name in dims_to_expose:
            if d_name.lower() not in cube_projected_low:
                errors.append(f"Consumption query references missing Cube dimension '{d_name}'.")
                continue
            anns = ["@AnalyticsDetails.query.axis: #ROWS"]
            d_obj = dim_meta.get(d_name.lower())
            if d_obj and d_obj.label:
                anns.insert(0, f"@EndUserText.label: '{_safe_label(d_obj.label, d_name)}'")
            _add_ref(anns, cube_projected_low[d_name.lower()])

        # Currency & Unit references
        for c in model.currency_references:
            if c.field_name.lower() in cube_projected_low:
                _add_ref([], cube_projected_low[c.field_name.lower()])
        for u in model.quantity_references:
            if u.field_name.lower() in cube_projected_low:
                _add_ref([], cube_projected_low[u.field_name.lower()])

        # Helper elements for calculated units / percent units
        for h in helper_elements:
            h_alias = _extract_helper_alias(h)
            if h_alias and h_alias.lower() not in seen_elems:
                seen_elems.add(h_alias.lower())
                elements.append(f"  {h}")
                projected.append(h_alias)

        # Exposed measures (#COLUMNS, preserving #NONE for non-additive Cube measures)
        meas_to_expose = cq.expose_measures or [m.field_name for m in model.measures]
        meas_meta = {m.field_name.lower(): m for m in model.measures}
        for m_name in meas_to_expose:
            if m_name.lower() not in cube_projected_low:
                errors.append(f"Consumption query references missing Cube measure '{m_name}'.")
                continue
            anns: List[str] = []
            m_obj = meas_meta.get(m_name.lower())
            if m_obj and m_obj.label:
                anns.append(f"@EndUserText.label: '{_safe_label(m_obj.label, m_name)}'")
            if m_obj and m_obj.aggregation_default == "#NONE":
                anns.append("@Aggregation.default: #NONE")
            anns.append("@AnalyticsDetails.query.axis: #COLUMNS")
            _add_ref(anns, cube_projected_low[m_name.lower()])

        # Compiled post-aggregation KPI formulas
        for f_alias, f_block in zip(compiled_formula_aliases, formula_blocks):
            if f_alias.lower() in seen_elems:
                errors.append(f"Duplicate KPI formula alias '{f_alias}' collides with an existing query element.")
                continue
            seen_elems.add(f_alias.lower())
            elements.append(f_block)
            projected.append(f_alias)

        # Expose Cube text associations (language-dependent consumption hint)
        text_views = {sv.cds_view_name.upper() for sv in model.source_views if sv.role == "TEXT"}
        for assoc in model.associations:
            if assoc.expose and assoc.name.lower() in cube_projected_low:
                if _is_text_like_association(
                    assoc.name,
                    assoc.target_cds_view,
                    assoc.cardinality,
                    assoc.on_condition,
                    model,
                    text_views,
                ):
                    warnings.append(
                        f"Language-dependent text association '{assoc.name}' -> '{assoc.target_cds_view}' "
                        "remains exposed from Cube; ensure language filtering ($session.system_language) during analytical consumption."
                    )

        if errors:
            return ConsumptionGenerationResult(
                success=False,
                formula_placements=formula_placements,
                errors=errors,
                warnings=warnings,
            )

        lines.append(",\n".join(elements))
        lines.append("}")

        if cq.default_filters:
            lines.append("where " + "\n  and ".join(cq.default_filters))

        ddl = "\n".join(lines) + "\n"
        artifact = GeneratedCDSArtifact(
            entity_name=query_name,
            layer="CONSUMPTION",
            entity_type=target_entity,
            sap_release=model.sap_release,
            source_objects=[cube_art.entity_name],
            ddl_source=ddl,
            source_hash=hashlib.sha256(ddl.encode("utf-8")).hexdigest(),
            template_ids_used=template_ids,
            annotations_used=header_ann_names,
            projected_elements=projected,
            parameters_declared=declared_params,
            parameters_forwarded=param_fwd_map,
            formulas_compiled=compiled_formula_aliases,
            helper_elements=helper_elements,
            authorization_check=auth_check,
            sap_activated=False,
        )
        return ConsumptionGenerationResult(
            success=True,
            artifact=artifact,
            formula_placements=formula_placements,
            warnings=list(dict.fromkeys(warnings)),
            errors=[],
        )
