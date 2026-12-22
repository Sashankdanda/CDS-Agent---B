"""Deterministic ABAP CDS Analytical Cube generator (Slice 3C).

Converts a validated, approved ``AnalyticalModel`` into a complete
``define view entity`` Analytical Cube DDL string (``@VDM.viewType: #COMPOSITE``,
``@Analytics.dataCategory: #CUBE``) suitable for S/4HANA 2023 and 2025.

Reuses Slice 3A registries directly:
- ``FormulaCompiler`` / ``FormulaRegistry``
- ``AnnotationsRegistry`` / ``resolve_aggregation_annotation_name``
- ``CompatibilityEngine``
- ``TemplateSelector``
- ``ParameterDependencyPlanner``

Does NOT perform SAP ADT writes, activations, or DCL creation.
"""

from __future__ import annotations

import hashlib
import re
from typing import Dict, List, Optional, Set, Tuple

from src.services.analytical_cds_generation.annotations import (
    resolve_aggregation_annotation_name,
)
from src.services.analytical_cds_generation.compatibility import CompatibilityEngine
from src.services.analytical_cds_generation.formulas import FormulaCompiler
from src.services.analytical_cds_generation.generation.models import (
    CubeGenerationResult,
    FormulaPlacementEntry,
    GeneratedCDSArtifact,
)
from src.services.analytical_cds_generation.models import (
    AggregationBehavior,
    AnalyticalAssociationSpec,
    AnalyticalFieldRef,
    AnalyticalJoinSpec,
    AnalyticalMeasureSpec,
    AnalyticalModel,
    AnalyticalSourceView,
    CDSEntityType,
    MeasureCategory,
)
from src.services.analytical_cds_generation.templates import TemplateSelector


def _safe_label(text: str, fallback: str) -> str:
    clean = (text or fallback).replace("'", "''").strip()
    return clean[:60] if clean else fallback[:60]


def _is_to_many(cardinality: str) -> bool:
    card = (cardinality or "").strip().strip("[]").strip()
    if "*" in card:
        return True
    if ".." in card:
        hi = card.split("..", 1)[1].strip()
        return hi.isdigit() and int(hi) > 1
    return False


def _rewrite_on_condition(
    on_condition: str,
    alias_by_view: Dict[str, str],
) -> str:
    """Replace source view names in an ON condition with their SQL/CDS aliases."""
    rewritten = (on_condition or "").strip()
    for vname, alias in alias_by_view.items():
        rewritten = re.sub(rf"\b{re.escape(vname)}\.", f"{alias}.", rewritten, flags=re.IGNORECASE)
    return rewritten


def _zero_literal_for_type(data_type: str) -> str:
    dt = (data_type or "").upper()
    if dt == "CURR":
        return "cast( 0 as abap.curr( 15, 2 ) )"
    if dt == "QUAN":
        return "cast( 0 as abap.quan( 13, 3 ) )"
    if dt == "CUKY":
        return "cast( '' as abap.cuky )"
    if dt == "UNIT":
        return "cast( '' as abap.unit )"
    if dt == "DATS":
        return "cast( '00000000' as abap.dats )"
    if dt in ("INT1", "INT2", "INT4", "INT8"):
        return "cast( 0 as abap.int4 )"
    return "cast( '' as abap.char( 40 ) )"


def _source_alias_map(model: AnalyticalModel) -> Tuple[AnalyticalSourceView, Dict[str, str]]:
    """Determine primary source view and stable SQL alias per participating view."""
    primary = next((sv for sv in model.source_views if sv.role == "PRIMARY"), model.source_views[0])
    alias_by_view: Dict[str, str] = {primary.cds_view_name.upper(): primary.alias or "Source"}
    for j in model.joins:
        alias_by_view[j.target_cds_view.upper()] = j.alias
    for sv in model.source_views:
        vu = sv.cds_view_name.upper()
        if vu not in alias_by_view:
            alias_by_view[vu] = sv.alias or f"_{re.sub(r'[^A-Za-z0-9]', '', vu)[:16]}"
    return primary, alias_by_view


