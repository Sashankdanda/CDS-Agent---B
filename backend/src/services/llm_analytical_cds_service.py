"""LLM-Driven Analytical CDS Plan, ABAP CDS Code Generation & Validation Service.

Clean, direct flow with zero static formula registry guesswork:
1. Receive business requirement + REAL discovered CDSViewMetadata objects.
2. Call Gemini LLM to design the complete Cube + Analytical Query architecture,
   joins/associations, dimensions, measures, calculated KPI formulas, parameters,
   and filters for human verification.
3. Pass the verified plan + real metadata to Gemini LLM to generate syntactically
   accurate SAP S/4HANA ABAP CDS DDL for both the Cube (``define view entity``)
   and Consumption Analytical Query (``provider contract analytical_query``).
4. Validate generated DDL deterministically for ABAP CDS syntax, annotations,
   balanced braces, trailing commas, key fields, and source/field grounding.
5. Support iterative LLM refinement (user feedback or validator auto-fix).
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from src.logging_config import logger
from src.sap.models import CDSViewMetadata
from src.services.gemini_service import GeminiService


def _compact_metadata(views: List[CDSViewMetadata]) -> List[Dict[str, Any]]:
    """Serialize real CDSViewMetadata concisely for LLM prompting (preserving exact SAP names)."""
    compacted: List[Dict[str, Any]] = []
    for v in views:
        fields_out: List[Dict[str, Any]] = []
        for f in v.fields or []:
            anns = f.annotations or {}
            curr_ref = (
                anns.get("Semantics.amount.currencyCode")
                or anns.get("semantics.amount.currencycode")
            )
            unit_ref = (
                anns.get("Semantics.quantity.unitOfMeasure")
                or anns.get("semantics.quantity.unitofmeasure")
            )
            agg_def = (
                anns.get("Aggregation.default")
                or anns.get("aggregation.default")
                or anns.get("DefaultAggregation")
            )
            f_item: Dict[str, Any] = {
                "name": f.alias or f.name,
                "abap_type": (f.abap_type or f.data_type or "UNKNOWN").upper(),
                "is_key": bool(f.is_key),
            }
            if f.description:
                f_item["label"] = f.description
            if curr_ref:
                f_item["currency_ref"] = str(curr_ref).strip("'\"")
            if unit_ref:
                f_item["unit_ref"] = str(unit_ref).strip("'\"")
            if agg_def:
                f_item["default_agg"] = str(agg_def)
            if f.length:
                f_item["length"] = f.length
            if f.decimals:
                f_item["decimals"] = f.decimals
            fields_out.append(f_item)

        assocs_out = [
            {
                "name": a.name,
                "target_entity": a.target_entity,
                "cardinality": a.cardinality,
                "on_condition": a.on_condition,
            }
            for a in (v.associations or [])
        ]

        params_out = []
        for p in v.parameters or []:
            if isinstance(p, dict):
                params_out.append({
                    "name": p.get("name") or p.get("parameter_name") or "",
                    "data_type": p.get("data_type") or p.get("type") or "",
                })
            else:
                params_out.append({"name": str(p), "data_type": ""})

        compacted.append({
            "view_name": v.view_name,
            "description": v.description or "",
            "layer": v.layer.value if hasattr(v.layer, "value") else str(v.layer),
            "parameters": params_out,
            "fields": fields_out,
            "associations": assocs_out,
        })
    return compacted


def _sanitize_cds_name(raw: Optional[str], fallback: str) -> str:
    clean = re.sub(r"[^A-Z0-9_]", "_", (raw or "").strip().upper()).strip("_")
    if not clean:
        clean = fallback
    if clean[0] not in ("Z", "Y"):
        clean = f"Z{clean}"
    return clean[:30].rstrip("_")


def _strip_code_fences(ddl: str) -> str:
    text = (ddl or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*\n?", "", text)
        text = re.sub(r"\n?```\s*$", "", text)
    return text.strip()


def _strip_comments(ddl: str) -> str:
    text = re.sub(r"/\*[\s\S]*?\*/", "", ddl or "")
    text = re.sub(r"//.*$", "", text, flags=re.MULTILINE)
    text = re.sub(r"--.*$", "", text, flags=re.MULTILINE)
    return text


def _check_single_ddl(
    ddl: str,
    expected_name: str,
    layer: str,
    allowed_source_views: Set[str],
    expected_cube_name: str = "",
) -> Tuple[List[str], List[str]]:
    """Deterministic ABAP CDS syntax and grounding checks for one DDL object."""
    errors: List[str] = []
    warnings: List[str] = []

    if not ddl or not ddl.strip():
        return [f"{layer} DDL is empty."], []

    clean = _strip_comments(ddl)
    upper_name = (expected_name or "").strip().upper()

    if not re.fullmatch(r"[ZY][A-Z0-9_]{2,29}", upper_name):
        errors.append(
            f"{layer} CDS name '{upper_name}' must start with Z or Y and be 3-30 chars (A-Z, 0-9, _)."
        )

    if re.search(r"@AbapCatalog\.sqlViewName\b", clean, re.IGNORECASE):
        errors.append(
            f"{layer} uses obsolete @AbapCatalog.sqlViewName; modern CDS view entities must omit it."
        )

    if re.search(r"\bselect\s+\*", clean, re.IGNORECASE):
        errors.append(f"{layer} uses 'select *', which is forbidden in ABAP CDS view entities.")

    # Balanced braces and parentheses
    if clean.count("{") == 0 or clean.count("{") != clean.count("}"):
        errors.append(
            f"{layer} has unbalanced curly braces ('{{'={clean.count('{')}, '}}'={clean.count('}')})."
        )
    if clean.count("(") != clean.count(")"):
        errors.append(
            f"{layer} has unbalanced parentheses ('('={clean.count('(')}, ')'={clean.count(')')})."
        )

    # Trailing comma immediately before closing brace '}'
    if re.search(r",\s*}", clean):
        errors.append(f"{layer} contains a trailing comma before '}}' (syntax error in ABAP CDS).")

    brace_idx = clean.find("{")
    close_idx = clean.rfind("}")
    header_part = clean[:brace_idx] if brace_idx > 0 else clean
    body_part = clean[brace_idx + 1 : close_idx] if (brace_idx >= 0 and close_idx > brace_idx) else ""

    if layer == "CUBE":
        if not re.search(r"\bdefine\s+(?:root\s+)?view\s+entity\b", header_part, re.IGNORECASE):
            errors.append("CUBE must use 'define view entity <NAME>'.")
        if not re.search(r"@Analytics\.dataCategory\s*:\s*#CUBE\b", header_part, re.IGNORECASE):
            errors.append("CUBE is missing '@Analytics.dataCategory: #CUBE'.")
        if not re.search(r"@AccessControl\.authorizationCheck\s*:", header_part, re.IGNORECASE):
            warnings.append("CUBE should include '@AccessControl.authorizationCheck: #CHECK' (or #NOT_REQUIRED).")
        if body_part and not re.search(r"\bkey\s+[A-Za-z0-9_.$]+", body_part, re.IGNORECASE):
            errors.append("CUBE must declare at least one 'key' element.")
        if body_part and re.search(r"\bassociation\s*(?:\[[^\]]*\])?\s*to\b", body_part, re.IGNORECASE):
            errors.append("CUBE declares an association inside '{ }'; associations must appear before '{'.")
        if re.search(r"\b(sum|avg|min|max|count)\s*\(", body_part, re.IGNORECASE) and not re.search(
            r"\bgroup\s+by\b", clean[close_idx + 1 :] if close_idx >= 0 else "", re.IGNORECASE
        ):
            warnings.append("CUBE uses SQL aggregate functions; verify a matching 'group by' clause follows '}'.")

        # Check source grounding for from/join targets
        from_match = re.search(r"\bas\s+select\s+from\s+([A-Za-z0-9_/]+)", header_part, re.IGNORECASE)
        if from_match:
            src_name = from_match.group(1).upper()
            if allowed_source_views and src_name not in allowed_source_views:
                warnings.append(
                    f"CUBE primary source '{src_name}' was not in the selected discovery set; confirm it exists in SAP."
                )
        for join_m in re.finditer(
            r"\b(?:left\s+outer\s+|right\s+outer\s+|inner\s+|cross\s+)?join\s+([A-Za-z0-9_/]+)",
            header_part,
            re.IGNORECASE,
        ):
            j_target = join_m.group(1).upper()
            if allowed_source_views and j_target not in allowed_source_views:
                warnings.append(
                    f"CUBE join target '{j_target}' was not in the selected discovery set; confirm it exists and has valid keys in SAP."
                )
    else:
        # QUERY layer
        if not re.search(
            r"\bdefine\s+(?:transient\s+)?view\s+entity\b", header_part, re.IGNORECASE
        ):
            errors.append("QUERY must use 'define transient view entity <NAME>'.")
        if not re.search(
            r"\bprovider\s+contract\s+analytical_query\b", header_part, re.IGNORECASE
        ):
            errors.append("QUERY must specify 'provider contract analytical_query'.")
        if re.search(r"@AnalyticsDetails\.query\.formula\b", clean, re.IGNORECASE):
            errors.append(
                "QUERY uses classic '@AnalyticsDetails.query.formula' which is incompatible with modern 'provider contract analytical_query'. Use '@Aggregation.default: #FORMULA' with inline expression."
            )
        if expected_cube_name:
            proj_m = re.search(r"\bas\s+projection\s+on\s+([A-Za-z0-9_/]+)", header_part, re.IGNORECASE)
            if not proj_m:
                errors.append(f"QUERY must specify 'as projection on {expected_cube_name}'.")
            elif proj_m.group(1).upper() != expected_cube_name.upper():
                errors.append(
                    f"QUERY projects on '{proj_m.group(1).upper()}', expected Cube '{expected_cube_name.upper()}'."
                )
        if re.search(r"@Analytics\.dataCategory\s*:\s*#CUBE\b", header_part, re.IGNORECASE):
            errors.append("QUERY must NOT carry '@Analytics.dataCategory: #CUBE'.")

    # Entity name consistency check
    def_m = re.search(
        r"\bdefine\s+(?:root\s+|transient\s+|custom\s+)?view\s+entity\s+([A-Za-z0-9_/]+)",
        header_part,
        re.IGNORECASE,
    )
    if def_m and upper_name and def_m.group(1).upper() != upper_name:
        warnings.append(
            f"{layer} DDL declares entity '{def_m.group(1)}' which differs from configured name '{upper_name}'."
        )

    return errors, warnings


def validate_abap_cds_pair(
    cube_name: str,
    cube_ddl: str,
    query_name: str,
    query_ddl: str,
    discovered_views: List[CDSViewMetadata],
    sap_release: str = "2023",
) -> Dict[str, Any]:
    """Validate generated Cube and Analytical Query CDS DDL pair."""
    allowed = {v.view_name.strip().upper() for v in (discovered_views or []) if v.view_name}
    cube_errs, cube_warns = _check_single_ddl(cube_ddl, cube_name, "CUBE", allowed)
    query_errs, query_warns = _check_single_ddl(
        query_ddl, query_name, "QUERY", allowed, expected_cube_name=cube_name
    )

    all_errors = cube_errs + query_errs
    all_warnings = cube_warns + query_warns
    return {
        "valid": len(all_errors) == 0,
        "sap_release": sap_release,
        "errors": all_errors,
        "warnings": all_warnings,
        "cube_errors": cube_errs,
        "cube_warnings": cube_warns,
        "query_errors": query_errs,
        "query_warnings": query_warns,
    }


class LLMAnalyticalCDSService:
    """Orchestrates Gemini-powered analytical CDS architecture planning & ABAP DDL generation."""

    def __init__(self, gemini_service: Optional[GeminiService] = None) -> None:
        self.gemini = gemini_service or GeminiService()

    async def generate_plan(
        self,
        *,
        requirement_text: str,
        discovered_views: List[CDSViewMetadata],
        sap_release: str = "2023",
        cube_name: Optional[str] = None,
        query_name: Optional[str] = None,
        user_feedback: Optional[str] = None,
        previous_plan: Optional[Dict[str, Any]] = None,
        requirement_analysis: Optional[Dict[str, Any]] = None,
        fields_by_view_hints: Optional[Dict[str, Any]] = None,
        join_hints: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Use Gemini LLM to design a complete, verifiable Cube + Query plan from real CDS metadata."""
        if not self.gemini.enabled:
            raise RuntimeError(
                "Gemini LLM is not configured. Set GEMINI_API_KEY in backend/.env to generate analytical plans and code."
            )
        if not discovered_views:
            raise ValueError("At least one discovered CDS view with metadata is required.")

        compact_views = _compact_metadata(discovered_views)
        selected_view_names = [v.view_name.strip().upper() for v in discovered_views if v.view_name]
        default_cube = _sanitize_cds_name(cube_name, "ZI_ANALYTICS_CUBE")
        default_query = _sanitize_cds_name(query_name, "ZC_ANALYTICS_Q")

        extra_context = ""
        if requirement_analysis:
            kpis = requirement_analysis.get("kpi_catalog_details") or []
            req_fields = [
                {
                    "name": rf.get("name"),
                    "classification": rf.get("classification") or rf.get("semantic_type"),
                    "calculation_approach": rf.get("calculation_approach") or "",
                }
                for rf in (requirement_analysis.get("required_fields") or [])[:50]
                if isinstance(rf, dict)
            ]
            extra_context = (
                f"\nExtracted Requirement Fields & Hints:\n{json.dumps(req_fields, ensure_ascii=False)}"
                + (f"\nKPI Catalog Details:\n{json.dumps(kpis, ensure_ascii=False)}" if kpis else "")
            )

        if fields_by_view_hints:
            extra_context += f"\nDiscovery Matched Fields By Selected View:\n{json.dumps(fields_by_view_hints, ensure_ascii=False)}"
        if join_hints and join_hints.strip():
            extra_context += f"\nDiscovery Suggested Join Path:\n{join_hints.strip()}"

        feedback_block = ""
        if user_feedback and user_feedback.strip():
            feedback_block = f"\nUser Refinement Feedback (MUST address carefully):\n{user_feedback.strip()}\n"
            if previous_plan:
                feedback_block += f"\nPrevious Plan JSON:\n{json.dumps(previous_plan, ensure_ascii=False)}\n"

        prompt = f"""You are a Principal SAP S/4HANA Analytics & ABAP CDS Architect targeting SAP S/4HANA {sap_release}.
Design a complete, Clean Core, production-ready 2-layer analytical CDS solution (Cube + Transient Analytical Query) strictly grounded in the real SAP CDS metadata supplied below.

CRITICAL RULES:
1. MANDATORY SOURCE VIEW COVERAGE: The user explicitly selected {len(selected_view_names)} CDS view(s): {', '.join(selected_view_names)}. You MUST include EVERY SINGLE ONE of these views in `source_views` using its exact name from metadata, assign its appropriate role (`PRIMARY`, `JOINED`, `ASSOCIATION_TARGET`, `MASTER_DATA`, or `TEXT`), and connect each secondary view via `joins` or `associations` (or clearly state in `rationale` if a view serves as a reference / separate grain branch instead of a flat join to avoid fan-out).
2. Use ONLY real view names and exact technical field names from the supplied metadata below. NEVER invent non-existent field names or views as verified source fields.
3. For multi-view integration, pick the best transactional header/item view as PRIMARY and define accurate JOINs or ASSOCIATIONS using exact ON conditions (prefer $projection.<Field> = _Alias.<Field> for associations). Avoid flattening to-many ([0..*]) associations into additive joins that cause measure fan-out — explain clearly when using an association or join and specify cardinality.
4. For every CURR field, include its exact currency_ref field; for every QUAN field, include its exact unit_ref field.
5. For every requested KPI / calculated measure (e.g., Gross Margin, Gross Margin %, Avg Invoice Value, Distinct Customer Count, YoY Growth %, YTD Revenue, Returns %):
   - Explicitly specify whether it belongs in the CUBE layer (ROW_LEVEL arithmetic) or QUERY layer (POST_AGGREGATION formula / #COUNT_DISTINCT / restricted measure).
   - Provide the exact business logic AND valid SAP S/4HANA {sap_release} ABAP CDS expression (e.g., `curr_to_decfloat_amount(...)`, `ratio_of(...)`, `case when ... then ... end`, `division(...)`, `#COUNT_DISTINCT`).
   - If a KPI genuinely requires a parameter (e.g., `P_CurrentYear`, `P_PreviousYear`, `P_ToPeriod`) or a field absent from the supplied views, declare it cleanly in `parameters` or note it transparently in `notes` / `assumptions` — NEVER block the plan or leave formulas vague.
6. Respect customer namespace (`Z*` / `Y*`, <= 30 chars). Use Cube name `{default_cube}` and Query name `{default_query}` unless a clearer domain name is requested.
7. Return valid JSON ONLY (no markdown fences, no commentary outside JSON).

Business Requirement:
\"\"\"{requirement_text.strip()}\"\"\"
{extra_context}
{feedback_block}
Real Discovered SAP CDS Metadata:
{json.dumps(compact_views, ensure_ascii=False)}

Return JSON strictly conforming to this schema:
{{
  "architecture_summary": "Concise executive summary of Cube grain, joins/associations, and Query design",
  "cube_name": "{default_cube}",
  "query_name": "{default_query}",
  "cube_grain": "e.g., Sales Order Item / Billing Document Item",
  "integration_strategy": "SINGLE_VIEW | JOIN | ASSOCIATION | COMPOSITE_UNION",
  "source_views": [
    {{
      "cds_view_name": "EXACT_NAME_FROM_METADATA",
      "alias": "_Alias",
      "role": "PRIMARY | JOINED | ASSOCIATION_TARGET | MASTER_DATA | TEXT",
      "parameters": [{{"name": "P_Param", "data_type": "abap.char(4)"}}],
      "rationale": "Why this view is included"
    }}
  ],
  "joins": [
    {{
      "left_view": "VIEW_A",
      "left_alias": "_A",
      "join_type": "LEFT OUTER JOIN | INNER JOIN",
      "right_view": "VIEW_B",
      "right_alias": "_B",
      "cardinality": "many to one | exact one | one to one",
      "on_condition": "_A.KeyField = _B.KeyField",
      "rationale": "Why safe from fan-out"
    }}
  ],
  "associations": [
    {{
      "name": "_AssocName",
      "source_view": "VIEW_A",
      "target_view": "VIEW_B",
      "cardinality": "0..1 | 1..1 | 0..*",
      "on_condition": "$projection.Field = _AssocName.Field",
      "expose": true,
      "language_filter": false,
      "rationale": "Purpose in Cube/Query"
    }}
  ],
  "dimensions": [
    {{
      "alias": "FieldName",
      "source_view": "EXACT_VIEW",
      "source_field": "EXACT_FIELD",
      "data_type": "CHAR | DATS | CUKY | UNIT | ...",
      "is_key": false,
      "role": "KEY | DIMENSION | TIME_DIMENSION | CURRENCY | UNIT | ATTRIBUTE",
      "label": "Human Label",
      "axis": "ROWS | FREE"
    }}
  ],
  "measures": [
    {{
      "alias": "NetAmount",
      "source_view": "EXACT_VIEW",
      "source_field": "EXACT_FIELD",
      "data_type": "CURR | QUAN | DEC",
      "aggregation": "#SUM | #MIN | #MAX | #NONE",
      "currency_ref": "TransactionCurrency or null",
      "unit_ref": "BillingQuantityUnit or null",
      "label": "Net Amount"
    }}
  ],
  "calculated_kpis": [
    {{
      "alias": "GrossMarginPct",
      "layer": "CUBE | QUERY",
      "label": "Gross Margin %",
      "business_logic": "((NetAmount - CostAmount) / NetAmount) * 100",
      "abap_cds_expression": "ratio_of( portion => curr_to_decfloat_amount( NetAmount ) - curr_to_decfloat_amount( CostAmount ), total => curr_to_decfloat_amount( NetAmount ) ) * 100",
      "operands": ["NetAmount", "CostAmount"],
      "parameters_used": [],
      "result_semantics": "PERCENTAGE | AMOUNT | QUANTITY | COUNT | RATIO",
      "currency_or_unit_ref": null,
      "status": "READY | NEEDS_PARAM_DEFAULT | NEEDS_SOURCE_FIELD"
    }}
  ],
  "parameters": [
    {{
      "name": "P_CurrentYear",
      "data_type": "abap.numc(4)",
      "default_value": "",
      "purpose": "Used for YTD / YoY KPI calculation"
    }}
  ],
  "filters": [
    {{
      "label": "Exclude Cancelled Invoices",
      "condition": "BillingDocumentIsCancelled = ''",
      "layer": "CUBE | QUERY"
    }}
  ],
  "notes": ["Implementation note or fan-out safeguard"],
  "assumptions": ["Explicit assumption when a requested field or parameter was adapted"]
}}
"""

        parsed, model_used = await self.gemini._call_gemini_json(
            operation="llm_analytical_plan",
            prompt=prompt,
            temperature=0.1,
            timeout_seconds=max(float(self.gemini.timeout), 60.0),
        )

        # Normalize names cleanly for ABAP CDS limits
        parsed["cube_name"] = _sanitize_cds_name(parsed.get("cube_name") or cube_name, default_cube)
        parsed["query_name"] = _sanitize_cds_name(parsed.get("query_name") or query_name, default_query)
        parsed["sap_release"] = sap_release
        parsed["model_used"] = model_used
        parsed.setdefault("source_views", [])
        parsed.setdefault("joins", [])
        parsed.setdefault("associations", [])
        parsed.setdefault("dimensions", [])
        parsed.setdefault("measures", [])
        parsed.setdefault("calculated_kpis", [])
        parsed.setdefault("parameters", [])
        parsed.setdefault("filters", [])
        parsed.setdefault("notes", [])
        parsed.setdefault("assumptions", [])

        # Transparently track EVERY view selected in Discovery vs what the LLM actually placed in source_views
        llm_source_names: List[str] = []
        seen_llm_upper: Set[str] = set()
        for sv in parsed["source_views"]:
            if not isinstance(sv, dict):
                continue
            sv_name = str(sv.get("cds_view_name") or "").strip().upper()
            if sv_name:
                sv["cds_view_name"] = sv_name
                sv["included_by_llm"] = True
                if sv_name not in seen_llm_upper:
                    seen_llm_upper.add(sv_name)
                    llm_source_names.append(sv_name)

        omitted_by_llm: List[str] = []
        for req_vn in selected_view_names:
            if req_vn not in seen_llm_upper:
                omitted_by_llm.append(req_vn)
                parsed["source_views"].append({
                    "cds_view_name": req_vn,
                    "alias": f"_{re.sub(r'[^A-Za-z0-9]', '', req_vn)[:16]}",
                    "role": "NOT_USED_BY_LLM",
                    "included_by_llm": False,
                    "parameters": [],
                    "rationale": "Selected in Discovery and sent to LLM with full metadata, but omitted from LLM's active Cube join/association plan. Use Refine Plan to ask the LLM to integrate it.",
                })
        if omitted_by_llm:
            parsed["notes"].append(
                f"Selected view(s) sent to LLM but not used in active Cube plan: {', '.join(omitted_by_llm)}."
            )

        parsed["selected_views_sent_to_llm"] = selected_view_names
        parsed["views_used_by_llm"] = llm_source_names
        parsed["views_omitted_by_llm"] = omitted_by_llm

        logger.info(
            "[LLMAnalyticalCDS] Generated plan via %s (cube=%s, query=%s, sent=%d, used=%d, omitted=%d, dims=%d, measures=%d, kpis=%d)",
            model_used,
            parsed["cube_name"],
            parsed["query_name"],
            len(selected_view_names),
            len(llm_source_names),
            len(omitted_by_llm),
            len(parsed["dimensions"]),
            len(parsed["measures"]),
            len(parsed["calculated_kpis"]),
        )
        return parsed

    async def generate_code(
        self,
        *,
        approved_plan: Dict[str, Any],
        discovered_views: List[CDSViewMetadata],
        sap_release: str = "2023",
        user_feedback: Optional[str] = None,
        validation_errors: Optional[List[str]] = None,
        current_cube_ddl: Optional[str] = None,
        current_query_ddl: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Generate syntactically accurate Cube + Analytical Query ABAP CDS DDL via Gemini LLM."""
        if not self.gemini.enabled:
            raise RuntimeError(
                "Gemini LLM is not configured. Set GEMINI_API_KEY in backend/.env to generate CDS code."
            )

        compact_views = _compact_metadata(discovered_views)
        cube_name = _sanitize_cds_name(approved_plan.get("cube_name"), "ZI_ANALYTICS_CUBE")
        query_name = _sanitize_cds_name(approved_plan.get("query_name"), "ZC_ANALYTICS_Q")

        refinement_block = ""
        if user_feedback or validation_errors:
            refinement_block = "\nFIX / REFINEMENT INSTRUCTIONS (MUST RESOLVE EVERY ITEM):\n"
            if user_feedback:
                refinement_block += f"- User feedback: {user_feedback.strip()}\n"
            if validation_errors:
                refinement_block += "- Previous validator errors:\n" + "\n".join(
                    f"  * {e}" for e in validation_errors
                ) + "\n"
            if current_cube_ddl:
                refinement_block += f"\nPrevious Cube DDL:\n{current_cube_ddl}\n"
            if current_query_ddl:
                refinement_block += f"\nPrevious Query DDL:\n{current_query_ddl}\n"

        prompt = f"""You are a Principal SAP ABAP CDS Developer writing PERFECT, ADT-activatable ABAP CDS DDL for SAP S/4HANA {sap_release} (Clean Core View Entities).
Generate BOTH:
1. Cube Layer: `{cube_name}`
2. Consumption Analytical Query Layer: `{query_name}` (MUST ONLY reference fields exposed by `{cube_name}` and bind all `{cube_name}` parameters; NEVER invent SalesOrder/Customer/Material/OrderQuantity if the Cube exposes BillingDocument/SoldToParty/Product/BillingQuantity).

STRICT SAP ABAP CDS {sap_release} SYNTAX RULES (ZERO VIOLATIONS):

CUBE LAYER (`{cube_name}`):
- Header annotations:
    @AccessControl.authorizationCheck: #CHECK
    @EndUserText.label: '<Concise Label>'
    @VDM.viewType: #COMPOSITE
    @Analytics.dataCategory: #CUBE
    @Metadata.ignorePropagatedAnnotations: true
    @ObjectModel.usageType: {{
      serviceQuality: #D,
      sizeCategory: #XL,
      dataClass: #MIXED
    }}
- Definition: `define view entity {cube_name}`
  - If parameters exist: `with parameters P_Name : abap.numc(4), ...` (exact ABAP CDS syntax, comma-separated, NO trailing comma)
  - `as select from <PRIMARY_VIEW> as _Primary`
  - ALL `left outer join` / `inner join` / `association [card] to <TARGET> as _Alias on ...` STRICTLY BEFORE the opening `{{`
  - Inside joins use exact aliases (`_Primary.Field = _Joined.Field`). Inside associations use `$projection.Field = _Assoc.Field` AND ensure `<Field>` is in the select list!
  - NEVER write `select *`. Every field must be explicitly listed.
  - At least ONE element MUST be marked `key `.
  - Every CURR field MUST carry `@Semantics.amount.currencyCode: '<CurrencyField>'` and `@Aggregation.default: #SUM` (or `#NONE`).
  - Every QUAN field MUST carry `@Semantics.quantity.unitOfMeasure: '<UnitField>'` and `@Aggregation.default: #SUM` (or `#NONE`).
  - Include every referenced Currency (`CUKY`) and Unit (`UNIT`) field in the select list!
  - Use `curr_to_decfloat_amount(...)` / `cast(... as abap.decfloat34)` / `case when ... then ... else ... end` for safe arithmetic.
  - If aggregate functions (`sum`, `max`, `min`, `count`) appear in Cube select list, include a complete `group by` clause after `}}`.
  - Expose associations at the bottom inside `{{ }}` without a trailing comma on the very last item before `}}`.
  - NO `@AbapCatalog.sqlViewName`. NO trailing comma before `}}`.

ANALYTICAL QUERY LAYER (`{query_name}`):
- Header annotations:
    @AccessControl.authorizationCheck: #CHECK
    @EndUserText.label: '<Concise Label>'
    @VDM.viewType: #CONSUMPTION
    @Metadata.ignorePropagatedAnnotations: true
- Definition:
    `define transient view entity {query_name}`
    `  [with parameters ...]`
    `  provider contract analytical_query`
    `  as projection on {cube_name}[( P_Param: $parameters.P_Param, ... )]`
- Put `@AnalyticsDetails.query.axis: #ROWS` on key/main dimensions, `#FREE` on slice dimensions, and `#COLUMNS` on measures/KPIs.
- Use modern inline formulas ONLY (NEVER classic `@AnalyticsDetails.query.formula`):
    @EndUserText.label: '...'
    @Aggregation.default: #FORMULA
    <expression using curr_to_decfloat_amount / ratio_of / arithmetic> as Alias
- For distinct counts (e.g., Distinct Customers / Distinct Invoices), use:
    @EndUserText.label: '...'
    @Aggregation.default: #COUNT_DISTINCT
    @AnalyticsDetails.exceptionAggregationSteps: [{{ exceptionAggregationBehavior: #COUNT_DISTINCT, exceptionAggregationElements: ['FieldName'] }}]
    1 as DistinctCountAlias
  (or valid `abap.int4` literal projection with exception aggregation supported in S/4HANA {sap_release}).
- Every field projected from `{cube_name}` MUST exist in `{cube_name}`'s select list!
- NO `@AbapCatalog.sqlViewName`. NO `@Analytics.dataCategory: #CUBE`. NO trailing comma before `}}`.

GROUNDING RULE:
- Use ONLY exact field names present in the supplied real CDS metadata below. Do NOT invent field names.
- Note: Do NOT add markdown code fences inside the JSON strings; use standard `\\n` newlines.
{refinement_block}
Approved Analytical Plan:
{json.dumps(approved_plan, ensure_ascii=False)}

Real Source CDS Metadata:
{json.dumps(compact_views, ensure_ascii=False)}

Return JSON strictly conforming to this schema:
{{
  "cube_cds_name": "{cube_name}",
  "cube_ddl_source": "@AccessControl.authorizationCheck: #CHECK\\n...",
  "query_cds_name": "{query_name}",
  "query_ddl_source": "@AccessControl.authorizationCheck: #CHECK\\n...",
  "explanation": "Short summary of joins, annotations, formulas, and parameter propagation applied."
}}
"""

        parsed, model_used = await self.gemini._call_gemini_json(
            operation="llm_analytical_code",
            prompt=prompt,
            temperature=0.0,
            timeout_seconds=max(float(self.gemini.timeout), 75.0),
        )

        out_cube_name = _sanitize_cds_name(parsed.get("cube_cds_name") or cube_name, cube_name)
        out_query_name = _sanitize_cds_name(parsed.get("query_cds_name") or query_name, query_name)
        cube_ddl = _strip_code_fences(str(parsed.get("cube_ddl_source") or ""))
        query_ddl = _strip_code_fences(str(parsed.get("query_ddl_source") or ""))

        validation = validate_abap_cds_pair(
            out_cube_name,
            cube_ddl,
            out_query_name,
            query_ddl,
            discovered_views,
            sap_release=sap_release,
        )

        logger.info(
            "[LLMAnalyticalCDS] Generated DDL via %s (cube=%s, query=%s, valid=%s, errors=%d)",
            model_used,
            out_cube_name,
            out_query_name,
            validation["valid"],
            len(validation["errors"]),
        )

        return {
            "model_used": model_used,
            "cube_cds_name": out_cube_name,
            "cube_ddl_source": cube_ddl,
            "query_cds_name": out_query_name,
            "query_ddl_source": query_ddl,
            "explanation": str(parsed.get("explanation") or ""),
            "syntax_validation": validation,
        }
