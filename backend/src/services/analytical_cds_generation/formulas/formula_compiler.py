"""Release- & object-type-aware FormulaIR validator and compiler.

Selectively adapted from ``cds-code-agent/backend/app/knowledge/formulas_registry.py``.
Enforces ``FormulaRegistry`` as the single source of truth for formula definitions,
expected operations, calculation phases, semantic operand roles (including strict
separation of ``FORMULA_GROSS_MARGIN_PCT`` vs. ``FORMULA_REVENUE_TO_COST_RATIO``),
and CDS field qualification inside SQL/Cube expressions.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from src.services.analytical_cds_generation.formulas.formula_registry import FormulaRegistry
from src.services.analytical_cds_generation.models import FormulaDefinition, FormulaIR, SUPPORTED_RELEASES


_SQL_KEYWORDS: Set[str] = {
    "case", "when", "then", "else", "end", "and", "or", "not", "is", "initial",
    "null", "division", "cast", "as", "abap", "curr", "quan", "dec", "decfloat34",
    "int4", "int8", "char", "numc", "unit", "cuky", "dats", "curr_to_decfloat_amount",
    "ratio_of", "portion", "total", "ndiv0", "dats_days_between", "coalesce",
}

_IDENT_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\b")
_SUB_EXPR_RE = re.compile(
    r"^\s*\(?\s*(?:curr_to_decfloat_amount\s*\(\s*)?([A-Za-z0-9_.$]+)\s*\)?\s*-\s*"
    r"(?:curr_to_decfloat_amount\s*\(\s*)?([A-Za-z0-9_.$]+)\s*\)?\s*\)?\s*$",
    re.IGNORECASE,
)

# Authoritative contract constraints keyed by registered formula_id.
_FORMULA_CONTRACTS: Dict[str, Dict[str, Any]] = {
    "FORMULA_GROSS_PROFIT": {
        "operations": {"SUBTRACT"},
        "phases": {"ROW_LEVEL"},
        "semantics": {"AMOUNT"},
    },
    "FORMULA_GROSS_MARGIN_PCT": {
        "operations": {"PERCENTAGE"},
        "phases": {"POST_AGGREGATION"},
        "semantics": {"DIMENSIONLESS"},
    },
    "FORMULA_REVENUE_TO_COST_RATIO": {
        "operations": {"PERCENTAGE", "RATIO"},
        "phases": {"POST_AGGREGATION"},
        "semantics": {"DIMENSIONLESS"},
    },
    "FORMULA_AVG_SELLING_PRICE": {
        "operations": {"RATIO", "SAFE_DIVIDE"},
        "phases": {"POST_AGGREGATION"},
        "semantics": {"QUANTITY", "DIMENSIONLESS"},
    },
    "FORMULA_AVG_INVOICE_VALUE": {
        "operations": {"RATIO", "SAFE_DIVIDE"},
        "phases": {"POST_AGGREGATION"},
        "semantics": {"AMOUNT", "DIMENSIONLESS"},
    },
    "FORMULA_YOY_GROWTH_PCT": {
        "operations": {"PERCENTAGE"},
        "phases": {"POST_AGGREGATION"},
        "semantics": {"DIMENSIONLESS"},
    },
    "FORMULA_TARGET_ATTAINMENT_PCT": {
        "operations": {"PERCENTAGE"},
        "phases": {"POST_AGGREGATION"},
        "semantics": {"DIMENSIONLESS"},
    },
    "FORMULA_TARGET_GAP": {
        "operations": {"SUBTRACT", "VARIANCE"},
        "phases": {"ROW_LEVEL"},
        "semantics": {"AMOUNT"},
    },
    "FORMULA_DISTINCT_COUNT": {
        "operations": {"DISTINCT_COUNT"},
        "phases": {"POST_AGGREGATION"},
        "semantics": {"COUNT"},
    },
    "FORMULA_AVERAGE": {
        "operations": {"RATIO", "SAFE_DIVIDE"},
        "phases": {"POST_AGGREGATION"},
        "semantics": {"DIMENSIONLESS", "AMOUNT", "QUANTITY"},
    },
    "FORMULA_PERCENTAGE": {
        "operations": {"PERCENTAGE"},
        "phases": {"POST_AGGREGATION"},
        "semantics": {"DIMENSIONLESS"},
    },
    "FORMULA_RATIO": {
        "operations": {"RATIO", "SAFE_DIVIDE"},
        "phases": {"POST_AGGREGATION"},
        "semantics": {"DIMENSIONLESS", "QUANTITY", "AMOUNT"},
    },
    "FORMULA_SAFE_DIVISION": {
        "operations": {"SAFE_DIVIDE", "RATIO"},
        "phases": {"ROW_LEVEL", "POST_AGGREGATION"},
        "semantics": {"DIMENSIONLESS", "QUANTITY", "AMOUNT"},
    },
    "FORMULA_VARIANCE": {
        "operations": {"VARIANCE", "SUBTRACT"},
        "phases": {"ROW_LEVEL"},
        "semantics": {"AMOUNT"},
    },
    "FORMULA_VARIANCE_PCT": {
        "operations": {"PERCENTAGE"},
        "phases": {"POST_AGGREGATION"},
        "semantics": {"DIMENSIONLESS"},
    },
    "FORMULA_MARGIN": {
        "operations": {"SUBTRACT"},
        "phases": {"ROW_LEVEL"},
        "semantics": {"AMOUNT"},
    },
    "FORMULA_SNAPSHOT": {
        "operations": {"SNAPSHOT"},
        "phases": {"ROW_LEVEL"},
        "semantics": {"AMOUNT"},
    },
}

_GROSS_PROFIT_TOKENS = ("grossprofit", "marginamount", "profit")
_REVENUE_TOKENS = ("revenue", "netamount", "netrevenue", "salesamount", "netsales")
_COST_TOKENS = ("cost", "cogs", "expense", "wavwr")


def _norm_tok(expr: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (expr or "").split(".")[-1].lower())


def _is_revenue_like(expr: str) -> bool:
    t = _norm_tok(expr)
    return any(tok in t for tok in _REVENUE_TOKENS) and not any(tok in t for tok in _COST_TOKENS) and "profit" not in t


def _is_cost_like(expr: str) -> bool:
    t = _norm_tok(expr)
    return any(tok in t for tok in _COST_TOKENS) and "profit" not in t


def _is_gross_profit_like(expr: str) -> bool:
    t = _norm_tok(expr)
    return any(tok in t for tok in _GROSS_PROFIT_TOKENS) and "pct" not in t and "percent" not in t


def _decfloat_wrap(operand: str, wrap: bool) -> str:
    op_s = operand.strip()
    if not wrap or "curr_to_decfloat_amount(" in op_s.lower():
        return op_s
    if any(ch in op_s for ch in ("-", "+", "*", "/")) and " " in op_s:
        return op_s
    return f"curr_to_decfloat_amount( {op_s} )"


def _extract_bare_identifiers(expr: str) -> List[str]:
    """Extract bare field identifiers outside string literals, parameters, and qualified paths."""
    if not expr:
        return []
    # Mask single-quoted string literals and $session/$parameters/$projection references
    cleaned = re.sub(r"'[^']*'", " ", expr)
    cleaned = re.sub(r"\$[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z0-9_]+", " ", cleaned)
    # Remove already-qualified tokens like Alias.Field
    cleaned = re.sub(r"\b[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z0-9_]+\b", " ", cleaned)
    found: List[str] = []
    for m in _IDENT_RE.finditer(cleaned):
        tok = m.group(1)
        if tok.lower() in _SQL_KEYWORDS or tok.isdigit():
            continue
        if tok not in found:
            found.append(tok)
    return found


def _qualify_expression(
    expr: str,
    field_qualifier_map: Optional[Dict[str, str]],
) -> Tuple[str, List[str]]:
    """Qualify bare field identifiers in ``expr`` using ``field_qualifier_map`` (case-insensitive).

    Returns ``(qualified_expr, unresolved_identifiers)``. Never double-qualifies
    already-qualified paths (``Alias.Field``) or ``$parameters.*`` / ``$session.*``
    / ``$projection.*`` references.
    """
    if not expr or field_qualifier_map is None:
        return expr, []

    lookup = {k.lower(): v for k, v in field_qualifier_map.items()}
    unresolved: List[str] = []

    # Protect string literals, $prefix.ident, and Alias.Field from rewriting
    placeholders: List[str] = []

    def _mask(match: re.Match[str]) -> str:
        idx = len(placeholders)
        placeholders.append(match.group(0))
        return f"__MASK_{idx}__"

    masked = re.sub(r"'[^']*'", _mask, expr)
    masked = re.sub(r"\$[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z0-9_]+", _mask, masked)
    masked = re.sub(r"\b[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z0-9_]+\b", _mask, masked)

    def _replace_ident(match: re.Match[str]) -> str:
        tok = match.group(1)
        if tok.startswith("__MASK_") or tok.lower() in _SQL_KEYWORDS or tok.isdigit():
            return tok
        mapped = lookup.get(tok.lower())
        if mapped:
            return mapped
        if tok not in unresolved:
            unresolved.append(tok)
        return tok

    qualified = _IDENT_RE.sub(_replace_ident, masked)
    for idx, orig in enumerate(placeholders):
        qualified = qualified.replace(f"__MASK_{idx}__", orig)
    return qualified, unresolved


_SHARED_REGISTRY = FormulaRegistry()


class FormulaCompiler:
    """Compiles a registered, contract-validated FormulaIR into ABAP CDS syntax."""

    @staticmethod
    def resolve_strategy(target_layer: str, entity_type: str) -> str:
        layer_u = (target_layer or "CONSUMPTION").upper()
        etype_u = (entity_type or "").upper()
        if layer_u == "CONSUMPTION":
            if etype_u in ("CLASSIC_ANALYTICAL_QUERY", "CLASSIC_ANALYTICAL_QUERY_DDIC_VIEW", "DDIC_BASED_VIEW"):
                return "CLASSIC_ANALYTICAL_QUERY"
            return "MODERN_ANALYTICAL_PROJECTION"
        if layer_u == "CUBE":
            return "CUBE_EXPRESSION"
        return "BASIC_COMPOSITE_SQL"

    @staticmethod
    def check_context_matrix(
        *,
        operation: str,
        release: str = "2023",
        entity_type: str = "TRANSIENT_ANALYTICAL_QUERY",
        expression_context: str = "INLINE_PROJECTION_FORMULA",
    ) -> Tuple[bool, str]:
        op_u = (operation or "").upper()
        et_u = (entity_type or "").upper()
        ctx_u = (expression_context or "").upper()
        rel = str(release or "").strip()

        if rel not in SUPPORTED_RELEASES:
            return False, (
                f"Unsupported SAP S/4HANA release '{release}'. "
                f"Supported releases: {', '.join(SUPPORTED_RELEASES)}."
            )

        is_modern = et_u in (
            "TRANSIENT_ANALYTICAL_QUERY",
            "ANALYTICAL_PROJECTION_VIEW",
            "PROJECTION_VIEW",
            "TRANSIENT_VIEW_ENTITY",
        )
        if is_modern and ctx_u == "ANALYTICAL_FORMULA_ANNOTATION" and op_u != "DISTINCT_COUNT":
            return False, (
                f"In modern {et_u} (provider contract analytical_query), use inline expression-based "
                "@Aggregation.default: #FORMULA (ratio_of / curr_to_decfloat_amount / arithmetic), "
                "NOT classic @AnalyticsDetails.query.formula + constant carrier."
            )
        if op_u in ("PERCENTAGE", "RATIO", "SAFE_DIVIDE") and ctx_u == "ANALYTICAL_FORMULA_ANNOTATION":
            if et_u in ("BASIC_VIEW", "CUBE_VIEW", "COMPOSITE_VIEW", "DIMENSION_VIEW", "TEXT_VIEW"):
                return False, f"NDIV0/@AnalyticsDetails.query.formula is unsupported in SQL select list / {et_u}."
        if op_u == "DISTINCT_COUNT" and et_u not in (
            "TRANSIENT_ANALYTICAL_QUERY",
            "ANALYTICAL_PROJECTION_VIEW",
            "CLASSIC_ANALYTICAL_QUERY",
            "CLASSIC_ANALYTICAL_QUERY_DDIC_VIEW",
            "PROJECTION_VIEW",
            "DDIC_BASED_VIEW",
        ):
            return False, (
                f"#COUNT_DISTINCT exception aggregation is supported only in Consumption Analytical Queries, not '{et_u}'."
            )
        return True, ""

    @staticmethod
    def validate_ir(ir: Union[FormulaIR, Dict[str, Any]]) -> Tuple[bool, List[str]]:
        """Validate FormulaIR structure and operand/semantics completeness without compiling."""
        errors: List[str] = []
        data = ir.model_dump() if isinstance(ir, FormulaIR) else dict(ir or {})
        fid = str(data.get("formula_id") or "").strip().upper()
        alias = str(data.get("alias") or fid).strip()
        op = str(data.get("operation") or "SAFE_DIVIDE").strip().upper()
        num = str(data.get("numerator") or "").strip()
        den = str(data.get("denominator") or "").strip()
        sem = str(data.get("result_semantics") or "DIMENSIONLESS").strip().upper()
        curr_ref = str(data.get("currency_reference") or "").strip()

        if not fid:
            errors.append("FormulaIR requires a non-empty 'formula_id'.")
        if not alias:
            errors.append("FormulaIR requires a non-empty 'alias'.")
        if op in ("SAFE_DIVIDE", "RATIO", "PERCENTAGE", "SUBTRACT", "VARIANCE") and (not num or not den):
            errors.append(f"Formula '{fid}' ({op}) requires both non-empty numerator and denominator operands.")
        if op == "DISTINCT_COUNT" and not num:
            errors.append(f"Formula '{fid}' (DISTINCT_COUNT) requires target exceptionAggregationElement in 'numerator'.")
        if sem == "AMOUNT" and not curr_ref:
            errors.append(f"Formula '{fid}' has AMOUNT semantics but missing currency_reference.")
        if sem == "AMOUNT" and op == "PERCENTAGE":
            errors.append(
                f"Percentage formula '{fid}' ('{alias}') must be DIMENSIONLESS/PERCENTAGE, "
                f"not AMOUNT with currency '{curr_ref}'."
            )
        return len(errors) == 0, errors

    @staticmethod
    def validate_against_registry(
        ir: Union[FormulaIR, Dict[str, Any]],
        *,
        registry: Optional[FormulaRegistry] = None,
        target_layer: Optional[str] = None,
        available_fields: Optional[Set[str]] = None,
        release: str = "2023",
    ) -> Tuple[bool, Optional[FormulaDefinition], List[str]]:
        """Validate ``ir`` strictly against the authoritative ``FormulaRegistry`` definition.

        Rejects:
        - Unknown / unregistered ``formula_id``.
        - Unsupported release for the registered formula.
        - Incompatible ``operation``, ``calculation_phase``, or ``result_semantics``.
        - Semantically confused operands (e.g. ``NetAmount / CostAmount`` submitted as
          ``FORMULA_GROSS_MARGIN_PCT``, or ``GrossProfit / NetAmount`` submitted as
          ``FORMULA_REVENUE_TO_COST_RATIO``).
        - Missing / unresolved operand fields when ``available_fields`` is provided.
        """
        reg = registry or _SHARED_REGISTRY
        data = ir.model_dump() if isinstance(ir, FormulaIR) else dict(ir or {})
        fid = str(data.get("formula_id") or "").strip().upper()
        alias = str(data.get("alias") or fid).strip()
        op = str(data.get("operation") or "").strip().upper()
        phase = str(data.get("calculation_phase") or "POST_AGGREGATION").strip().upper()
        sem = str(data.get("result_semantics") or "DIMENSIONLESS").strip().upper()
        num = str(data.get("numerator") or "").strip()
        den = str(data.get("denominator") or "").strip()

        errors: List[str] = []
        fdef = reg.get(fid)
        if fdef is None:
            return False, None, [
                f"Unregistered formula_id '{fid}' (alias '{alias}'); all formulas must come from FormulaRegistry."
            ]

        rel = str(release or "").strip()
        if fdef.supported_releases and rel not in fdef.supported_releases:
            errors.append(
                f"Formula '{fid}' is not supported on SAP S/4HANA release '{rel}' "
                f"(supported: {fdef.supported_releases})."
            )

        # Validate phase against registered calculation_stage
        expected_phase = "POST_AGGREGATION" if fdef.calculation_stage == "POST_AGGREGATION_CONSUMPTION" else "ROW_LEVEL"
        contract = _FORMULA_CONTRACTS.get(fid)
        allowed_phases = contract["phases"] if contract else {expected_phase}
        if phase not in allowed_phases:
            errors.append(
                f"Formula '{fid}' ('{alias}') has invalid calculation_phase '{phase}'; "
                f"registry requires {sorted(allowed_phases)}."
            )

        # Validate operation & output semantics against contract
        if contract:
            if op not in contract["operations"]:
                errors.append(
                    f"Formula '{fid}' ('{alias}') has incompatible operation '{op}'; "
                    f"registry requires {sorted(contract['operations'])}."
                )
            if sem not in contract["semantics"]:
                errors.append(
                    f"Formula '{fid}' ('{alias}') has incompatible result_semantics '{sem}'; "
                    f"registry requires {sorted(contract['semantics'])}."
                )

        # Validate target layer alignment when specified
        if target_layer:
            tl = target_layer.upper()
            if expected_phase == "POST_AGGREGATION" and tl in ("BASIC", "CUBE", "COMPOSITE"):
                errors.append(
                    f"Formula '{fid}' ('{alias}') is POST_AGGREGATION and cannot be placed in '{tl}'."
                )
            if expected_phase == "ROW_LEVEL" and tl == "CONSUMPTION" and fid != "FORMULA_SAFE_DIVISION":
                errors.append(
                    f"Formula '{fid}' ('{alias}') is ROW_LEVEL and belongs in Cube/Composite, not '{tl}'."
                )

        # Strict semantic operand identity checks (prevent Gross Margin % <-> Revenue-to-Cost confusion)
        if fid == "FORMULA_GROSS_MARGIN_PCT":
            sub_match = _SUB_EXPR_RE.match(num)
            if sub_match:
                left_term, right_term = sub_match.group(1), sub_match.group(2)
                if _norm_tok(left_term) != _norm_tok(den) or not _is_revenue_like(left_term) or not _is_cost_like(right_term):
                    errors.append(
                        f"FORMULA_GROSS_MARGIN_PCT ('{alias}') subtraction form must be "
                        f"(Revenue - Cost) / Revenue * 100; got '({num}) / ({den})'."
                    )
            else:
                if _is_cost_like(den):
                    errors.append(
                        f"FORMULA_GROSS_MARGIN_PCT ('{alias}') cannot divide by Cost '{den}'. "
                        "Use FORMULA_REVENUE_TO_COST_RATIO for Revenue / Cost * 100, or provide "
                        "GrossProfit / Revenue (or (Revenue - Cost) / Revenue)."
                    )
                elif not _is_gross_profit_like(num) or not _is_revenue_like(den):
                    errors.append(
                        f"FORMULA_GROSS_MARGIN_PCT ('{alias}') requires numerator=GrossProfit (or '(Revenue - Cost)') "
                        f"and denominator=Revenue; got numerator='{num}', denominator='{den}'."
                    )

        if fid == "FORMULA_REVENUE_TO_COST_RATIO":
            if _is_gross_profit_like(num) or not _is_revenue_like(num) or not _is_cost_like(den):
                errors.append(
                    f"FORMULA_REVENUE_TO_COST_RATIO ('{alias}') requires numerator=Revenue and "
                    f"denominator=Cost; got numerator='{num}', denominator='{den}'."
                )

        # Verify referenced operand identifiers exist in available_fields (when supplied)
        if available_fields is not None:
            avail_low = {f.strip().lower() for f in available_fields if f and f.strip()}
            for expr in (num, den):
                for ident in _extract_bare_identifiers(expr):
                    if ident.lower() not in avail_low:
                        errors.append(
                            f"Formula '{fid}' ('{alias}') references unresolved field '{ident}'."
                        )

        return len(errors) == 0, fdef, errors

    @staticmethod
    def compile(
        ir: Union[FormulaIR, Dict[str, Any]],
        *,
        release: str = "2023",
        target_layer: str = "CONSUMPTION",
        entity_type: str = "TRANSIENT_ANALYTICAL_QUERY",
        enforce_registry: bool = True,
        registry: Optional[FormulaRegistry] = None,
        field_qualifier_map: Optional[Dict[str, str]] = None,
        available_fields: Optional[Set[str]] = None,
    ) -> Dict[str, Any]:
        """Compile a FormulaIR into layer-, entity-, and release-appropriate CDS expressions."""
        data = ir.model_dump() if isinstance(ir, FormulaIR) else dict(ir or {})
        fid = str(data.get("formula_id") or "").upper()
        op = str(data.get("operation") or "SAFE_DIVIDE").upper()
        num = str(data.get("numerator") or "").strip()
        den = str(data.get("denominator") or "").strip()
        phase = str(data.get("calculation_phase") or "POST_AGGREGATION").upper()
        sem = str(data.get("result_semantics") or "DIMENSIONLESS").upper()
        curr_ref = str(data.get("currency_reference") or "").strip()
        unit_ref = str(data.get("unit_reference") or "").strip()
        alias = str(data.get("alias") or fid or "CalculatedKPI").strip()
        num_is_curr = bool(data.get("numerator_is_currency", False))
        den_is_curr = bool(data.get("denominator_is_currency", False))
        layer_u = (target_layer or "CONSUMPTION").upper()
        etype_u = (entity_type or "").upper()
        rel = str(release or "").strip()
        strategy = FormulaCompiler.resolve_strategy(layer_u, etype_u)

        _, errors = FormulaCompiler.validate_ir(data)
        warnings: List[str] = []
        annotations: List[str] = []
        helper_elements: List[str] = []

        # Mandatory registry & operand contract validation (default enabled)
        if enforce_registry:
            _, _, reg_errors = FormulaCompiler.validate_against_registry(
                data,
                registry=registry,
                target_layer=layer_u,
                available_fields=available_fields,
                release=rel,
            )
            for re_msg in reg_errors:
                if re_msg not in errors:
                    errors.append(re_msg)
        elif available_fields is not None:
            avail_low = {f.strip().lower() for f in available_fields if f and f.strip()}
            for expr in (num, den):
                for ident in _extract_bare_identifiers(expr):
                    if ident.lower() not in avail_low:
                        errors.append(f"Formula '{fid}' ('{alias}') references unresolved field '{ident}'.")

        if sem == "QUANTITY" and not unit_ref and strategy != "MODERN_ANALYTICAL_PROJECTION":
            errors.append(f"Formula '{fid}' has QUANTITY semantics but missing unit_reference.")

        if strategy == "CLASSIC_ANALYTICAL_QUERY":
            expr_ctx = "EXCEPTION_AGGREGATION" if op == "DISTINCT_COUNT" else "ANALYTICAL_FORMULA_ANNOTATION"
            if rel == "2025":
                warnings.append(
                    "Classic DDIC analytical query (@Analytics.query: true) is deprecated in S/4HANA 2025; "
                    "prefer TRANSIENT_ANALYTICAL_QUERY."
                )
        elif strategy == "MODERN_ANALYTICAL_PROJECTION":
            expr_ctx = "EXCEPTION_AGGREGATION" if op == "DISTINCT_COUNT" else "INLINE_PROJECTION_FORMULA"
        else:
            expr_ctx = "ABAP_CDS_SELECT_LIST"

        ok_ctx, ctx_err = FormulaCompiler.check_context_matrix(
            operation=op, release=rel, entity_type=etype_u, expression_context=expr_ctx
        )
        if not ok_ctx:
            errors.append(ctx_err)

        if phase == "POST_AGGREGATION" and layer_u in ("BASIC", "CUBE", "COMPOSITE"):
            msg = f"Post-aggregation formula '{fid}' cannot execute in {layer_u}; place in CONSUMPTION analytical query."
            if msg not in errors:
                errors.append(msg)

        # Qualify field references for SQL/Cube select-list context
        q_num, q_den = num, den
        if strategy in ("BASIC_COMPOSITE_SQL", "CUBE_EXPRESSION") and field_qualifier_map is not None:
            q_num, unres_num = _qualify_expression(num, field_qualifier_map)
            q_den, unres_den = _qualify_expression(den, field_qualifier_map)
            for ident in dict.fromkeys(unres_num + unres_den):
                errors.append(
                    f"Formula '{fid}' ('{alias}') references unresolved field '{ident}' in {layer_u} source context."
                )

        if errors:
            return {
                "compiled": False,
                "strategy": strategy,
                "formula_id": fid,
                "alias": alias,
                "layer": layer_u,
                "release": rel,
                "errors": errors,
                "warnings": warnings,
                "annotations": [],
                "helper_elements": [],
                "expression": "",
            }

        # Strategy 4: Modern Transient Analytical Projection View (provider contract analytical_query)
        if strategy == "MODERN_ANALYTICAL_PROJECTION":
            annotations.append(f"@EndUserText.label: '{alias}'")
            if op == "DISTINCT_COUNT":
                annotations.append("@Aggregation.default: #FORMULA")
                annotations.append(
                    "@AnalyticsDetails.exceptionAggregationSteps: "
                    f"[{{ exceptionAggregationBehavior: #COUNT_DISTINCT, exceptionAggregationElements: ['{num}'] }}]"
                )
                return {
                    "compiled": True,
                    "strategy": strategy,
                    "formula_id": fid,
                    "alias": alias,
                    "layer": layer_u,
                    "release": rel,
                    "errors": [],
                    "warnings": warnings,
                    "annotations": annotations,
                    "helper_elements": [],
                    "expression": f"cast( 1 as abap.int4 ) as {alias}",
                    "context": "EXCEPTION_AGGREGATION",
                }

            if op == "PERCENTAGE":
                pct_unit = unit_ref or "PercentUnit"
                helper_elements.append(
                    f"  @EndUserText.label: 'Percent Unit'\n  cast( '%' as abap.unit( 3 ) ) as {pct_unit}"
                )
                annotations.append("@Aggregation.default: #FORMULA")
                annotations.append(f"@Semantics.quantity.unitOfMeasure: '{pct_unit}'")
                num_expr = _decfloat_wrap(num, num_is_curr)
                den_expr = _decfloat_wrap(den, den_is_curr)
                return {
                    "compiled": True,
                    "strategy": strategy,
                    "formula_id": fid,
                    "alias": alias,
                    "layer": layer_u,
                    "release": rel,
                    "errors": [],
                    "warnings": warnings,
                    "annotations": annotations,
                    "helper_elements": helper_elements,
                    "expression": f"ratio_of( portion => {num_expr}, total => {den_expr} ) * 100 as {alias}",
                    "context": "INLINE_PROJECTION_FORMULA",
                }

            if op in ("SAFE_DIVIDE", "RATIO"):
                annotations.append("@Aggregation.default: #FORMULA")
                if sem == "QUANTITY":
                    calc_unit = unit_ref or "CalcPriceUnit"
                    helper_elements.append(
                        f"  @EndUserText.label: 'Calculated Price Unit'\n  virtual {calc_unit} : dd_cds_calculated_unit"
                    )
                    annotations.append(f"@Semantics.quantity.unitOfMeasure: '{calc_unit}'")
                elif sem == "AMOUNT" and curr_ref:
                    annotations.append(f"@Semantics.amount.currencyCode: '{curr_ref}'")
                num_expr = _decfloat_wrap(num, num_is_curr)
                den_expr = _decfloat_wrap(den, den_is_curr)
                return {
                    "compiled": True,
                    "strategy": strategy,
                    "formula_id": fid,
                    "alias": alias,
                    "layer": layer_u,
                    "release": rel,
                    "errors": [],
                    "warnings": warnings,
                    "annotations": annotations,
                    "helper_elements": helper_elements,
                    "expression": f"ratio_of( portion => {num_expr}, total => {den_expr} ) as {alias}",
                    "context": "INLINE_PROJECTION_FORMULA",
                }

            if op in ("SUBTRACT", "VARIANCE"):
                annotations.append("@Aggregation.default: #FORMULA")
                if sem == "AMOUNT" and curr_ref:
                    annotations.append(f"@Semantics.amount.currencyCode: '{curr_ref}'")
                elif sem == "QUANTITY" and unit_ref:
                    annotations.append(f"@Semantics.quantity.unitOfMeasure: '{unit_ref}'")
                num_expr = _decfloat_wrap(num, num_is_curr)
                den_expr = _decfloat_wrap(den, den_is_curr)
                return {
                    "compiled": True,
                    "strategy": strategy,
                    "formula_id": fid,
                    "alias": alias,
                    "layer": layer_u,
                    "release": rel,
                    "errors": [],
                    "warnings": warnings,
                    "annotations": annotations,
                    "helper_elements": [],
                    "expression": f"( {num_expr} - {den_expr} ) as {alias}",
                    "context": "INLINE_PROJECTION_FORMULA",
                }

        # Strategy 3: Classic DDIC Analytical Query (@Analytics.query: true + @AnalyticsDetails.query.formula)
        if strategy == "CLASSIC_ANALYTICAL_QUERY":
            agg_formula_ann = "@DefaultAggregation: #FORMULA"
            annotations.append(f"@EndUserText.label: '{alias}'")
            if sem == "AMOUNT" and curr_ref:
                annotations.append(f"@Semantics.amount.currencyCode: '{curr_ref}'")
            elif sem == "QUANTITY" and unit_ref:
                annotations.append(f"@Semantics.quantity.unitOfMeasure: '{unit_ref}'")

            if op == "DISTINCT_COUNT":
                annotations.append(agg_formula_ann)
                annotations.append(
                    "@AnalyticsDetails.exceptionAggregationSteps: "
                    f"[{{ exceptionAggregationBehavior: #COUNT_DISTINCT, exceptionAggregationElements: ['{num}'] }}]"
                )
                annotations.append("@AnalyticsDetails.query.formula: '1'")
                return {
                    "compiled": True,
                    "strategy": strategy,
                    "formula_id": fid,
                    "alias": alias,
                    "layer": layer_u,
                    "release": rel,
                    "errors": [],
                    "warnings": warnings,
                    "annotations": annotations,
                    "helper_elements": [],
                    "expression": f"cast( 1 as abap.int4 ) as {alias}",
                    "context": "EXCEPTION_AGGREGATION",
                }
            if op == "PERCENTAGE":
                annotations.append(agg_formula_ann)
                annotations.append(f"@AnalyticsDetails.query.formula: 'NDIV0( ( {num} ) / ( {den} ) ) * 100'")
                return {
                    "compiled": True,
                    "strategy": strategy,
                    "formula_id": fid,
                    "alias": alias,
                    "layer": layer_u,
                    "release": rel,
                    "errors": [],
                    "warnings": warnings,
                    "annotations": annotations,
                    "helper_elements": [],
                    "expression": f"cast( 0 as abap.decfloat34 ) as {alias}",
                    "context": "ANALYTICAL_FORMULA_ANNOTATION",
                }
            if op in ("SAFE_DIVIDE", "RATIO"):
                annotations.append(agg_formula_ann)
                annotations.append(f"@AnalyticsDetails.query.formula: 'NDIV0( ( {num} ) / ( {den} ) )'")
                return {
                    "compiled": True,
                    "strategy": strategy,
                    "formula_id": fid,
                    "alias": alias,
                    "layer": layer_u,
                    "release": rel,
                    "errors": [],
                    "warnings": warnings,
                    "annotations": annotations,
                    "helper_elements": [],
                    "expression": f"cast( 0 as abap.decfloat34 ) as {alias}",
                    "context": "ANALYTICAL_FORMULA_ANNOTATION",
                }
            if op in ("SUBTRACT", "VARIANCE"):
                annotations.append(agg_formula_ann)
                annotations.append(f"@AnalyticsDetails.query.formula: '( {num} ) - ( {den} )'")
                return {
                    "compiled": True,
                    "strategy": strategy,
                    "formula_id": fid,
                    "alias": alias,
                    "layer": layer_u,
                    "release": rel,
                    "errors": [],
                    "warnings": warnings,
                    "annotations": annotations,
                    "helper_elements": [],
                    "expression": f"cast( 0 as abap.decfloat34 ) as {alias}",
                    "context": "ANALYTICAL_FORMULA_ANNOTATION",
                }

        # Strategies 1 & 2: BASIC_COMPOSITE_SQL and CUBE_EXPRESSION (never emit NDIV0 or ratio_of here)
        if op in ("SAFE_DIVIDE", "RATIO"):
            expr = f"case when {q_den} <> 0 then division( {q_num}, {q_den}, 4 ) else cast( 0 as abap.dec(15,4) ) end as {alias}"
        elif op == "PERCENTAGE":
            expr = f"case when {q_den} <> 0 then division( {q_num} * 100, {q_den}, 2 ) else cast( 0 as abap.dec(15,2) ) end as {alias}"
        elif op in ("SUBTRACT", "VARIANCE"):
            annotations.append("@Aggregation.default: #SUM")
            if curr_ref:
                annotations.append(f"@Semantics.amount.currencyCode: '{curr_ref}'")
            elif unit_ref:
                annotations.append(f"@Semantics.quantity.unitOfMeasure: '{unit_ref}'")
            expr = f"( {q_num} - {q_den} ) as {alias}"
        elif op == "SNAPSHOT":
            annotations.append("@Aggregation.default: #NONE")
            if curr_ref:
                annotations.append(f"@Semantics.amount.currencyCode: '{curr_ref}'")
            expr = (
                f"case when PostingDate <= $parameters.P_KeyDate and "
                f"( ClearingDate is initial or ClearingDate > $parameters.P_KeyDate ) "
                f"then {q_num} else cast( 0 as abap.curr(15,2) ) end as {alias}"
            )
        else:
            expr = f"{q_num} as {alias}"

        return {
            "compiled": True,
            "strategy": strategy,
            "formula_id": fid,
            "alias": alias,
            "layer": layer_u,
            "release": rel,
            "errors": [],
            "warnings": warnings,
            "annotations": annotations,
            "helper_elements": [],
            "expression": expr,
            "context": "ABAP_CDS_SELECT_LIST",
        }


def get_formula_documentation_audit() -> List[Dict[str, object]]:
    """Structured S/4HANA 2023 & 2025 formula audit without claiming live SAP compilation."""
    return [
        {
            "feature": "ratio_of( portion => ..., total => ... )",
            "releases": ["2023", "2025"],
            "supported_context": "TRANSIENT_ANALYTICAL_QUERY (define transient view entity ... provider contract analytical_query)",
            "unsupported_context": ["BASIC_VIEW", "COMPOSITE_VIEW", "CUBE_VIEW", "CLASSIC_ANALYTICAL_QUERY"],
            "zero_denominator_and_null_behavior": "Post-aggregation analytical runtime evaluation guards zero total cleanly.",
            "verification_status": "DOCUMENTATION_VERIFIED",
            "requires_sap_syntax_verification": True,
        },
        {
            "feature": "NDIV0( expr )",
            "releases": ["2023"],
            "deprecated_in": ["2025"],
            "supported_context": "Classic @AnalyticsDetails.query.formula annotation string on DDIC-based @Analytics.query: true view",
            "unsupported_context": ["ABAP_CDS_SELECT_LIST", "VIEW_ENTITY", "TRANSIENT_ANALYTICAL_QUERY"],
            "zero_denominator_and_null_behavior": "Returns 0 on zero denominator inside classic Analytical Engine.",
            "verification_status": "DOCUMENTATION_VERIFIED",
            "requires_sap_syntax_verification": True,
        },
        {
            "feature": "CURR_TO_DECFLOAT_AMOUNT( curr )",
            "releases": ["2023", "2025"],
            "supported_context": ["ABAP_CDS_SELECT_LIST", "TRANSIENT_ANALYTICAL_QUERY"],
            "unsupported_context": ["QUAN operands (accepts CURR only)"],
            "zero_denominator_and_null_behavior": "Preserves NULL.",
            "verification_status": "DOCUMENTATION_VERIFIED",
            "requires_sap_syntax_verification": True,
        },
        {
            "feature": "GET_NUMERIC_VALUE( curr_or_quan )",
            "releases": ["2023", "2025"],
            "supported_context": ["ABAP_CDS_SELECT_LIST", "TRANSIENT_ANALYTICAL_QUERY"],
            "unsupported_context": ["CHAR/DEC/INT operands"],
            "zero_denominator_and_null_behavior": "Preserves NULL; sensitive to operand scaling.",
            "verification_status": "REQUIRES_SAP_SYNTAX_VERIFICATION",
            "requires_sap_syntax_verification": True,
        },
        {
            "feature": "@AnalyticsDetails.exceptionAggregationSteps (#COUNT_DISTINCT)",
            "releases": ["2023", "2025"],
            "supported_context": ["TRANSIENT_ANALYTICAL_QUERY", "CLASSIC_ANALYTICAL_QUERY"],
            "zero_denominator_and_null_behavior": "Evaluates over non-null projected key values.",
            "verification_status": "DOCUMENTATION_VERIFIED",
            "requires_sap_syntax_verification": True,
        },
        {
            "feature": "virtual <Unit> : dd_cds_calculated_unit & % unit",
            "releases": ["2023", "2025"],
            "supported_context": ["TRANSIENT_ANALYTICAL_QUERY"],
            "zero_denominator_and_null_behavior": "Derived dynamically by Analytical Engine.",
            "verification_status": "REQUIRES_SAP_SYNTAX_VERIFICATION",
            "requires_sap_syntax_verification": True,
        },
    ]