def _qualify(view_name: str, field_name: str, alias_by_view: Dict[str, str]) -> str:
    if "." in (field_name or "") or (field_name or "").startswith("$parameters."):
        return field_name
    alias = alias_by_view.get((view_name or "").upper(), "Source")
    return f"{alias}.{field_name}"


def _is_suspected_lang_text_join(
    join: AnalyticalJoinSpec,
    model: AnalyticalModel,
    text_views: Set[str],
) -> Tuple[bool, str]:
    """Detect direct joins to language-dependent text views even if mislabeled MASTER_DATA.

    Requires explicit text-view role, ``text_association`` linkage, or language-dependent
    text-association metadata evidence. Does NOT indiscriminately block every view that
    merely contains a ``LANG`` field.
    """
    target_u = (join.target_cds_view or "").strip().upper()
    if target_u in text_views:
        return True, f"target view '{join.target_cds_view}' has role 'TEXT'"

    assocs_for_target = [
        a for a in model.associations if (a.target_cds_view or "").strip().upper() == target_u
    ]
    assoc_names_low = {a.name.strip().lower() for a in assocs_for_target}

    # Check explicit @ObjectModel.text.association references on model fields
    for fld in model.keys + model.dimensions:
        txt_assoc = (fld.text_association or "").strip().lower()
        if txt_assoc and txt_assoc in assoc_names_low:
            return (
                True,
                f"target view '{join.target_cds_view}' is referenced via text_association "
                f"'{fld.text_association}' on field '{fld.field_name}'",
            )

    # Check text-association metadata evidence (name, language filter, cardinality)
    for assoc in assocs_for_target:
        on_low = (assoc.on_condition or "").lower()
        has_lang_filter = any(tok in on_low for tok in ("$session.system_language", "spras", "language"))
        has_text_name = bool(re.search(r"text$", assoc.name.strip(), flags=re.IGNORECASE))
        if has_text_name and (_is_to_many(assoc.cardinality) or has_lang_filter):
            return (
                True,
                f"target view '{join.target_cds_view}' matches language-dependent text association "
                f"'{assoc.name}' [{assoc.cardinality}]",
            )
        if has_lang_filter and _is_to_many(assoc.cardinality):
            return (
                True,
                f"target view '{join.target_cds_view}' has to-many language-filtered association "
                f"'{assoc.name}' [{assoc.cardinality}]",
            )

    # Direct language-filtered join targeting a view explicitly named *TEXT
    join_on_low = (join.on_condition or "").lower()
    if "$session.system_language" in join_on_low and re.search(r"(?:_TEXT|TEXT)$", target_u):
        return (
            True,
            f"join '{join.alias}' applies $session.system_language filter to text view '{join.target_cds_view}'",
        )

    return False, ""


def _build_field_qualifier_map(
    model: AnalyticalModel,
    primary: AnalyticalSourceView,
    alias_by_view: Dict[str, str],
) -> Dict[str, str]:
    """Build deterministic ``field -> alias.source_field`` map prioritizing the PRIMARY source."""
    primary_u = primary.cds_view_name.upper()
    qmap: Dict[str, str] = {}
    seen_low: Set[str] = set()

    def _register(items: List[Tuple[str, str, str]]) -> None:
        for view_name, field_name, source_field in items:
            if not view_name or not source_field:
                continue
            qualified = _qualify(view_name, source_field, alias_by_view)
            for key in (field_name, source_field):
                if key and key.lower() not in seen_low:
                    seen_low.add(key.lower())
                    qmap[key] = qualified

    candidates: List[Tuple[str, str, str]] = []
    for f in model.keys + model.dimensions + model.currency_references + model.quantity_references:
        candidates.append((f.source_cds_view, f.field_name, f.source_field))
    for m in model.measures:
        if m.source_cds_view and m.source_field:
            candidates.append((m.source_cds_view, m.field_name, m.source_field))

    primary_items = [c for c in candidates if (c[0] or "").upper() == primary_u]
    secondary_items = [c for c in candidates if (c[0] or "").upper() != primary_u]
    _register(primary_items)
    _register(secondary_items)
    return qmap


