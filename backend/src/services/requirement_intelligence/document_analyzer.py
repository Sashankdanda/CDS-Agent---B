"""Document Structure & Independent Requirement Analyzer.

Adapted from ADLC ``orchestrator/document_analyzer.py`` for the standalone
Requirement Intelligence pipeline:
- Scoped strictly to plain-English requirement text and Excel (.xlsx) / CSV
  paragraph text (no PDF or DOCX ingestion)
- Clean DAG dependency: imports ``validate_semantic_noise`` from
  ``semantic_validator`` (eliminating ADLC's circular lazy import)
- Standalone logging (zero ``print`` statements)
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from src.services.requirement_intelligence.models import (
    DocumentSection,
    DocumentStructure,
    SemanticFieldCandidate,
)
from src.services.requirement_intelligence.semantic_validator import (
    validate_semantic_noise,
)

logger = logging.getLogger("sap_cds_platform.requirement_intelligence.document_analyzer")

SECTION_CLASSIFIERS: List[Tuple[str, str]] = [
    ("document_boilerplate", r"\b(document\s+(?:control|info(?:rmation)?|history|metadata|properties)|revision\s+history|version\s+history|change\s+(?:log|history)|conventions?\s+used|table\s+of\s+contents|sign[\s\-]*off|approvals?|distribution\s+list)\b"),
    ("out_of_scope", r"\b(out[\s\-]*of[\s\-]*scope|exclusions?|excluded|not\s+in\s+scope|non[\s\-]*goals?)\b"),
    ("optional_extensions", r"\b(optional|future\s+phase|phase\s*2|nice[\s\-]*to[\s\-]*have|enhancements?)\b"),
    ("external_dependencies", r"\b(external\s+dependenc|third[\s\-]*party|upstream\s+dependenc|prerequisites?)\b"),
    ("configuration_parameters", r"\b(config(?:uration)?\s+param|system\s+param|thresholds?|runtime\s+settings?|environment\s+variables?)\b"),
    ("architecture_instructions", r"\b(architecture|implementation\s+(?:plan|instructions?|guidelines?|notes?)|testing|uat|deployment|ci\s*/?\s*cd|performance\s+optimiz|non[\s\-]*functional)\b"),
    ("appendices", r"\b(appendix|appendices|glossary|references?|abbreviations?)\b"),
    ("implementation_notes", r"\b(cdc\s+note|change\s+data\s+capture\s+note|cdc\s+requirement|implementation\s+note|technical\s+note|etl\s+note|data\s+extraction\s+note|replication\s+note)\b"),
    ("technical_implementation", r"\b(technical\s+implementation|cdc\s+configuration|cdc\s+setup|primary\s+key\s+of\s+the\s+main|composite\s+key\s+of|view\s+key\s+to|trace\s+view\s+key)\b"),
    ("kpi_catalog", r"\b(kpi\s+catalog|kpi\s+definitions?|metrics?\s+catalog|measures?\s+catalog|key\s+performance\s+indicators?)\b"),
    ("field_mapping_table", r"\b(field\s+mapping|technical\s+mapping|sap\s+mapping|source[\s\-]*to[\s\-]*target|column\s+mapping|attribute\s+mapping)\b"),
    ("source_system_inventory", r"\b(source\s+system\s+inventor|source\s+systems?|data\s+sources?)\b"),
    ("sap_table_inventory", r"\b(sap\s+table\s+inventor|ddic\s+tables?|source\s+tables?|technical\s+tables?)\b"),
    ("cds_view_inventory", r"\b(cds\s+view\s+inventor|cds\s+views?|vdm\s+views?)\b"),
    ("data_model_definition", r"\b(data\s+model|semantic\s+model|star\s+schema|fact\s+and\s+dimension|entity\s+relationship)\b"),
    ("filters_and_drilldown", r"\b(filters?|drill[\s\-]*down|navigation|ranking|slicers?|prompts?)\b"),
    ("business_objectives", r"\b(business\s+objectives?|executive\s+summary|purpose|background|goals?)\b"),
    ("functional_scope", r"\b(in[\s\-]*scope|functional\s+scope|business\s+requirements?|scope\s+of\s+work|requirements?)\b"),
]

EXTERNAL_PLATFORMS = frozenset({
    "sap datasphere", "datasphere", "sap analytics cloud", "sac", "sap s/4hana", "s/4hana",
    "s4hana", "sap bw", "bw/4hana", "sap erp", "ecc", "snowflake", "power bi", "tableau",
    "bigquery", "azure synapse", "databricks", "adt", "odata", "hanacloud", "sap hana",
})

STATISTICAL_AGGREGATIONS = frozenset({
    "sum", "avg", "average", "count", "count distinct", "distinct count", "min", "max",
    "median", "stddev", "variance", "percentile", "weighted average", "aggregation",
})

NON_FIELD_ACTIVITIES = frozenset({
    "unit testing", "integration testing", "uat", "user acceptance testing", "deployment",
    "performance optimization", "query optimization", "index tuning", "data replication",
    "replication flow", "analytical model", "story creation", "dashboard layout",
    "security configuration", "role assignment", "authorization check", "transport request",
    "error handling", "logging", "monitoring", "documentation", "training",
})

KNOWN_SAP_TABLES = frozenset({
    "VBAK", "VBAP", "VBPA", "VBFA", "VBRK", "VBRP", "LIKP", "LIPS", "VTTK", "VTTP",
    "EKKO", "EKPO", "EKET", "EKBE", "EBAN", "EINA", "EINE", "LFA1", "LFB1", "LFM1",
    "ACDOCA", "BKPF", "BSEG", "SKA1", "SKAT", "CSKS", "CEPC", "COBK", "COEP", "FAGLFLEXT",
    "MATDOC", "MSEG", "MKPF", "MARD", "MARC", "MARA", "MAKT", "MBEW", "MVKE",
    "KNA1", "KNVV", "KNVP", "KNB1", "BUT000", "T001", "T001W", "TVKO", "TVKOT",
    "CKMLHD", "CKMLCR", "AFKO", "AFPO", "AUFK", "RESB", "CRHD", "PLKO",
    "QMEL", "QMFE", "QMAT", "QALS", "QAVE", "AFIH", "AFVC", "EQUI", "IFLOT",
})

_TOC_LINE_RE = re.compile(
    r"(?:\.{3,}\s*\d+\s*$|^\s*(?:\d+(?:\.\d+)*|[A-Z])?\s*[A-Za-z][A-Za-z0-9 &/\-(),:]{2,120}(?:\t+|\s{2,})\d{1,4}\s*$|^\s*\d{1,3}\s+(?:appendix|chapter|section)\b)",
    re.I,
)

_MAX_CELL_VALUE_LEN = 150


def _is_toc_line(line: str) -> bool:
    """Return True if a line looks like a Table of Contents entry rather than section prose."""
    stripped = (line or "").strip()
    if not stripped or len(stripped) > 220:
        return False
    return bool(_TOC_LINE_RE.search(stripped))


def classify_heading(line: str) -> Optional[str]:
    """Identify if a line is a section heading and classify its document role."""
    stripped = line.strip()
    if not stripped or "|" in stripped or len(stripped) > 110:
        return None
    if _is_toc_line(stripped):
        return None
    # Structured Excel key:value lines must NOT be treated as headings that drop following rows.
    if re.match(
        r"^(?:requirement(?:\s+id)?|source\s+system|system\s+to\s+get|kpi(?:\s+(?:metrics?|details?|conditions?|logic))?|dashboard\s+(?:count\s+)?pages?|story\s+pages?|sme(?:\s*/\s*owner)?|owner|filter\s+conditions?)\s*:\s*\S+",
        stripped,
        re.I,
    ):
        return None
    is_md_heading = stripped.startswith("#")
    is_numbered_heading = bool(re.match(r"^(?:appendix\s+[a-z0-9]+|\d+(?:\.\d+){0,2}[.)]?)\s+[A-Za-z]", stripped, re.I))
    is_colon_heading = stripped.endswith(":") and len(stripped.split()) <= 6
    if not (is_md_heading or is_numbered_heading or is_colon_heading):
        return None

    clean = re.sub(r"^[#\s\d.)\-:*]+", "", stripped).strip().lower()
    for sec_key, pat in SECTION_CLASSIFIERS:
        if re.search(pat, clean, re.I):
            return sec_key
    return "general"


def is_non_field_noise(label: str) -> Optional[str]:
    """Return rejection reason if text is noise (heading, sentence, platform, config, aggregation)."""
    raw = re.sub(r"\s+", " ", str(label or "")).strip()
    if not raw or len(raw) < 2:
        return "empty_or_too_short"
    if len(raw) > 85:
        return "complete_sentence_or_paragraph"

    low = raw.casefold().strip(" .,:;")
    if low in EXTERNAL_PLATFORMS:
        return "external_system_name"
    if low in STATISTICAL_AGGREGATIONS:
        return "statistical_aggregation_method"
    if low in NON_FIELD_ACTIVITIES:
        return "architecture_or_testing_activity"
    if re.match(r"^(?:section|chapter|appendix|table|figure)\s+[a-z0-9.]+", low) or re.match(r"^\d+(?:\.\d+)+\s+", raw):
        return "document_heading_or_section_number"
    if re.fullmatch(r"[ICEZP]_[A-Za-z0-9_]{3,40}", raw):
        return "bare_cds_view_name"
    if re.fullmatch(r"[A-Z][A-Z0-9_]{3,}", raw) and "_" in raw and raw.split("_")[0] not in {"Z", "Y"}:
        if any(k in raw for k in ("MAX_", "MIN_", "TIMEOUT", "INTERVAL", "LIMIT", "THRESHOLD", "PAGE_SIZE", "BATCH_", "TTL", "RETRY", "FLAG", "ENABLED", "MODE", "URL", "HOST", "PORT")):
            return "configuration_parameter"
    if "=" in raw and re.search(r"\b(timeout|interval|limit|max|min|batch|threshold|page_size|retention)\b", low):
        return "configuration_parameter"
    words = raw.split()
    if len(words) >= 8 or (raw.endswith(".") and len(words) >= 5):
        return "explanatory_sentence"
    if re.search(r"\b(?:shall\s+be|must\s+be|will\s+be|is\s+used\s+to|in\s+order\s+to|designed\s+to|this\s+document|the\s+system|the\s+report\s+should|ensure\s+that|responsible\s+for)\b", low):
        return "explanatory_sentence"

    return validate_semantic_noise(raw, raw)


def _parse_pipe_tables(lines: List[Tuple[int, str, str]]) -> List[Dict[str, Any]]:
    """Parse markdown/pipe-delimited tables preserving headers, rows, and section provenance."""
    tables: List[Dict[str, Any]] = []
    i = 0
    n = len(lines)
    while i < n:
        _, sec, text = lines[i]
        stripped = text.strip()
        if stripped.startswith("|") and stripped.endswith("|") and stripped.count("|") >= 2:
            raw_rows: List[Tuple[int, List[str]]] = []
            tbl_sec = sec
            while i < n and lines[i][2].strip().startswith("|"):
                cells = [c.strip() for c in lines[i][2].strip().strip("|").split("|")]
                if not all(re.fullmatch(r"[-:\s]+", c or "-") for c in cells):
                    raw_rows.append((lines[i][0], cells))
                i += 1
            if len(raw_rows) >= 2:
                headers = [re.sub(r"\s+", " ", h).strip() for h in raw_rows[0][1]]
                norm_headers = [h.casefold() for h in headers]
                rows = []
                for r_line, r_cells in raw_rows[1:]:
                    row_dict = {}
                    for col_idx, h in enumerate(headers):
                        key = h or f"col_{col_idx + 1}"
                        row_dict[key] = r_cells[col_idx].strip() if col_idx < len(r_cells) else ""
                    rows.append({"line": r_line, "cells": row_dict})

                h_joined = " | ".join(norm_headers)
                if any(k in h_joined for k in ("kpi", "formula", "numerator", "denominator", "measure", "metric")):
                    tbl_type = "KPI_CATALOG"
                elif (
                    any(k in h_joined for k in ("author", "reviewer", "approver", "revision", "prepared by"))
                    and any(k in h_joined for k in ("version", "date", "change", "description", "status"))
                ):
                    tbl_type = "DOC_CONTROL"
                elif any(k in h_joined for k in ("sap field", "technical field", "target field", "source field", "source column", "table.field", "cds element")):
                    tbl_type = "FIELD_MAPPING"
                elif any(k in h_joined for k in ("cds view", "vdm", "extraction", "sql view")):
                    tbl_type = "CDS_INVENTORY"
                elif any(k in h_joined for k in ("source system", "system name", "connection", "platform")):
                    tbl_type = "SOURCE_INVENTORY"
                elif any(k in h_joined for k in ("table name", "ddic table", "sap table")) and "field" not in h_joined:
                    tbl_type = "TABLE_INVENTORY"
                elif any(k in h_joined for k in ("parameter", "config", "setting", "default value", "threshold")):
                    tbl_type = "CONFIG_PARAMS"
                else:
                    tbl_type = "GENERIC_TABLE"

                tables.append({
                    "section": tbl_sec,
                    "table_type": tbl_type,
                    "headers": headers,
                    "rows": rows,
                })
        else:
            i += 1
    return tables


def _find_cell(row_cells: Dict[str, str], *patterns: str) -> str:
    """Return the first non-empty cell value matching a header pattern (length-guarded)."""
    for pat in patterns:
        for h, v in row_cells.items():
            if re.search(pat, h, re.I) and v.strip():
                val = v.strip()
                if len(val) > _MAX_CELL_VALUE_LEN:
                    return ""
                return val
    return ""


def _split_formula_parts(formula: str) -> Tuple[str, str]:
    """Extract numerator and denominator from division formulas like '(A - B) / C' or 'X / Y * 100'."""
    if not formula or "/" not in formula:
        return "", ""
    cleaned = re.sub(r"\*\s*100\b", "", formula).strip()
    parts = re.split(r"\s*/\s*", cleaned, maxsplit=1)
    if len(parts) == 2:
        return parts[0].strip("() "), parts[1].strip("() ")
    return "", ""


def analyze_document_structure(
    prompt: str,
    tabular_text: str = "",
    extra_sources: Optional[Dict[str, str]] = None,
) -> DocumentStructure:
    """Segment requirement text / Excel-generated paragraphs into typed sections and tables."""
    sources: List[Tuple[str, str]] = []
    if prompt and prompt.strip():
        sources.append(("Requirement Prompt", prompt))
    if tabular_text and tabular_text.strip():
        sources.append(("Tabular Requirements", tabular_text))
    for fname, content in (extra_sources or {}).items():
        if content and str(content).strip():
            sources.append((fname, str(content)))

    section_lines: Dict[str, List[str]] = {}
    tagged_lines: List[Tuple[int, str, str]] = []
    detected_sections: List[str] = []

    line_counter = 0
    for _, text in sources:
        current_sec = "functional_scope"
        in_toc_block = False
        raw_lines = text.splitlines()
        for idx, raw_line in enumerate(raw_lines):
            line_counter += 1
            stripped = raw_line.strip()
            if not stripped:
                continue
            hdr = classify_heading(stripped)
            if hdr == "document_boilerplate":
                current_sec = hdr
                in_toc_block = bool(re.search(r"\btable\s+of\s+contents\b|\bcontents\b", stripped, re.I))
                if hdr not in detected_sections:
                    detected_sections.append(hdr)
            elif hdr:
                if in_toc_block and not stripped.startswith("#"):
                    next_nonempty = next((ln.strip() for ln in raw_lines[idx + 1 :] if ln.strip()), "")
                    next_is_body = bool(
                        next_nonempty
                        and not _is_toc_line(next_nonempty)
                        and classify_heading(next_nonempty) is None
                    )
                    if next_is_body:
                        in_toc_block = False
                        current_sec = hdr
                        if hdr not in detected_sections:
                            detected_sections.append(hdr)
                else:
                    in_toc_block = False
                    current_sec = hdr
                    if hdr not in detected_sections:
                        detected_sections.append(hdr)
            section_lines.setdefault(current_sec, []).append(stripped)
            tagged_lines.append((line_counter, current_sec, raw_line))

    tables = _parse_pipe_tables(tagged_lines)

    out_of_scope_items: List[str] = []
    optional_items: List[str] = []
    external_deps: List[str] = []
    config_params: List[Dict[str, str]] = []

    for s_key, target_list in (
        ("out_of_scope", out_of_scope_items),
        ("optional_extensions", optional_items),
        ("external_dependencies", external_deps),
    ):
        for ln in section_lines.get(s_key, []):
            if classify_heading(ln) or ln.startswith("|"):
                continue
            cleaned = re.sub(r"^[-*•\d.)]+\s*", "", ln).strip()
            if cleaned and cleaned not in target_list:
                target_list.append(cleaned)

    for ln in section_lines.get("configuration_parameters", []):
        if classify_heading(ln) or ln.startswith("|"):
            continue
        cleaned = re.sub(r"^[-*•\d.)]+\s*", "", ln).strip()
        if cleaned:
            config_params.append({"parameter": cleaned, "source": "section"})

    explicit_kpis: List[Dict[str, Any]] = []
    explicit_field_mappings: List[Dict[str, Any]] = []
    explicit_sources: List[Dict[str, str]] = []
    explicit_cds_views: List[str] = []
    explicit_tables: List[str] = []

    for tbl in tables:
        sec = tbl["section"]
        if sec == "out_of_scope":
            for r in tbl["rows"]:
                val = " | ".join(v for v in r["cells"].values() if v)
                if val:
                    out_of_scope_items.append(val)
            continue

        ttype = tbl["table_type"]
        if ttype == "CONFIG_PARAMS" or sec == "configuration_parameters":
            for r in tbl["rows"]:
                pname = _find_cell(r["cells"], r"param|name|key|setting") or next((v for v in r["cells"].values() if v), "")
                pval = _find_cell(r["cells"], r"value|default|threshold|limit")
                if pname:
                    config_params.append({"parameter": pname, "value": pval, "source": "table"})
            continue

        if ttype == "KPI_CATALOG":
            for r in tbl["rows"]:
                c = r["cells"]
                kpi_id = _find_cell(c, r"^kpi\s*id$|^id$|^code$|#")
                bname = _find_cell(c, r"kpi\s*name|measure\s*name|metric\s*name|business\s*name|kpi|measure|metric")
                formula = _find_cell(c, r"formula|calculation|logic|expression|definition")
                num = _find_cell(c, r"numerator")
                den = _find_cell(c, r"denominator")
                if not num and not den and formula:
                    num, den = _split_formula_parts(formula)
                sap_flds = _find_cell(c, r"sap\s*field|source\s*field|technical\s*field|table\.field|fields?")
                grain = _find_cell(c, r"grain|level|granularity")
                agg = _find_cell(c, r"agg|aggregation")
                curr_unit = _find_cell(c, r"currency|unit|uom")
                scope_val = _find_cell(c, r"scope|status|phase")
                val_status = _find_cell(c, r"validat|verif")
                if bname and bname.strip().lower() not in {"tbd", "n/a", "na", "none", "-"}:
                    if re.search(r"out[\s\-]*of[\s\-]*scope|excluded", scope_val, re.I):
                        out_of_scope_items.append(f"{kpi_id} {bname}".strip())
                    else:
                        parsed_src_fields = [
                            f"{qm[0]}.{qm[1]}"
                            for qm in re.findall(r"\b([A-Z][A-Z0-9_]{2,15})\.([A-Z][A-Z0-9_]{1,29})\b", sap_flds.upper())
                        ]
                        for qf in parsed_src_fields:
                            tbl_tok = qf.split(".", 1)[0]
                            if tbl_tok not in explicit_tables:
                                explicit_tables.append(tbl_tok)
                        if not parsed_src_fields and sap_flds:
                            parsed_src_fields = [s.strip() for s in re.split(r"[,;/]+", sap_flds) if s.strip()]
                        explicit_kpis.append({
                            "kpi_id": kpi_id,
                            "name": bname,
                            "formula": formula,
                            "numerator": num,
                            "denominator": den,
                            "source_sap_fields": parsed_src_fields,
                            "data_grain": grain,
                            "aggregation": agg,
                            "currency_or_unit": curr_unit,
                            "scope": scope_val or ("Optional" if sec == "optional_extensions" else "In-Scope"),
                            "validation_status": val_status,
                            "evidence": f"KPI Catalog row (line {r['line']}): {bname}",
                        })

        elif ttype == "FIELD_MAPPING":
            for r in tbl["rows"]:
                c = r["cells"]
                bname = _find_cell(c, r"business\s*name|business\s*field|target\s*field|field\s*name|attribute|dimension|measure|column")
                sap_tbl = _find_cell(c, r"^sap\s*table$|^source\s*table$|^table$")
                sap_fld = _find_cell(c, r"sap\s*field|technical\s*field|source\s*field|source\s*column|table\.field")
                cds_v = _find_cell(c, r"cds\s*view|vdm\s*view|view\s*name")
                cds_el = _find_cell(c, r"cds\s*element|cds\s*field|element")
                role = _find_cell(c, r"type|class|role|category")
                agg = _find_cell(c, r"agg|aggregation")
                curr_unit = _find_cell(c, r"currency|unit|uom")
                formula = _find_cell(c, r"formula|transform|rule")
                val_status = _find_cell(c, r"validat|verif|status")

                if sap_tbl:
                    for t_tok in re.findall(r"\b([A-Z][A-Z0-9_]{2,15})\b", sap_tbl.upper()):
                        if t_tok not in explicit_tables:
                            explicit_tables.append(t_tok)
                if sap_fld:
                    for qm in re.findall(r"\b([A-Z][A-Z0-9_]{2,15})\.([A-Z][A-Z0-9_]{1,29})\b", sap_fld.upper()):
                        if qm[0] not in explicit_tables:
                            explicit_tables.append(qm[0])
                    if "." not in sap_fld and sap_tbl:
                        sap_fld = f"{sap_tbl.strip().upper()}.{sap_fld.strip().upper()}"
                if cds_v:
                    for cv in re.findall(r"\b([ICEZP]_[A-Za-z0-9_]{3,40})\b", cds_v):
                        if cv not in explicit_cds_views:
                            explicit_cds_views.append(cv)

                if bname and bname.strip().lower() not in {"tbd", "n/a", "na", "none", "-"}:
                    explicit_field_mappings.append({
                        "name": bname,
                        "sap_table": sap_tbl.upper(),
                        "sap_field": sap_fld,
                        "cds_view": cds_v,
                        "cds_element": cds_el,
                        "role": role,
                        "aggregation": agg,
                        "currency_or_unit": curr_unit,
                        "formula": formula,
                        "validation_status": val_status,
                        "evidence": f"Field Mapping table (line {r['line']}): {bname} -> {sap_fld or sap_tbl}",
                    })

        elif ttype in {"SOURCE_INVENTORY", "TABLE_INVENTORY", "CDS_INVENTORY"}:
            for r in tbl["rows"]:
                c = r["cells"]
                sys_name = _find_cell(c, r"source\s*system|system|platform")
                ent_name = _find_cell(c, r"entity|business\s*object|subject\s*area|domain")
                tbl_name = _find_cell(c, r"table|ddic")
                cds_name = _find_cell(c, r"cds|vdm|view")
                if sys_name or ent_name or tbl_name or cds_name:
                    explicit_sources.append({
                        "system": sys_name,
                        "entity": ent_name,
                        "table": tbl_name,
                        "cds_view": cds_name,
                        "evidence": f"Inventory table (line {r['line']})",
                    })
                for t_tok in re.findall(r"\b([A-Z][A-Z0-9_]{2,15})\b", tbl_name.upper()):
                    if t_tok in KNOWN_SAP_TABLES and t_tok not in explicit_tables:
                        explicit_tables.append(t_tok)
                for cv in re.findall(r"\b([ICEZP]_[A-Za-z0-9_]{3,40})\b", cds_name):
                    if cv not in explicit_cds_views:
                        explicit_cds_views.append(cv)

    # Structured block-style KPI definitions: "KPI-01: On-Time Delivery Rate"
    seen_kpi_sigs = {(k.get("kpi_id", "").casefold(), k.get("name", "").casefold()) for k in explicit_kpis}
    kpi_block_header = re.compile(r"^(?:#{1,4}\s*)?(?:(?P<kid>(?:KPI|METRIC)[-_ ]?\d{1,3})\s*[:\-]\s*(?P<kname>[^\n|]{3,80}))$", re.I)
    for idx_t, (ln_no, sec_tag, raw_ln) in enumerate(tagged_lines):
        if sec_tag in {"out_of_scope", "architecture_instructions", "appendices"}:
            continue
        km = kpi_block_header.match(raw_ln.strip())
        if km:
            kid = km.group("kid").strip()
            kname = km.group("kname").strip(" :.-")
            kformula, kgrain, kfields, kagg, kunit = "", "", "", "", ""
            for _, _, look_raw in tagged_lines[idx_t + 1 : idx_t + 10]:
                lstr = look_raw.strip()
                if not lstr or lstr.startswith("#") or kpi_block_header.match(lstr):
                    break
                if re.match(r"^(?:formula|calculation|logic)\s*:\s*(.+)$", lstr, re.I):
                    kformula = re.sub(r"^(?:formula|calculation|logic)\s*:\s*", "", lstr, flags=re.I).strip()
                elif re.match(r"^(?:grain|granularity|level)\s*:\s*(.+)$", lstr, re.I):
                    kgrain = re.sub(r"^(?:grain|granularity|level)\s*:\s*", "", lstr, flags=re.I).strip()
                elif re.match(r"^(?:sap\s*fields?|source\s*fields?|source|table\.field)\s*:\s*(.+)$", lstr, re.I):
                    kfields = re.sub(r"^(?:sap\s*fields?|source\s*fields?|source|table\.field)\s*:\s*", "", lstr, flags=re.I).strip()
                elif re.match(r"^(?:aggregation)\s*:\s*(.+)$", lstr, re.I):
                    kagg = re.sub(r"^(?:aggregation)\s*:\s*", "", lstr, flags=re.I).strip()
                elif re.match(r"^(?:currency|unit|currency\s*/\s*unit)\s*:\s*(.+)$", lstr, re.I):
                    kunit = re.sub(r"^(?:currency|unit|currency\s*/\s*unit)\s*:\s*", "", lstr, flags=re.I).strip()
            sig = (kid.casefold(), kname.casefold())
            if kname and sig not in seen_kpi_sigs:
                seen_kpi_sigs.add(sig)
                knum, kden = _split_formula_parts(kformula)
                k_src_list = [f"{m[0]}.{m[1]}" for m in re.findall(r"\b([A-Z][A-Z0-9_]{2,15})\.([A-Z][A-Z0-9_]{1,29})\b", kfields.upper())]
                explicit_kpis.append({
                    "kpi_id": kid,
                    "name": kname,
                    "formula": kformula,
                    "numerator": knum,
                    "denominator": kden,
                    "source_sap_fields": k_src_list if k_src_list else ([kfields] if kfields else []),
                    "data_grain": kgrain,
                    "aggregation": kagg,
                    "currency_or_unit": kunit,
                    "scope": "Optional" if sec_tag == "optional_extensions" else "In-Scope",
                    "validation_status": "",
                    "evidence": f"KPI Block (line {ln_no}): {kid} {kname}",
                })

    excluded_sections = {
        "document_boilerplate",
        "out_of_scope",
        "optional_extensions",
        "external_dependencies",
        "configuration_parameters",
        "architecture_instructions",
        "appendices",
        "implementation_notes",
        "technical_implementation",
    }
    doc_control_table_lines: set[int] = set()
    for tbl in tables:
        if tbl.get("table_type") == "DOC_CONTROL":
            for r in tbl.get("rows", []):
                if isinstance(r.get("line"), int):
                    doc_control_table_lines.add(r["line"])

    in_scope_lines: List[str] = []
    section_blocks: List[DocumentSection] = []
    cur_block_sec: Optional[str] = None
    cur_block_lines: List[str] = []

    def _flush_block() -> None:
        if cur_block_sec and cur_block_lines:
            text_block = "\n".join(cur_block_lines).strip()
            if text_block:
                section_blocks.append(DocumentSection(section_type=cur_block_sec, text=text_block))

    in_doc_control_pipe_block = False
    for ln_no, sec, raw_ln in tagged_lines:
        if sec in excluded_sections:
            in_doc_control_pipe_block = False
            continue
        stripped_ln = raw_ln.strip()
        if _is_toc_line(stripped_ln):
            in_doc_control_pipe_block = False
            continue
        if ln_no in doc_control_table_lines:
            in_doc_control_pipe_block = True
            continue
        if stripped_ln.startswith("|") and stripped_ln.endswith("|"):
            norm_pipe = stripped_ln.lower()
            cells = [c.strip() for c in stripped_ln.strip("|").split("|")]
            is_divider = all(re.fullmatch(r"[-:\s]+", c or "-") for c in cells)
            if (
                any(k in norm_pipe for k in ("author", "reviewer", "approver", "prepared by"))
                and any(k in norm_pipe for k in ("version", "date", "revision", "status"))
            ):
                in_doc_control_pipe_block = True
                continue
            if in_doc_control_pipe_block and is_divider:
                continue
        in_doc_control_pipe_block = False
        in_scope_lines.append(raw_ln)
        if cur_block_sec != sec:
            _flush_block()
            cur_block_sec = sec
            cur_block_lines = [raw_ln]
        else:
            cur_block_lines.append(raw_ln)
    _flush_block()

    in_scope_text = "\n".join(in_scope_lines)
    if in_scope_text and not detected_sections:
        detected_sections.append("functional_scope")

    logger.debug(
        "document_analyzer parsed %d chars in-scope across %d section(s), %d KPI(s), %d explicit mapping(s)",
        len(in_scope_text),
        len(detected_sections),
        len(explicit_kpis),
        len(explicit_field_mappings),
    )

    return DocumentStructure(
        detected_sections=detected_sections,
        in_scope_text=in_scope_text,
        section_blocks=section_blocks,
        explicit_kpis=explicit_kpis,
        explicit_field_mappings=explicit_field_mappings,
        explicit_sources=explicit_sources,
        explicit_cds_views=explicit_cds_views,
        explicit_tables=explicit_tables,
        out_of_scope=list(dict.fromkeys(out_of_scope_items)),
        optional_extensions=list(dict.fromkeys(optional_items)),
        external_dependencies=list(dict.fromkeys(external_deps)),
        configuration_parameters=config_params,
    )


def build_completeness_validation(
    *,
    doc_structure: DocumentStructure,
    domain: str,
    domains: List[str],
    entities: List[str],
    measures: List[SemanticFieldCandidate],
    dimensions: List[SemanticFieldCandidate],
    supporting_dimensions_count: int = 0,
    rejected_noise: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """Run completeness & grounding validation checks on analyzed requirements."""
    rejected_noise = rejected_noise or []
    explicit_kpis = doc_structure.explicit_kpis or []
    explicit_mappings = doc_structure.explicit_field_mappings or []

    extracted_measure_names = {re.sub(r"[^a-z0-9]", "", m.name.casefold()) for m in measures}
    missing_kpis = [
        k["name"] for k in explicit_kpis
        if re.sub(r"[^a-z0-9]", "", str(k.get("name") or "").casefold()) not in extracted_measure_names
    ]
    all_dim_names = {re.sub(r"[^a-z0-9]", "", d.name.casefold()) for d in dimensions}
    missing_mapping_fields = [
        fm["name"] for fm in explicit_mappings
        if re.sub(r"[^a-z0-9]", "", str(fm.get("name") or "").casefold()) not in (extracted_measure_names | all_dim_names)
    ]

    unresolved_mappings: List[Dict[str, str]] = []
    for item in measures + dimensions:
        if not item.suggested_sap_field:
            unresolved_mappings.append({
                "name": item.name,
                "type": item.classification or item.semantic_type,
                "sap_field": "Unmapped",
                "reason": item.validation_note or "Requires verification against SAP metadata catalog / target S/4HANA schema.",
            })

    missing_evidence = [item.name for item in (measures + dimensions) if not str(item.evidence or "").strip()]
    kpi_matched_count = max(0, len(explicit_kpis) - len(missing_kpis))

    checks = [
        {
            "check": "KPI Catalog Coverage",
            "status": "PASS" if not missing_kpis else "WARN",
            "detail": f"{kpi_matched_count}/{len(explicit_kpis)} catalog KPIs matched" if explicit_kpis else f"{len(measures)} analytical measures validated",
        },
        {
            "check": "Entity & Source Inventory",
            "status": "PASS" if entities else "WARN",
            "detail": f"{len(entities)} entities across {domain}",
        },
        {
            "check": "Field Mapping & SAP Grounding",
            "status": "PASS" if not missing_mapping_fields and not unresolved_mappings else "WARN",
            "detail": f"{len(unresolved_mappings)} unmapped item(s) require validation" if unresolved_mappings else "All extracted items have suggested mappings (pending metadata verification)",
        },
        {
            "check": "Semantic Noise Filtering",
            "status": "PASS",
            "detail": f"{len(rejected_noise)} invalid/non-field tokens excluded",
        },
        {
            "check": "Evidence Traceability",
            "status": "PASS" if not missing_evidence else "WARN",
            "detail": "All items carry source evidence" if not missing_evidence else f"{len(missing_evidence)} missing evidence",
        },
    ]

    return {
        "detected_sections": doc_structure.detected_sections,
        "kpi_catalog_total": len(explicit_kpis),
        "kpi_matched_count": kpi_matched_count,
        "kpi_catalog_missing": missing_kpis,
        "mapping_table_total": len(explicit_mappings),
        "mapping_table_missing": missing_mapping_fields,
        "entities_count": len(entities),
        "measures_count": len(measures),
        "dimensions_count": len(dimensions),
        "supporting_dimensions_count": supporting_dimensions_count,
        "rejected_noise_count": len(rejected_noise),
        "checks": checks,
        "domain_consistency": {
            "primary_domain": domain,
            "active_domains": domains,
            "is_specific_sap_domain": domain != "Core SAP S/4HANA Analytics",
        },
        "filtered_out_invalid_names": rejected_noise[:30],
        "missing_evidence": missing_evidence,
        "unresolved_mappings": unresolved_mappings,
        "out_of_scope": doc_structure.out_of_scope,
        "optional_extensions": doc_structure.optional_extensions,
        "external_dependencies": doc_structure.external_dependencies,
        "configuration_parameters": doc_structure.configuration_parameters,
    }
