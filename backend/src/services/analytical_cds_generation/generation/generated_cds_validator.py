"""Deterministic 18-check static validator for generated Cube & Consumption CDS DDL.

Static validation does NOT replace live SAP ADT syntax check or ABAP activation.
Always sets ``replaces_sap_activation=False`` and ``sap_adt_syntax_check_performed=False``.
"""

from __future__ import annotations

import re
from typing import List, Set

from src.services.analytical_cds_generation.compatibility import CompatibilityEngine
from src.services.analytical_cds_generation.generation.cube_generator import _is_suspected_lang_text_join
from src.services.analytical_cds_generation.generation.models import (
    CDSValidationReport,
    ConsumptionGenerationResult,
    CubeGenerationResult,
)
from src.services.analytical_cds_generation.models import AnalyticalModel


_CDS_ENTITY_NAME_RE = re.compile(r"^[ZY][A-Z0-9_]{2,29}$")
_CARD_RE = re.compile(r"^(\*|\d+)(?:\.\.(\*|\d+))?$")
_PLACEHOLDER_RE = re.compile(r"\{\{|\}\}|<[A-Za-z0-9_ ]+>")


def _is_to_many(card: str) -> bool:
    c = (card or "").strip().strip("[]").strip()
    if "*" in c:
        return True
    if ".." in c:
        hi = c.split("..", 1)[1].strip()
        return hi.isdigit() and int(hi) > 1
    return False


def _balanced_delimiters(ddl: str) -> bool:
    p_depth = 0
    b_depth = 0
    in_str = False
    for ch in ddl:
        if ch == "'":
            in_str = not in_str
        elif not in_str:
            if ch == "(":
                p_depth += 1
            elif ch == ")":
                p_depth -= 1
            elif ch == "{":
                b_depth += 1
            elif ch == "}":
                b_depth -= 1
            if p_depth < 0 or b_depth < 0:
                return False
    return p_depth == 0 and b_depth == 0