class CubeCDSGenerator:
    """Deterministic generator producing ABAP CDS Cube View Entity DDL."""

    def __init__(self, template_selector: Optional[TemplateSelector] = None) -> None:
        self.template_selector = template_selector or TemplateSelector()

    def generate(self, model: AnalyticalModel) -> CubeGenerationResult:
        errors: List[str] = []
        warnings: List[str] = []
        formula_placements: List[FormulaPlacementEntry] = []

        # 1. Release & model validation guards
        compat = CompatibilityEngine.check_object_type_compatibility("CUBE_VIEW", model.sap_release)
        if not compat.get("compatible"):
            return CubeGenerationResult(
                success=False,
                errors=[str(compat.get("reason") or f"CUBE_VIEW incompatible with release {model.sap_release}")],
            )

        validation = model.validate_model()
        warnings.extend(validation.warnings)

        # 2. Guard against unsafe joins (to-many or language-dependent text joins, even if mislabeled)
        # Run join safety checks even when validate_model() also reports errors so unsafe joins are never masked.
        text_views = {sv.cds_view_name.upper() for sv in model.source_views if sv.role == "TEXT"}
        safe_joins: List[AnalyticalJoinSpec] = []
        join_errors: List[str] = []
        for join in model.joins:
            if _is_to_many(join.cardinality):
                join_errors.append(
                    f"Unsafe to-many join '{join.alias}' to '{join.target_cds_view}' [{join.cardinality}] blocked in Cube generation."
                )
                continue
            is_text_join, text_reason = _is_suspected_lang_text_join(join, model, text_views)
            if is_text_join:
                join_errors.append(
                    f"Unsupported direct analytical join to language-dependent text view '{join.target_cds_view}' "
                    f"blocked in Cube generation ({text_reason}; REQUIRES_VALIDATION)."
                )
                continue
            safe_joins.append(join)

        if not validation.valid or join_errors:
            return CubeGenerationResult(
                success=False,
                errors=list(dict.fromkeys(list(validation.errors) + join_errors)),
                warnings=list(dict.fromkeys(warnings)),
            )

        # 3. Compute alias map & field qualifier map before compiling ROW_LEVEL Cube formulas
        primary, alias_by_view = _source_alias_map(model)
        field_qualifier_map = _build_field_qualifier_map(model, primary, alias_by_view)
        available_fields = set(field_qualifier_map.keys())

        # Compile ROW_LEVEL Cube formulas using Slice 3A FormulaCompiler with strict FormulaRegistry enforcement
        compiled_formula_elems: List[Tuple[str, List[str], str]] = []
        for fir in model.formulas:
            res = FormulaCompiler.compile(
                fir,
                release=model.sap_release,
                target_layer="CUBE",
                entity_type="VIEW_ENTITY",
                enforce_registry=True,
                field_qualifier_map=field_qualifier_map,
                available_fields=available_fields,
            )
            entry = FormulaPlacementEntry(
                formula_id=fir.formula_id,
                alias=fir.alias,
                calculation_phase=fir.calculation_phase,
                target_layer="CUBE",
                strategy=str(res.get("strategy") or ""),
                compiled=bool(res.get("compiled")),
                expression_preview=str(res.get("expression") or ""),
                errors=list(res.get("errors") or []),
                warnings=list(res.get("warnings") or []),
            )
            formula_placements.append(entry)
            warnings.extend(entry.warnings)
            if not entry.compiled:
                errors.extend(entry.errors)
            else:
                compiled_formula_elems.append(
                    (fir.alias, list(res.get("annotations") or []), str(res.get("expression") or ""))
                )

        if errors:
            return CubeGenerationResult(
                success=False,
                formula_placements=formula_placements,
                errors=errors,
                warnings=warnings,
            )

        # 4. Select template contracts deterministically
        union_branches = [sv for sv in model.source_views if sv.role == "UNION_BRANCH"]
        is_union = len(union_branches) >= 2
        selected_templates = self.template_selector.select_for_object(
            cds_layer="CUBE",
            release=model.sap_release,
            has_parameters=bool(model.parameters),
            multi_source=(len(model.source_views) > 1),
        )
        template_ids = [t.template_id for t in selected_templates]

        # 5. Header annotations (release-aware, zero Datasphere, zero @Analytics.query)
        agg_ann = resolve_aggregation_annotation_name(CDSEntityType.VIEW_ENTITY, model.sap_release)
        cube_label = _safe_label(model.business_objective or f"{model.business_domain} Analytical Cube", model.cube_name)
        header_lines: List[str] = [
            f"@EndUserText.label: '{cube_label}'",
            "@VDM.viewType: #COMPOSITE",
            "@Analytics.dataCategory: #CUBE",
            "@Analytics.internalName: #LOCAL",
            f"@AccessControl.authorizationCheck: {model.authorization_check}",
            "@Metadata.ignorePropagatedAnnotations: true",
            "@AbapCatalog.viewEnhancementCategory: [#NONE]",
        ]
        header_ann_names = [line.split(":", 1)[0].strip() for line in header_lines]

        if is_union:
            return self._render_union_cube(
                model=model,
                union_branches=union_branches,
                header_lines=header_lines,
                header_ann_names=header_ann_names,
                agg_ann=agg_ann,
                template_ids=template_ids,
                compiled_formula_elems=compiled_formula_elems,
                formula_placements=formula_placements,
                warnings=warnings,
            )

        # 6. Standard single-source or join-star Cube DDL
        primary_alias = alias_by_view[primary.cds_view_name.upper()]
        lines: List[str] = list(header_lines)
        lines.append(f"define view entity {model.cube_name}")

        # Parameters
        declared_params: List[str] = []
        declared_params_low: Dict[str, str] = {}
        param_fwd_map: Dict[str, str] = {}
        if model.parameters:
            lines.append("  with parameters")
            for idx, p in enumerate(model.parameters):
                comma = "," if idx < len(model.parameters) - 1 else ""
                lines.append(f"    {p.name} : {p.data_type}{comma}")
                declared_params.append(p.name)
                declared_params_low[p.name.lower()] = p.name

        # Forward parameters to primary source if parameterized
        if primary.parameters:
            bindings: List[str] = []
            for p_name in primary.parameters:
                canon = declared_params_low.get(p_name.lower())
                if not canon:
                    errors.append(
                        f"Primary source '{primary.cds_view_name}' requires parameter '{p_name}' "
                        f"which is not declared on Cube '{model.cube_name}'."
                    )
                    continue
                bindings.append(f"{p_name} : $parameters.{canon}")
                param_fwd_map[p_name] = f"$parameters.{canon}"
            if bindings:
                lines.append(f"  as select from {primary.cds_view_name}( {', '.join(bindings)} ) as {primary_alias}")
            else:
                lines.append(f"  as select from {primary.cds_view_name} as {primary_alias}")
        else:
            lines.append(f"  as select from {primary.cds_view_name} as {primary_alias}")

        # Safe joins (forwarding parameters if joined source declares them)
        source_by_upper = {sv.cds_view_name.upper(): sv for sv in model.source_views}
        for join in safe_joins:
            j_type = join.join_type.lower()
            on_cond = _rewrite_on_condition(join.on_condition, alias_by_view)
            j_sv = source_by_upper.get(join.target_cds_view.upper())
            if j_sv and j_sv.parameters:
                j_bindings: List[str] = []
                for p_name in j_sv.parameters:
                    canon = declared_params_low.get(p_name.lower())
                    if not canon:
                        errors.append(
                            f"Joined source '{join.target_cds_view}' requires parameter '{p_name}' "
                            f"which is not declared on Cube '{model.cube_name}'."
                        )
                        continue
                    j_bindings.append(f"{p_name} : $parameters.{canon}")
                    param_fwd_map[p_name] = f"$parameters.{canon}"
                target_ref = (
                    f"{join.target_cds_view}( {', '.join(j_bindings)} )"
                    if j_bindings
                    else join.target_cds_view
                )
            else:
                target_ref = join.target_cds_view
            lines.append(f"  {j_type} join {target_ref} as {join.alias}")
            lines.append(f"    on {on_cond}")

        # Declared associations (only those pointing to valid targets)
        exposed_assocs: List[AnalyticalAssociationSpec] = []
        declared_assoc_low: Set[str] = set()
        for assoc in model.associations:
            card = assoc.cardinality.strip().strip("[]").strip() or "0..1"
            on_cond = _rewrite_on_condition(assoc.on_condition, alias_by_view)
            # Ensure primary alias isn't left unmapped in $projection syntax
            lines.append(f"  association [{card}] to {assoc.target_cds_view} as {assoc.name}")
            lines.append(f"    on {on_cond}")
            declared_assoc_low.add(assoc.name.lower())
            if assoc.expose:
                exposed_assocs.append(assoc)
            if _is_to_many(card):
                warnings.append(
                    f"To-many association '{assoc.name}' [{card}] to '{assoc.target_cds_view}' kept as "
                    "association only (not flattened into join)."
                )

        # 7. Select list elements
        lines.append("{")
        elements: List[str] = []
        projected: List[str] = []
        seen_aliases: Set[str] = set()

        def _add_elem(ann_list: List[str], expr_line: str, alias_name: str) -> None:
            low = alias_name.strip().lower()
            if low in seen_aliases:
                return
            seen_aliases.add(low)
            block = "\n".join([f"  {a}" for a in ann_list] + [f"  {expr_line}"])
            elements.append(block)
            projected.append(alias_name)

        # Keys
        for k in model.keys:
            anns = self._dim_annotations(k, declared_assoc_low)
            src_expr = _qualify(k.source_cds_view, k.source_field, alias_by_view)
            _add_elem(anns, f"key {src_expr} as {k.field_name}", k.field_name)

        # Dimensions
        for d in model.dimensions:
            anns = self._dim_annotations(d, declared_assoc_low)
            src_expr = _qualify(d.source_cds_view, d.source_field, alias_by_view)
            _add_elem(anns, f"    {src_expr} as {d.field_name}", d.field_name)

        # Currency reference codes
        for c in model.currency_references:
            anns = ["@Semantics.currencyCode: true"]
            if c.label:
                anns.insert(0, f"@EndUserText.label: '{_safe_label(c.label, c.field_name)}'")
            src_expr = _qualify(c.source_cds_view, c.source_field, alias_by_view)
            _add_elem(anns, f"    {src_expr} as {c.field_name}", c.field_name)

        # Unit of measure reference codes
        for u in model.quantity_references:
            anns = ["@Semantics.unitOfMeasure: true"]
            if u.label:
                anns.insert(0, f"@EndUserText.label: '{_safe_label(u.label, u.field_name)}'")
            src_expr = _qualify(u.source_cds_view, u.source_field, alias_by_view)
            _add_elem(anns, f"    {src_expr} as {u.field_name}", u.field_name)

        # Measures (never assign #SUM to non-additive/semi-additive/ratio/price/balance metrics)
        for m in model.measures:
            anns = self._measure_annotations(m, agg_ann)
            if m.expression:
                expr = m.expression
            elif m.source_cds_view and m.source_field:
                expr = _qualify(m.source_cds_view, m.source_field, alias_by_view)
            else:
                errors.append(f"Measure '{m.field_name}' has neither expression nor source mapping.")
                continue
            _add_elem(anns, f"    {expr} as {m.field_name}", m.field_name)

        # Compiled ROW_LEVEL Cube formulas
        for f_alias, f_anns, f_expr in compiled_formula_elems:
            _add_elem(f_anns, f"    {f_expr}", f_alias)

        # Exposed association aliases
        for assoc in exposed_assocs:
            _add_elem([], f"    {assoc.name}", assoc.name)

        if errors:
            return CubeGenerationResult(
                success=False,
                formula_placements=formula_placements,
                errors=errors,
                warnings=warnings,
            )

        lines.append(",\n".join(elements))
        lines.append("}")
        ddl = "\n".join(lines) + "\n"

        artifact = GeneratedCDSArtifact(
            entity_name=model.cube_name,
            layer="CUBE",
            entity_type="VIEW_ENTITY",
            sap_release=model.sap_release,
            source_objects=[sv.cds_view_name for sv in model.source_views],
            ddl_source=ddl,
            source_hash=hashlib.sha256(ddl.encode("utf-8")).hexdigest(),
            template_ids_used=template_ids,
            annotations_used=header_ann_names,
            projected_elements=projected,
            parameters_declared=declared_params,
            parameters_forwarded=param_fwd_map,
            formulas_compiled=[f.alias for f in formula_placements if f.compiled],
            authorization_check=model.authorization_check,
            sap_activated=False,
        )
        return CubeGenerationResult(
            success=True,
            artifact=artifact,
            formula_placements=formula_placements,
            warnings=list(dict.fromkeys(warnings)),
            errors=[],
        )

    @staticmethod
    def _dim_annotations(fld: AnalyticalFieldRef, declared_assoc_low: Set[str]) -> List[str]:
        anns: List[str] = []
        if fld.label:
            anns.append(f"@EndUserText.label: '{_safe_label(fld.label, fld.field_name)}'")
        if fld.foreign_key_association and fld.foreign_key_association.lower() in declared_assoc_low:
            anns.append(f"@ObjectModel.foreignKey.association: '{fld.foreign_key_association}'")
        if fld.text_association and fld.text_association.lower() in declared_assoc_low:
            anns.append(f"@ObjectModel.text.association: '{fld.text_association}'")
        return anns

    @staticmethod
    def _measure_annotations(meas: AnalyticalMeasureSpec, agg_ann: str) -> List[str]:
        anns: List[str] = []
        if meas.label:
            anns.append(f"@EndUserText.label: '{_safe_label(meas.label, meas.field_name)}'")

        is_forbidden_sum = (
            meas.measure_category in (
                MeasureCategory.RATIO,
                MeasureCategory.PERCENTAGE,
                MeasureCategory.NON_ADDITIVE,
                MeasureCategory.SEMI_ADDITIVE,
                MeasureCategory.DISTINCT_COUNT,
            )
            or meas.aggregation_behavior in (
                AggregationBehavior.NON_ADDITIVE,
                AggregationBehavior.SEMI_ADDITIVE,
                AggregationBehavior.DISTINCT_COUNT,
                AggregationBehavior.NONE,
            )
        )
        eff_agg = "#NONE" if (is_forbidden_sum and meas.aggregation_default == "#SUM") else meas.aggregation_default
        anns.append(f"@{agg_ann}: {eff_agg}")
        if meas.currency_reference:
            anns.append(f"@Semantics.amount.currencyCode: '{meas.currency_reference}'")
        if meas.quantity_reference:
            anns.append(f"@Semantics.quantity.unitOfMeasure: '{meas.quantity_reference}'")
        return anns

    def _render_union_cube(
        self,
        *,
        model: AnalyticalModel,
        union_branches: List[AnalyticalSourceView],
        header_lines: List[str],
        header_ann_names: List[str],
        agg_ann: str,
        template_ids: List[str],
        compiled_formula_elems: List[Tuple[str, List[str], str]],
        formula_placements: List[FormulaPlacementEntry],
        warnings: List[str],
    ) -> CubeGenerationResult:
        """Render a separate-fact UNION ALL Cube aligning columns across branches with typed zero defaults."""
        if compiled_formula_elems:
            blocked_aliases = [alias for alias, _, _ in compiled_formula_elems]
            return CubeGenerationResult(
                success=False,
                formula_placements=formula_placements,
                errors=[
                    "UNION ALL multi-fact Cube generation blocked: approved ROW_LEVEL formula(s) "
                    f"({', '.join(blocked_aliases)}) cannot be represented safely inside UNION ALL branches "
                    "without silent omission. Move derived calculations to a wrapping Composite view or "
                    "POST_AGGREGATION Consumption query."
                ],
                warnings=list(dict.fromkeys(warnings)),
            )

        lines: List[str] = list(header_lines)
        lines.append(f"define view entity {model.cube_name}")
        declared_params: List[str] = []
        declared_params_low: Dict[str, str] = {}
        param_fwd_map: Dict[str, str] = {}
        if model.parameters:
            lines.append("  with parameters")
            for idx, p in enumerate(model.parameters):
                comma = "," if idx < len(model.parameters) - 1 else ""
                lines.append(f"    {p.name} : {p.data_type}{comma}")
                declared_params.append(p.name)
                declared_params_low[p.name.lower()] = p.name

        branch_errors: List[str] = []
        projected: List[str] = []
        branch_blocks: List[str] = []
        for b_idx, branch in enumerate(union_branches):
            b_name = branch.cds_view_name.upper()
            b_alias = f"Branch{b_idx + 1}"
            if branch.parameters:
                bindings: List[str] = []
                for p_name in branch.parameters:
                    canon = declared_params_low.get(p_name.lower())
                    if not canon:
                        branch_errors.append(
                            f"UNION branch '{branch.cds_view_name}' requires parameter '{p_name}' "
                            f"which is not declared on Cube '{model.cube_name}'."
                        )
                        continue
                    bindings.append(f"{p_name} : $parameters.{canon}")
                    param_fwd_map[p_name] = f"$parameters.{canon}"
                src_clause = (
                    f"{branch.cds_view_name}( {', '.join(bindings)} )"
                    if bindings
                    else branch.cds_view_name
                )
            else:
                src_clause = branch.cds_view_name
            b_lines = [f"select from {src_clause} as {b_alias}", "{"]
            b_elems: List[str] = []
            seen_b: Set[str] = set()

            def _add_b(anns: List[str], expr_line: str, name: str) -> None:
                if name.lower() in seen_b:
                    return
                seen_b.add(name.lower())
                b_elems.append("\n".join([f"  {a}" for a in anns] + [f"  {expr_line}"]))
                if b_idx == 0:
                    projected.append(name)

            for k in model.keys:
                expr = f"{b_alias}.{k.source_field}" if k.source_cds_view.upper() == b_name else _zero_literal_for_type(k.data_type)
                _add_b([], f"key {expr} as {k.field_name}", k.field_name)
            for d in model.dimensions:
                expr = f"{b_alias}.{d.source_field}" if d.source_cds_view.upper() == b_name else _zero_literal_for_type(d.data_type)
                _add_b([], f"    {expr} as {d.field_name}", d.field_name)
            for c in model.currency_references:
                expr = f"{b_alias}.{c.source_field}" if c.source_cds_view.upper() == b_name else _zero_literal_for_type("CUKY")
                _add_b(["@Semantics.currencyCode: true"], f"    {expr} as {c.field_name}", c.field_name)
            for u in model.quantity_references:
                expr = f"{b_alias}.{u.source_field}" if u.source_cds_view.upper() == b_name else _zero_literal_for_type("UNIT")
                _add_b(["@Semantics.unitOfMeasure: true"], f"    {expr} as {u.field_name}", u.field_name)
            for m in model.measures:
                anns = self._measure_annotations(m, agg_ann)
                if m.source_cds_view and m.source_cds_view.upper() == b_name and m.source_field:
                    expr = f"{b_alias}.{m.source_field}"
                else:
                    expr = _zero_literal_for_type(m.data_type)
                _add_b(anns, f"    {expr} as {m.field_name}", m.field_name)

            b_lines.append(",\n".join(b_elems))
            b_lines.append("}")
            branch_blocks.append("\n".join(b_lines))

        if branch_errors:
            return CubeGenerationResult(
                success=False,
                formula_placements=formula_placements,
                errors=branch_errors,
                warnings=list(dict.fromkeys(warnings)),
            )

        lines.append("  as " + "\nunion all\n  ".join(branch_blocks))
        ddl = "\n".join(lines) + "\n"
        warnings.append(
            "UNION ALL multi-fact Cube generated with typed zero/empty defaults for branch-exclusive columns; "
            "verify branch key alignment and semantics before activation."
        )

        artifact = GeneratedCDSArtifact(
            entity_name=model.cube_name,
            layer="CUBE",
            entity_type="VIEW_ENTITY",
            sap_release=model.sap_release,
            source_objects=[sv.cds_view_name for sv in union_branches],
            ddl_source=ddl,
            source_hash=hashlib.sha256(ddl.encode("utf-8")).hexdigest(),
            template_ids_used=list(dict.fromkeys(template_ids + ["COMPOSITE_UNION"])),
            annotations_used=header_ann_names,
            projected_elements=projected,
            parameters_declared=declared_params,
            parameters_forwarded=param_fwd_map,
            formulas_compiled=[],
            authorization_check=model.authorization_check,
            sap_activated=False,
        )
        return CubeGenerationResult(
            success=True,
            artifact=artifact,
            formula_placements=formula_placements,
            warnings=list(dict.fromkeys(warnings)),
            errors=[],
        )