class GeneratedCDSValidator:
    """Runs 18 deterministic static checks across generated Cube and Consumption DDL."""

    @classmethod
    def validate(
        cls,
        model: AnalyticalModel,
        cube_result: CubeGenerationResult,
        consumption_result: ConsumptionGenerationResult,
    ) -> CDSValidationReport:
        errors: List[str] = []
        warnings: List[str] = []
        cube_errors: List[str] = []
        cons_errors: List[str] = []

        if not cube_result.success or cube_result.artifact is None:
            cube_errors.append("Cube generation did not produce an artifact.")
        if not consumption_result.success or consumption_result.artifact is None:
            cons_errors.append("Consumption generation did not produce an artifact.")

        if cube_errors or cons_errors:
            all_errs = cube_errors + cons_errors
            return CDSValidationReport(
                valid=False,
                status="STATIC_VALIDATION_FAILED",
                checks_performed=18,
                errors=all_errs,
                warnings=warnings,
                cube_valid=not cube_errors,
                consumption_valid=not cons_errors,
                replaces_sap_activation=False,
                sap_adt_syntax_check_performed=False,
            )

        cube = cube_result.artifact
        cons = consumption_result.artifact
        assert cube is not None and cons is not None
        cube_ddl = cube.ddl_source
        cons_ddl = cons.ddl_source
        is_classic = cons.entity_type == "CLASSIC_ANALYTICAL_QUERY"

        # 1. CDS entity naming
        if not _CDS_ENTITY_NAME_RE.match(cube.entity_name.upper()):
            cube_errors.append(f"Invalid Cube entity name '{cube.entity_name}'.")
        if not _CDS_ENTITY_NAME_RE.match(cons.entity_name.upper()):
            cons_errors.append(f"Invalid Consumption entity name '{cons.entity_name}'.")
        if cube.entity_name.upper() == cons.entity_name.upper():
            cons_errors.append(f"Consumption name '{cons.entity_name}' collides with Cube name.")

        # 2. Required annotations & forbidden annotations
        for req_ann in ("@EndUserText.label", "@VDM.viewType: #COMPOSITE", "@Analytics.dataCategory: #CUBE", "@AccessControl.authorizationCheck"):
            if req_ann not in cube_ddl:
                cube_errors.append(f"Cube DDL missing required annotation '{req_ann}'.")
        if re.search(r"(?i)@Analytics\.query\s*:", cube_ddl):
            cube_errors.append("Cube DDL must not contain @Analytics.query.")
        if re.search(r"(?i)@Datasphere", cube_ddl):
            cube_errors.append("Cube DDL must not contain @Datasphere annotations.")

        if is_classic:
            for req_ann in ("@AbapCatalog.sqlViewName", "@VDM.viewType: #CONSUMPTION", "@Analytics.query: true"):
                if req_ann not in cons_ddl:
                    cons_errors.append(f"Classic Consumption query missing '{req_ann}'.")
        else:
            for req_ann in (
                "@AccessControl.authorizationCheck: #NOT_ALLOWED",
                "@VDM.viewType: #CONSUMPTION",
                "provider contract analytical_query",
            ):
                if req_ann not in cons_ddl:
                    cons_errors.append(f"Transient Consumption query missing '{req_ann}'.")
            if re.search(r"(?i)@AbapCatalog\.sqlViewName", cons_ddl):
                cons_errors.append("Transient analytical query must not declare @AbapCatalog.sqlViewName.")
            if re.search(r"(?i)@Analytics\.query\s*:", cons_ddl):
                cons_errors.append("Transient analytical query must not mix legacy @Analytics.query: true.")
            if re.search(r"(?i)@AnalyticsDetails\.query\.formula", cons_ddl):
                cons_errors.append("Transient analytical query must use inline @Aggregation.default: #FORMULA, not @AnalyticsDetails.query.formula.")
        if re.search(r"(?i)@Datasphere", cons_ddl):
            cons_errors.append("Consumption DDL must not contain @Datasphere annotations.")

        # 3 & 16 & 17. Source view references & layer dependency correctness
        approved_sources = {sv.cds_view_name.upper() for sv in model.source_views}
        for src in cube.source_objects:
            if src.upper() not in approved_sources:
                cube_errors.append(f"Cube references unapproved source view '{src}'.")
            if not re.search(
                rf"\b(?:select\s+from|join|association\s+\[[^\]]*\]\s+to)\s+{re.escape(src)}\b",
                cube_ddl,
                flags=re.IGNORECASE,
            ):
                cube_errors.append(f"Cube DDL does not reference declared source '{src}'.")

        expected_verb = "as select from" if is_classic else "as projection on"
        if not re.search(rf"{expected_verb}\s+{re.escape(cube.entity_name)}\b", cons_ddl, flags=re.IGNORECASE):
            cons_errors.append(
                f"Consumption DDL must reference generated Cube '{cube.entity_name}' via '{expected_verb}'."
            )

        # 4 & 13. Field references (planned keys/dims/measures present)
        cube_proj_low = {p.lower() for p in cube.projected_elements}
        cons_proj_low = {p.lower() for p in cons.projected_elements}
        for fld in model.keys + model.dimensions + model.currency_references + model.quantity_references:
            if fld.field_name.lower() not in cube_proj_low:
                cube_errors.append(f"Planned field '{fld.field_name}' missing from Cube projection.")
        for meas in model.measures:
            if meas.field_name.lower() not in cube_proj_low:
                cube_errors.append(f"Planned measure '{meas.field_name}' missing from Cube projection.")

        # 5. Join references (no unapproved, to-many, or language-dependent text joins)
        text_views = {sv.cds_view_name.upper() for sv in model.source_views if sv.role == "TEXT"}
        for join in model.joins:
            if join.target_cds_view.upper() not in approved_sources:
                cube_errors.append(f"Join targets unapproved view '{join.target_cds_view}'.")
            if _is_to_many(join.cardinality):
                cube_errors.append(f"Unsafe to-many join '{join.alias}' [{join.cardinality}] present in Cube.")
            is_text_join, text_reason = _is_suspected_lang_text_join(join, model, text_views)
            if is_text_join:
                cube_errors.append(
                    f"Unsupported direct join to text view '{join.target_cds_view}' ({text_reason})."
                )

        # 6 & 7. Association references & cardinality consistency
        declared_assocs = {a.name.lower(): a for a in model.associations}
        for assoc in model.associations:
            card = assoc.cardinality.strip().strip("[]").strip()
            m_card = _CARD_RE.match(card)
            if not m_card:
                cube_errors.append(f"Association '{assoc.name}' has invalid cardinality '{assoc.cardinality}'.")
            elif m_card.group(2) and m_card.group(1).isdigit() and m_card.group(2).isdigit():
                if int(m_card.group(1)) > int(m_card.group(2)):
                    cube_errors.append(f"Association '{assoc.name}' has inverted cardinality '{card}'.")

        for ref_hit in re.findall(r"@ObjectModel\.(?:foreignKey|text)\.association\s*:\s*'([^']+)'", cube_ddl, flags=re.IGNORECASE):
            if ref_hit.strip().lower() not in declared_assocs:
                cube_errors.append(f"Cube annotation references undeclared association '{ref_hit}'.")

        # 8. Parameter declarations and bindings
        for p_name in cube.parameters_declared:
            if not re.search(rf"\b{re.escape(p_name)}\b", cons_ddl, flags=re.IGNORECASE):
                cons_errors.append(f"Cube parameter '{p_name}' is not declared/forwarded in Consumption query.")

        # 9. Currency and quantity references exist in Cube projection
        for ref in re.findall(r"@Semantics\.amount\.currencyCode\s*:\s*'([^']+)'", cube_ddl, flags=re.IGNORECASE):
            if ref.strip().lower() not in cube_proj_low:
                cube_errors.append(f"Cube currency reference '{ref}' is not in projected elements.")
        for ref in re.findall(r"@Semantics\.quantity\.unitOfMeasure\s*:\s*'([^']+)'", cube_ddl, flags=re.IGNORECASE):
            if ref.strip().lower() not in cube_proj_low:
                cube_errors.append(f"Cube quantity unit reference '{ref}' is not in projected elements.")
        for ref in re.findall(r"@Semantics\.quantity\.unitOfMeasure\s*:\s*'([^']+)'", cons_ddl, flags=re.IGNORECASE):
            if ref.strip().lower() not in cons_proj_low:
                cons_errors.append(f"Consumption quantity unit reference '{ref}' is not in projected elements.")

        # 10. Formula expression integrity, placeholders, delimiters, trailing commas
        for label, ddl, err_bucket in (("Cube", cube_ddl, cube_errors), ("Consumption", cons_ddl, cons_errors)):
            if _PLACEHOLDER_RE.search(ddl):
                err_bucket.append(f"{label} DDL contains unresolved template placeholders.")
            if not _balanced_delimiters(ddl):
                err_bucket.append(f"{label} DDL has unbalanced parentheses or braces.")
            if re.search(r",\s*\}", ddl):
                err_bucket.append(f"{label} DDL has a trailing comma before closing brace '}}'.")
            if re.search(r"(?is)\bwith\s+parameters\s+as\s+(?:select|projection)\b", ddl):
                err_bucket.append(f"{label} DDL contains an empty 'with parameters' clause.")

        if re.search(r"(?i)\bndiv0\s*\(", cube_ddl):
            cube_errors.append("Cube DDL must not use NDIV0().")
        if re.search(r"(?i)\bratio_of\s*\(", cube_ddl):
            cube_errors.append("Cube DDL must not use analytical query function ratio_of().")
        if not is_classic and re.search(r"(?i)\bndiv0\s*\(", cons_ddl):
            cons_errors.append("Transient analytical query must use ratio_of(), not NDIV0().")

        # 11. Aggregation annotations (no #SUM on keys/dims/non-additive)
        for meas in model.measures:
            if meas.aggregation_default == "#SUM" and (
                meas.measure_category.value in ("RATIO", "PERCENTAGE", "NON_ADDITIVE", "SEMI_ADDITIVE", "DISTINCT_COUNT")
            ):
                cube_errors.append(f"Non-additive measure '{meas.field_name}' must not carry #SUM.")
        # Guard DDL text directly for #SUM preceding a key element
        if re.search(r"@(?:Aggregation\.default|DefaultAggregation)\s*:\s*#SUM\s*\n(?:\s*@[^\n]+\n)*\s*key\s+", cube_ddl, flags=re.IGNORECASE):
            cube_errors.append("Cube DDL applies #SUM aggregation directly to a key element.")

        # 12. Release compatibility
        if not CompatibilityEngine.is_supported_release(model.sap_release):
            cube_errors.append(f"Unsupported SAP S/4HANA release '{model.sap_release}'.")
        if is_classic and model.sap_release == "2025":
            warnings.append("CLASSIC_ANALYTICAL_QUERY is deprecated on S/4HANA 2025.")

        # 14 & 15. Duplicate aliases / element names
        for label, elems, err_bucket in (
            ("Cube", cube.projected_elements, cube_errors),
            ("Consumption", cons.projected_elements, cons_errors),
        ):
            seen: Set[str] = set()
            for el in elems:
                low = el.strip().lower()
                if low in seen:
                    err_bucket.append(f"Duplicate element/alias '{el}' detected in {label} projection.")
                seen.add(low)

        # 18. No placeholder '1 as KPI' without exception aggregation
        stripped_casts = re.sub(r"cast\s*\([^)]*\)", "", cons_ddl, flags=re.IGNORECASE)
        for m in re.finditer(r"\b1\s+as\s+([A-Za-z0-9_]+)\b", stripped_casts, flags=re.IGNORECASE):
            window = cons_ddl[max(0, m.start() - 260) : m.start()]
            if "@AnalyticsDetails.exceptionAggregationSteps" not in window:
                cons_errors.append(
                    f"Placeholder expression '1 as {m.group(1)}' detected without exceptionAggregationSteps."
                )

        errors = cube_errors + cons_errors
        is_valid = len(errors) == 0
        return CDSValidationReport(
            valid=is_valid,
            status="STATIC_VALIDATION_PASSED" if is_valid else "STATIC_VALIDATION_FAILED",
            checks_performed=18,
            errors=errors,
            warnings=list(dict.fromkeys(warnings)),
            cube_valid=len(cube_errors) == 0,
            consumption_valid=len(cons_errors) == 0,
            replaces_sap_activation=False,
            sap_adt_syntax_check_performed=False,
        )
