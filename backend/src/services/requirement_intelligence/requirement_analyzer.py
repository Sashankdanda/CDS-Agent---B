"""Requirement Intelligence pipeline coordinator.

Orchestrates the standalone requirement-understanding workflow (zero ADLC
runtime dependencies, no Datasphere/SAC imports):

  Plain-English / Excel (.xlsx) / CSV rows
    -> excel_parser.format_row_as_paragraph (ADLC-equivalent paragraph text)
    -> document_analyzer (structural parsing, KPI catalogs, mapping tables)
    -> deterministic extraction (adapted from ADLC task_decomposer.analyze_rfp_content)
    -> sap_semantic_mapper (domain-isolated SAP technical suggestions & joins)
    -> dimension_extractor (9-category & supporting dimension analysis)
    -> semantic_validator (11-category cleaning, deduplication & coverage ledger)
    -> sap_metadata_validator (independent read-only SAP metadata gate)
    -> structured required_fields payload (backward-compatible with discovery)

Optional Gemini enrichment stays strictly inside ``src.services.gemini_service``
and is invoked only via ``analyze_async()`` when ``use_llm_enrichment=True`` and
deterministic extraction is empty or sparse. All LLM-proposed fields pass
through ``semantic_validator`` and ``sap_metadata_validator`` before output.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from src.services.requirement_intelligence.config import (
    RequirementIntelligenceConfig,
    get_ri_config,
)
from src.services.requirement_intelligence.dimension_extractor import extract_dimensions
from src.services.requirement_intelligence.document_analyzer import (
    analyze_document_structure,
    build_completeness_validation,
    is_non_field_noise,
)
from src.services.requirement_intelligence.excel_parser import (
    format_row_as_paragraph,
)
from src.services.requirement_intelligence.models import (
    DimensionAnalysis,
    DocumentSection,
    DocumentStructure,
    MetadataVerificationStatus,
    RequiredFieldPayload,
    RequirementAnalysisResult,
    RequirementInput,
    SemanticBlueprint,
    SemanticCategory,
    SemanticFieldCandidate,
    StageStatus,
)
from src.services.requirement_intelligence.sap_metadata_validator import (
    validate_candidates_against_metadata,
)
from src.services.requirement_intelligence.sap_semantic_mapper import (
    BUSINESS_CONCEPT_MAPPINGS,
    build_sap_technical_blueprint,
    canonicalize_analytical_requirement_name,
    classify_field_concept,
    map_classification_to_discovery_type,
    parse_source_system_entities,
    split_top_level,
)
from src.services.requirement_intelligence.semantic_validator import (
    is_known_sap_domain,
    validate_and_clean_semantics,
)

logger = logging.getLogger("sap_cds_platform.requirement_intelligence.requirement_analyzer")

_ENTITY_CANONICAL_ALIASES: Dict[str, str] = {
    "ekko": "Purchase Orders", "ekpo": "Purchase Orders", "eket": "Purchase Orders",
    "purchaseorder": "Purchase Orders", "purchaseorders": "Purchase Orders", "purchasing": "Purchase Orders",
    "ipurchaseorder": "Purchase Orders", "ipurchaseorderapi01": "Purchase Orders",
    "ipurchaseorderitemapi01": "Purchase Orders", "ipurchasingdocument": "Purchase Orders",
    "ekbe": "Purchasing History (GR/IR)", "purchasinghistory": "Purchasing History (GR/IR)",
    "eban": "Purchase Requisitions", "purchaserequisition": "Purchase Requisitions", "purchaserequisitions": "Purchase Requisitions",
    "lfa1": "Supplier Master", "lfb1": "Supplier Master", "lfm1": "Supplier Master",
    "supplier": "Supplier Master", "suppliers": "Supplier Master", "vendor": "Supplier Master",
    "suppliermaster": "Supplier Master", "vendormaster": "Supplier Master", "isupplier": "Supplier Master",
    "vbak": "Sales Orders", "vbap": "Sales Orders", "salesorder": "Sales Orders", "salesorders": "Sales Orders",
    "isalesorder": "Sales Orders", "isalesorderitem": "Sales Orders", "isalesdocument": "Sales Orders",
    "vbrk": "Billing Documents", "vbrp": "Billing Documents", "billingdocument": "Billing Documents",
    "billingdocuments": "Billing Documents", "ibillingdocument": "Billing Documents", "ibillingdocumentitem": "Billing Documents",
    "kna1": "Customer / Business Partner", "but000": "Customer / Business Partner", "knvv": "Customer / Business Partner",
    "customermaster": "Customer / Business Partner", "businesspartner": "Customer / Business Partner",
    "icustomer": "Customer / Business Partner", "ibusinesspartner": "Customer / Business Partner",
    "mara": "Product / Material", "makt": "Product / Material", "marc": "Product / Material",
    "material": "Product / Material", "product": "Product / Material", "materialmaster": "Product / Material",
    "iproduct": "Product / Material", "imaterial": "Product / Material",
    "acdoca": "Journal Entry / GL", "bkpf": "Journal Entry / GL", "bseg": "Journal Entry / GL", "ska1": "Journal Entry / GL",
    "journalentry": "Journal Entry / GL", "generalledger": "Journal Entry / GL", "ijournalentryitem": "Journal Entry / GL",
    "csks": "Cost & Profit Centers (CO)", "cepc": "Cost & Profit Centers (CO)", "cobk": "Cost & Profit Centers (CO)", "coep": "Cost & Profit Centers (CO)",
    "likp": "Delivery Documents", "lips": "Delivery Documents", "delivery": "Delivery Documents", "ideliverydocument": "Delivery Documents",
    "matdoc": "Inventory / Material Documents", "mseg": "Inventory / Material Documents", "mkpf": "Inventory / Material Documents",
    "mard": "Inventory / Material Documents", "mbew": "Inventory / Material Documents", "imaterialdocumentitem2": "Inventory / Material Documents",
    "qmel": "Quality Notifications & Lots (QM)", "qmfe": "Quality Notifications & Lots (QM)",
    "qals": "Quality Notifications & Lots (QM)", "qave": "Quality Notifications & Lots (QM)", "qmat": "Quality Notifications & Lots (QM)",
    "afko": "Production Orders (PP)", "afpo": "Production Orders (PP)", "aufk": "Production Orders (PP)", "resb": "Production Orders (PP)",
    "afih": "Plant Maintenance & Equipment (PM)", "afvc": "Plant Maintenance & Equipment (PM)",
    "equi": "Plant Maintenance & Equipment (PM)", "iflot": "Plant Maintenance & Equipment (PM)",
    "ckmlhd": "Material Ledger", "ckmlcr": "Material Ledger", "materialledger": "Material Ledger",
}

_STOP_WORDS = frozenset({
    "develop", "calculate", "using", "analyze", "analysis", "tracking", "track",
    "model", "fact", "dimension", "dimensions", "measure", "measures", "kpi", "kpis",
    "from", "between", "where", "which", "with", "that", "this", "these", "those",
    "requirement", "requirements", "objective", "in-scope", "out-of-scope", "the", "and",
    "efficiency", "performance", "report", "dashboard", "analytics", "overview", "summary",
    "attribute", "attributes", "field", "fields", "property", "properties", "indicator", "indicators",
})

_TABLE_REGEX = re.compile(
    r"\b(VBAK|VBAP|VBPA|VBFA|EKKO|EKPO|EKBE|EKET|EBAN|EINA|EINE|LFA1|LFB1|LFM1|KNA1|KNVV|KNVP|BUT000|"
    r"MARA|MAKT|MARC|MARD|MBEW|MATDOC|MSEG|MKPF|ACDOCA|BKPF|BSEG|SKA1|SKAT|CSKS|CEPC|COBK|COEP|"
    r"LIKP|LIPS|VBRK|VBRP|T001|TVKO|TVKOT|CKMLHD|CKMLCR|QMEL|QMFE|QMAT|QALS|QAVE|"
    r"AFKO|AFPO|AUFK|RESB|CRHD|PLKO|AFIH|AFVC|EQUI|IFLOT)\b",
    re.IGNORECASE,
)

_MULTIWORD_CONCEPTS: Tuple[str, ...] = (
    r"Sales\s+Order\s+Item", r"Sales\s+Order", r"Purchase\s+Order\s+Item", r"Purchase\s+Order",
    r"Sold[- ]to\s+Party", r"Ship[- ]to\s+Party", r"Bill[- ]to\s+Party",
    r"Company\s+Code\s+Currency", r"Company\s+Code", r"Cost\s+Center", r"Profit\s+Center",
    r"Posting\s+Date", r"Creation\s+Date", r"Delivery\s+Date", r"PO\s+Creation\s+Date",
    r"Final\s+Delivery\s+Date", r"Transaction\s+Currency", r"Document\s+Currency",
    r"Fiscal\s+Year", r"GL\s+Account", r"General\s+Ledger\s+Account",
    r"Accounting\s+Document", r"Journal\s+Entry", r"Storage\s+Location",
    r"Billing\s+Document\s+Item", r"Billing\s+Document", r"Supplier\s+Invoice",
    r"Order\s+Quantity", r"Net\s+Amount", r"Net\s+Price\s+Amount", r"Net\s+Price",
    r"Net\s+Order\s+Value", r"Total\s+Amount", r"Gross\s+Amount", r"Gross\s+Sales",
    r"Gross\s+Margin", r"Sales\s+Volume", r"Order\s+Intake", r"Tax\s+Amount",
    r"Debit\s+Amount", r"Credit\s+Amount", r"Average\s+Processing\s+Time",
    r"Processing\s+Time", r"Avg\s+Invoice\s+Value", r"Average\s+Invoice\s+Value",
    r"Number\s+of\s+Invoices", r"Invoice\s+Count", r"Billing\s+Date",
    r"Total\s+Purchase\s+Orders", r"Completed\s+Purchase\s+Orders", r"Delayed\s+Purchase\s+Orders",
    r"Purchasing\s+Organization", r"Purchasing\s+Group", r"Sales\s+Organization",
    r"Distribution\s+Channel", r"Business\s+Partner",
)
_MULTIWORD_PATTERN = re.compile(r"\b(" + "|".join(_MULTIWORD_CONCEPTS) + r")\b", re.IGNORECASE)

_SAP_TOKENS_REGEX = re.compile(
    r"\b(Revenue|NetPriceAmount|OrderQuantity|NetPrice|NetAmount|TotalAmount|UnitPrice|TaxAmount|Currency|"
    r"GrossAmount|GrossMargin|SalesVolume|OrderIntake|Quantity|SalesOrderItem|SalesOrder|"
    r"PurchaseOrderItem|PurchaseOrder|Material|Supplier|Customer|SoldToParty|ShipToParty|Payer|"
    r"CompanyCode|CompanyCodeCurrency|FiscalYear|GLAccount|LedgerGLLineItem|AccountingDocument|"
    r"PostingDate|CreationDate|DeliveryDate|POCreationDate|FinalDeliveryDate|DebitAmount|CreditAmount|"
    r"AmountInCompanyCodeCurrency|TransactionCurrency|DocumentCurrency|CostCenter|ProfitCenter|"
    r"Plant|StorageLocation|Product|BillingDocument|BillingDocumentItem|SupplierInvoice|JournalEntry|"
    r"ProcessingTime|AverageProcessingTime|TotalPurchaseOrders|CompletedPurchaseOrders|DelayedPurchaseOrders|"
    r"EBELN|EBELP|LIFNR|BUKRS|WERKS|LGORT|MATNR|MENGE|MEINS|NETPR|PEINH|NETWR|BEDAT|AEDAT|EINDT|"
    r"VBELN|POSNR|KUNNR|VKORG|VTWEG|SPART|WAERK|BELNR|GJAHR|BUDAT|BLDAT|WAERS|DMBTR|WRBTR|SHKZG|FKIMG|HSL)\b",
    re.IGNORECASE,
)


def _technical_field_name(label: str) -> str:
    value = re.sub(r"\s+", " ", str(label or "")).strip()
    if not value:
        return ""
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", value):
        return value
    acronyms = {"gl": "GL", "id": "ID", "uom": "UOM", "bp": "BP", "po": "PO", "yoy": "YoY"}
    tokens = re.findall(r"[A-Za-z0-9]+", value)
    return "".join(acronyms.get(t.casefold(), t[:1].upper() + t[1:]) for t in tokens)


def _score_domains(text_lower: str, user_domains: List[str], prompt_text: str) -> Tuple[str, List[str]]:
    domain_scores = {
        "Sourcing & Procurement (MM-PUR)": len(re.findall(r"\b(purchas|purchase order|\bpo\b|procure|vendor|supplier|ekko|ekpo|ekbe|eket|rfq|requisition|eban|lfa1)\b", text_lower)),
        "Sales & Distribution (SD)": len(re.findall(r"\b(sale|sales|sales order|vbak|vbap|customer|sold-to|kna1|kunnr|billing|invoice|vbrk|vbrp|likp|lips)\b", text_lower)),
        "Financial Accounting (FI)": len(re.findall(r"\b(finance|financial|general ledger|\bgl\b|ledger|acdoca|bkpf|bseg|ska1|journal|fiscal|balance|receivable|payable|cogs|gross margin|outstanding\s+ar|\bar\b|aging|open\s*(?:/|and)?\s*cleared|cleared\s+items|open\s+items)\b", text_lower)),
        "Controlling & Cost Management (CO)": len(re.findall(r"\b(cost center|profit center|internal order|controlling|csks|cepc|cobk|coep|variance analysis|overhead|ckmlhd|ckmlcr)\b", text_lower)),
        "Quality Management (QM)": len(re.findall(r"\b(quality|inspection lot|usage decision|defect|quality notification|qmel|qmfe|qals|qave|qmat|complaint)\b", text_lower)),
        "Production Planning (PP)": len(re.findall(r"\b(production order|manufacturing|work center|routing|bom|bill of materials|afko|afpo|aufk|resb|crhd|plko|mrp)\b", text_lower)),
        "Plant Maintenance (PM)": len(re.findall(r"\b(plant maintenance|maintenance order|equipment|functional location|breakdown|afih|afvc|equi|iflot)\b", text_lower)),
        "Inventory & Warehouse (MM-IM / LE)": len(re.findall(r"\b(deliver|shipment|likp|lips|stock|inventory|warehouse|logistics|matdoc|mseg|mkpf|mard|mbew|material document)\b", text_lower)),
        "Master Data Governance (SAP MDG)": len(re.findall(r"\b(business partner|\bbp\b|material master|mara|makt|customer master|supplier master|material ledger)\b", text_lower)),
    }
    inferred_primary = max(domain_scores, key=lambda d: domain_scores[d])
    if domain_scores[inferred_primary] == 0:
        inferred_primary = "Core SAP S/4HANA Analytics"
    active_domains = [d for d, score in sorted(domain_scores.items(), key=lambda x: x[1], reverse=True) if score > 0]

    if user_domains:
        cleaned = [d.strip() for d in user_domains if d and d.strip()]
        if cleaned:
            return cleaned[0], cleaned

    selected_match = re.search(r"Business Domains?:\s*([^\n]+)", prompt_text or "", re.IGNORECASE)
    if selected_match:
        inline_domains = [item.strip() for item in selected_match.group(1).split(",") if item.strip()]
        if inline_domains:
            return inline_domains[0], inline_domains

    return inferred_primary, (active_domains if active_domains else [inferred_primary])


def _extract_unit(
    text: str,
    *,
    user_domains: List[str],
    source_requirement_id: Optional[str] = None,
    req_number: Optional[str] = None,
    source_sheet: Optional[str] = None,
    source_row_number: Optional[int] = None,
) -> Dict[str, Any]:
    """Run ADLC-equivalent deterministic extraction on one requirement text/paragraph."""
    doc_structure = analyze_document_structure(prompt=text)
    raw_analysis_text = doc_structure.in_scope_text or text
    # Strip SME / Owner metadata lines strictly BEFORE any field, KPI, or formula extraction
    # so job titles / owner names (e.g., "Sales Controller", "OTC SME") NEVER enter measures.
    sme_values: List[str] = []
    filtered_lines: List[str] = []
    for _ln in raw_analysis_text.splitlines():
        _sme_m = re.match(r"^\s*(?:sme(?:\s*/\s*owner)?|subject\s+matter\s+expert|owner)\s*:\s*(.+?)\s*$", _ln, re.I)
        if _sme_m:
            _val = _sme_m.group(1).strip()
            if _val:
                sme_values.append(_val)
            continue
        filtered_lines.append(_ln)
    analysis_text = "\n".join(filtered_lines)
    text_lower = analysis_text.lower()

    # 1. Explicit CDS views
    detected_views: List[str] = list(doc_structure.explicit_cds_views or [])
    for vm in re.findall(r"\b([ICZE][A-Za-z0-9_]{3,39})\b", analysis_text):
        if any(vm.startswith(p) for p in ("I_", "C_", "Z", "Y", "E_")) and "_" in vm:
            if vm not in detected_views:
                detected_views.append(vm)

    # 2. SAP DDIC tables
    table_matches = [t.upper() for t in _TABLE_REGEX.findall(analysis_text)]
    detected_tables: List[str] = list(dict.fromkeys(list(doc_structure.explicit_tables or []) + table_matches))

    # 3. Domain scoring
    primary_domain, domains = _score_domains(text_lower, user_domains, text)
    has_po = bool(re.search(r"\b(purchase order|purchasing|\bpo\b|procure|vendor|supplier|ekko|ekpo|ekbe|eket|eban|lfa1)\b", text_lower))

    # 4. Canonical entity consolidation
    entity_registry: Dict[str, Dict[str, Any]] = {}

    def _register_entity(raw_name: str, tables: Optional[List[str]] = None, cds_views_list: Optional[List[str]] = None) -> None:
        clean_e = re.sub(r"\s*\([^)]*\)\s*", " ", str(raw_name or "")).strip(" ,;|")
        if not clean_e or len(clean_e) < 2:
            return
        compact_e = re.sub(r"[^a-z0-9]", "", clean_e.casefold())
        if is_non_field_noise(clean_e) and not _ENTITY_CANONICAL_ALIASES.get(compact_e):
            return
        canonical = _ENTITY_CANONICAL_ALIASES.get(compact_e)
        if not canonical:
            for k_alias, c_val in _ENTITY_CANONICAL_ALIASES.items():
                if len(k_alias) >= 5 and k_alias in compact_e:
                    canonical = c_val
                    break
        if not canonical:
            canonical = clean_e

        c_key = re.sub(r"[^a-z0-9]", "", canonical.casefold())
        rec = entity_registry.setdefault(c_key, {"name": canonical, "sap_tables": [], "cds_views": [], "aliases": []})
        if clean_e not in rec["aliases"]:
            rec["aliases"].append(clean_e)
        for tb in (tables or []):
            for t_tok in re.findall(r"\b([A-Z][A-Z0-9_]{2,15})\b", str(tb).upper()):
                if t_tok not in rec["sap_tables"]:
                    rec["sap_tables"].append(t_tok)
        for cv in (cds_views_list or []):
            for c_tok in re.findall(r"\b([ICEZP]_[A-Za-z0-9_]{3,40})\b", str(cv)):
                if c_tok not in rec["cds_views"]:
                    rec["cds_views"].append(c_tok)

    for se in doc_structure.explicit_sources or []:
        t_list = [se["table"]] if se.get("table") else []
        c_list = [se["cds_view"]] if se.get("cds_view") else []
        if se.get("entity"):
            _register_entity(se["entity"], tables=t_list, cds_views_list=c_list)
        elif t_list:
            _register_entity(t_list[0], tables=t_list, cds_views_list=c_list)
        elif c_list:
            _register_entity(c_list[0], tables=t_list, cds_views_list=c_list)

    for dt in detected_tables:
        _register_entity(dt, tables=[dt])
    for dv in detected_views:
        _register_entity(dv, cds_views_list=[dv])

    if re.search(r"\b(purchase order|purchasing|\bpo\b|ekko|ekpo)\b", text_lower):
        _register_entity("Purchase Orders")
    if re.search(r"\b(purchasing history|goods receipt|invoice receipt|ekbe)\b", text_lower):
        _register_entity("Purchasing History (GR/IR)")
    if re.search(r"\b(purchase requisition|eban)\b", text_lower):
        _register_entity("Purchase Requisitions")
    if re.search(r"\b(supplier|vendor|lfa1)\b", text_lower):
        _register_entity("Supplier Master")
    if re.search(r"\b(sales order|sales orders|vbak|vbap|customer order|order intake)\b", text_lower):
        _register_entity("Sales Orders")
    if (re.search(r"\b(customer|sold-to|kna1|but000)\b", text_lower) and not has_po) or re.search(r"\b(sold-to|kna1|but000)\b", text_lower):
        _register_entity("Customer / Business Partner")
    if re.search(r"\b(material|product|mara|makt)\b", text_lower):
        _register_entity("Product / Material")
    if (re.search(r"\b(invoice|billing|vbrk|vbrp)\b", text_lower) and not has_po) or re.search(r"\b(billing|vbrk|vbrp)\b", text_lower):
        _register_entity("Billing Documents")
    if re.search(r"\b(journal|acdoca|accounting doc|bkpf|bseg)\b", text_lower):
        _register_entity("Journal Entry / GL")
    if re.search(r"\b(delivery|likp|lips)\b", text_lower):
        _register_entity("Delivery Documents")
    if re.search(r"\b(material document|inventory|matdoc|mseg|mkpf|mbew)\b", text_lower):
        _register_entity("Inventory / Material Documents")
    if re.search(r"\b(inspection lot|quality notification|qmel|qals|qave)\b", text_lower):
        _register_entity("Quality Notifications & Lots (QM)")
    if re.search(r"\b(production order|afko|afpo|aufk)\b", text_lower):
        _register_entity("Production Orders (PP)")
    if re.search(r"\b(maintenance order|equipment|afih|equi|iflot)\b", text_lower):
        _register_entity("Plant Maintenance & Equipment (PM)")
    if re.search(r"\bmaterial\s+ledger\b|ckml", text_lower):
        _register_entity("Material Ledger")

    # 5. Structured field extraction across ADLC channels
    extracted: Dict[str, SemanticFieldCandidate] = {}
    rejected_noise: List[Dict[str, str]] = []
    doc_lines = analysis_text.splitlines()
    dashboard_pages = ""
    kpi_conditions_raw: List[str] = []
    aging_intervals_found: List[str] = []

    def _split_condition_items(rhs: str) -> List[str]:
        """Split a business condition RHS on commas, slashes, and 'and' without breaking prose elsewhere."""
        cleaned_rhs = str(rhs or "").strip(" .;")
        if not cleaned_rhs:
            return []
        parts = re.split(r"\s*(?:,|/|\band\b)\s*", cleaned_rhs, flags=re.IGNORECASE)
        return [p.strip(" .;:()") for p in parts if p and p.strip(" .;:()")]

    def _add_field(
        raw_label: str,
        declared_type: str = "",
        evidence: str = "",
        extra: Optional[Dict[str, Any]] = None,
        origin: str = "deterministic",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        clean = re.sub(r"^\s*(?:[-*•]+|\d+(?:\.\d+)*[.)]?)\s*", "", str(raw_label or "")).strip()
        clean = clean.strip(" :.,;\"'|`\t\r\n")
        if not clean or len(clean) < 2:
            return
        is_explicit_doc = bool(extra and (extra.get("kpi_id") or extra.get("sap_field") or extra.get("formula")))
        hard_cap = 120 if is_explicit_doc else 90
        if len(clean) > hard_cap:
            rejected_noise.append({"label": clean[:80] + "…", "reason": "field_name_too_long", "evidence": evidence or clean[:60]})
            return
        if not is_explicit_doc:
            noise_reason = is_non_field_noise(clean)
            if noise_reason:
                rejected_noise.append({"label": clean, "reason": noise_reason, "evidence": evidence or clean})
                return

        extra_dict = dict(extra or {})
        paren_sap_m = re.search(r"\s*\(([^()]+)\)\s*$", clean)
        if paren_sap_m:
            inner_sap = paren_sap_m.group(1).strip()
            clean = clean[: paren_sap_m.start()].strip()
            qm = re.findall(r"\b([A-Z][A-Z0-9_]{2,15})\.([A-Z][A-Z0-9_]{1,29})\b", inner_sap.upper())
            if qm:
                extra_dict.setdefault("sap_table", " / ".join(dict.fromkeys(p[0] for p in qm)))
                extra_dict.setdefault("sap_field", ", ".join(f"{p[0]}.{p[1]}" for p in qm))
        if not clean or len(clean) < 2 or clean.casefold() in _STOP_WORDS:
            return

        tech = _technical_field_name(clean)
        if not tech or len(tech) < 2 or tech.casefold() in _STOP_WORDS:
            return

        classification = classify_field_concept(clean, declared_type)
        if classification in {"Filter", "Analytical Requirement", "Ranking Requirement", "Drill-Down Requirement"}:
            tech = canonicalize_analytical_requirement_name(tech)
        if classification in {"Measure", "Calculated Measure"}:
            sem_type = "MEASURE"
        elif classification in {"Dimension", "Time Dimension"}:
            sem_type = "DIMENSION"
        else:
            sem_type = "REQUIREMENT"

        base_key = tech.casefold()
        if extra_dict.get("kpi_id") or extra_dict.get("formula") or extra_dict.get("data_grain"):
            f_sig = re.sub(r"\s+", "", str(extra_dict.get("formula") or "").casefold())
            g_sig = re.sub(r"[^a-z0-9]", "", str(extra_dict.get("data_grain") or "").casefold())
            k_sig = re.sub(r"[^a-z0-9]", "", str(extra_dict.get("kpi_id") or "").casefold())
            key = f"{base_key}||{k_sig}||{f_sig}||{g_sig}"
        else:
            key = base_key

        cand_meta = dict(metadata or {})
        req_ids = [source_requirement_id] if source_requirement_id else []
        cand = SemanticFieldCandidate(
            name=tech,
            concept=clean,
            semantic_type=sem_type,
            classification=classification,
            suggested_sap_table=extra_dict.get("sap_table") or None,
            suggested_sap_field=extra_dict.get("sap_field") or None,
            suggested_cds_view=extra_dict.get("cds_view") or None,
            suggested_cds_field=extra_dict.get("cds_field") or None,
            aggregation=extra_dict.get("aggregation") or None,
            currency_or_unit=extra_dict.get("currency_or_unit") or None,
            formula=extra_dict.get("formula") or None,
            numerator=extra_dict.get("numerator") or None,
            denominator=extra_dict.get("denominator") or None,
            data_grain=extra_dict.get("data_grain") or None,
            kpi_id=extra_dict.get("kpi_id") or None,
            scope=str(extra_dict.get("scope") or "In-Scope"),
            source_sap_fields=list(extra_dict.get("source_sap_fields") or []),
            variants=list(dict.fromkeys([tech, clean])),
            origin="document_explicit" if is_explicit_doc else origin,
            evidence=evidence or clean,
            source_requirement_id=source_requirement_id,
            source_requirement_ids=req_ids,
            req_number=req_number,
            source_sheet=source_sheet,
            source_row_number=source_row_number,
            metadata=cand_meta,
            verification_status=MetadataVerificationStatus.REQUIRES_VALIDATION,
        )

        if key in extracted:
            prev = extracted[key]
            merged_variants = list(dict.fromkeys(prev.variants + cand.variants))
            prev.variants = merged_variants
            if cand.formula and not prev.formula:
                prev.formula = cand.formula
            if cand.suggested_sap_field and not prev.suggested_sap_field:
                prev.suggested_sap_field = cand.suggested_sap_field
            if cand.suggested_sap_table and not prev.suggested_sap_table:
                prev.suggested_sap_table = cand.suggested_sap_table
            if cand.origin == "document_explicit":
                prev.origin = "document_explicit"
            if cand.metadata:
                merged_meta = dict(prev.metadata or {})
                for mk, mv in cand.metadata.items():
                    if isinstance(mv, list):
                        prev_l = list(merged_meta.get(mk) or []) if isinstance(merged_meta.get(mk), list) else []
                        merged_meta[mk] = list(dict.fromkeys(prev_l + mv))
                    elif mk not in merged_meta or merged_meta[mk] in (None, "", []):
                        merged_meta[mk] = mv
                prev.metadata = merged_meta
        else:
            extracted[key] = cand

    # 5.0 Explicit KPI catalogs & field mapping tables
    for ek in doc_structure.explicit_kpis or []:
        _add_field(
            ek.get("name", ""),
            declared_type="MEASURE",
            evidence=ek.get("evidence") or ek.get("name", ""),
            extra={
                "kpi_id": ek.get("kpi_id", ""),
                "formula": ek.get("formula", ""),
                "numerator": ek.get("numerator", ""),
                "denominator": ek.get("denominator", ""),
                "data_grain": ek.get("data_grain", ""),
                "source_sap_fields": ek.get("source_sap_fields") or [],
                "aggregation": ek.get("aggregation", ""),
                "currency_or_unit": ek.get("currency_or_unit", ""),
                "scope": ek.get("scope", "In-Scope"),
            },
        )
    for em in doc_structure.explicit_field_mappings or []:
        role_hint = str(em.get("role") or "").upper()
        decl_t = "MEASURE" if ("MEASURE" in role_hint or "KPI" in role_hint) else ("DIMENSION" if role_hint else "")
        _add_field(
            em.get("name", ""),
            declared_type=decl_t,
            evidence=em.get("evidence") or em.get("name", ""),
            extra={
                "sap_table": em.get("sap_table", ""),
                "sap_field": em.get("sap_field", ""),
                "cds_view": em.get("cds_view", ""),
                "cds_field": em.get("cds_element", ""),
                "aggregation": em.get("aggregation", ""),
                "currency_or_unit": em.get("currency_or_unit", ""),
                "formula": em.get("formula", ""),
            },
        )

    # A. Multiline heading blocks
    section_heading_rx = re.compile(
        r"(?im)^\s*(?:\d+[.)]\s*)?(?P<label>(?:the\s+)?(?:required|requested|target)\s+(?:data\s+)?fields?(?:\s+(?:to\s+include|include|are))?|key\s+performance\s+indicators?|kpis?|analytical\s+measures?|metrics?|measures?|target\s+fields?|dimensions?|analytical\s+dimensions?|attributes?|fields?)\b[^\n:]*:?\s*$"
    )
    for idx, line in enumerate(doc_lines):
        m = section_heading_rx.match(line)
        if m:
            lbl = m.group("label").lower()
            dec_type = "MEASURE" if any(w in lbl for w in ("kpi", "measure", "metric", "indicator", "performance")) else ("DIMENSION" if any(w in lbl for w in ("dimension", "attribute")) else "")
            for nxt in doc_lines[idx + 1 : idx + 35]:
                nxt_str = nxt.strip()
                if not nxt_str:
                    continue
                if "|" in nxt_str or section_heading_rx.match(nxt_str) or re.match(r"^\d+[.)]\s+[A-Z]", nxt_str):
                    break
                bullet_m = re.match(r"^[-*•\d.)]\s*(.+)$", nxt_str)
                if bullet_m:
                    _add_field(bullet_m.group(1), declared_type=dec_type, evidence=line[:60])
                elif "," in nxt_str or ";" in nxt_str:
                    for itm in re.split(r"[,;]", nxt_str):
                        _add_field(itm, declared_type=dec_type, evidence=line[:60])

    # B. Prose lists
    for pat in (
        r"\b(?:the\s+)?(?:required|requested|target|output|in-scope|selected)\s+(?:data\s+)?(?:fields?|objects?|attributes?|columns?|kpis?|measures?|dimensions?)\s*(?:to\s+include)?\s*(?:include|are|consist\s+of|are\s+as\s+follows|namely|such\s+as)\s*:?\s*([^.\n\r;|]+)",
        r"(?im)^\s*(?:the\s+)?(?:required|requested|target|output|in-scope|selected)\s+(?:data\s+)?(?:fields?|objects?|attributes?|columns?|kpis?|measures?|dimensions?)\s*:\s*([^.\n\r;|]+)",
    ):
        for m in re.finditer(pat, analysis_text, re.IGNORECASE):
            chunk = m.group(1).strip()
            for item in re.split(r"\s*(?:,|;|\band\b)\s*", chunk, flags=re.IGNORECASE):
                _add_field(item, evidence=m.group(0)[:80])

    # C. Multi-word SAP concepts
    for m in _MULTIWORD_PATTERN.finditer(analysis_text):
        pre = analysis_text[max(0, m.start() - 20) : m.start()]
        if re.search(r"\b[a-z]{3,}\s+$", pre) and not re.search(r"\b(?:by|per|for|and|or|the|with|from|to|of|in|on|include|are|track|filter)\s+$", pre, re.I):
            continue
        _add_field(m.group(1), evidence="SAP Concept Recognition")

    # D. Inline KPI phrases (strip trailing dimensional clauses like "by Company Code")
    for pat in (
        r"\b(?:using\s+(?:the\s+)?(?:kpis?|metrics?|measures?)|kpis?\s*(?:to\s+track|are|include|:|such\s+as))\s*:?\s*([^.\n;|]{1,300})",
        r"(?im)^[ \t]*(?:key\s+performance\s+indicators?|kpis?|analytical\s+measures?|metrics?|measures?)[ \t]*(?:\([^)\n]{0,40}\))?[ \t]*:[ \t]*([^\n;|]{1,300})$",
    ):
        for m in re.finditer(pat, analysis_text, re.IGNORECASE):
            for item in re.split(r"(?:\n|\s*[,;|]\s*|\band\b\s*)", m.group(1)):
                cleaned_item = re.split(
                    r"\s+(?:by|per|for|across|grouped\s+by|broken\s+down\s+by)\s+",
                    item.strip(),
                    maxsplit=1,
                    flags=re.IGNORECASE,
                )[0].strip()
                if cleaned_item:
                    _add_field(cleaned_item, declared_type="MEASURE", evidence=m.group(0)[:80])

    # D3. Action-verb lists of known SAP business concepts (e.g. "Track Revenue, Gross Margin, and Period for ...")
    # Restricted to BUSINESS_CONCEPT_MAPPINGS keys to avoid false positives on generic prose.
    for m in re.finditer(
        r"\b(?:track|analyze|analyse|monitor|report(?:\s+on)?|calculate)\s+([^.\n;|]{2,220}?)(?=\s+(?:for|by|across|from|in|with|using)\b|[.\n;|]|$)",
        analysis_text,
        re.IGNORECASE,
    ):
        for item in re.split(r"\s*(?:,|;|\band\b)\s*", m.group(1), flags=re.IGNORECASE):
            cand_label = item.strip(" :.,;()[]")
            compact_cand = re.sub(r"[^a-z0-9]", "", cand_label.casefold())
            if compact_cand in BUSINESS_CONCEPT_MAPPINGS:
                _add_field(cand_label, evidence=m.group(0)[:80])

    # D2. Structured Key: Value lines (matching ADLC Excel-to-paragraph format!)
    for line in doc_lines:
        line_clean = line.strip()
        if "|" in line_clean:
            continue
        if re.match(r"^(?:source\s+system|system\s+to\s+get|system)\s*:\s*(.+)$", line_clean, re.I):
            sys_val = re.sub(r"^(?:source\s+system|system\s+to\s+get|system)\s*:\s*", "", line_clean, flags=re.I).strip()
            if sys_val:
                src_entities, src_tables = parse_source_system_entities(sys_val)
                for st in src_tables:
                    if st not in detected_tables:
                        detected_tables.append(st)
                    _register_entity(st, tables=[st])
                for se in src_entities:
                    if not is_non_field_noise(se):
                        _register_entity(se)
        elif re.match(r"^(?:kpi|kpi\s+details|kpi\s+metrics)\s*:\s*(.+)$", line_clean, re.I):
            kpi_val = re.sub(r"^(?:kpi|kpi\s+details|kpi\s+metrics)\s*:\s*", "", line_clean, flags=re.I).strip()
            for k in split_top_level(kpi_val):
                _add_field(k.strip(), declared_type="MEASURE", evidence="Structured KPI metrics")
        elif re.match(r"^(?:kpi\s+conditions?|kpi\s+logic|filter\s+conditions?)\s*:\s*(.+)$", line_clean, re.I):
            cond_val = re.sub(r"^(?:kpi\s+conditions?|kpi\s+logic|filter\s+conditions?)\s*:\s*", "", line_clean, flags=re.I).strip()
            if cond_val:
                kpi_conditions_raw.append(cond_val)
            # Split independent condition clauses on ';' / '|' BEFORE touching commas inside aging intervals.
            for raw_clause in split_top_level(cond_val, separators=";|"):
                clause = raw_clause.strip()
                if not clause:
                    continue

                # D4: Aging bucket intervals (e.g., "Aging buckets 0-30,31-60,61-90,90+ days")
                aging_m = re.search(
                    r"\baging\s+buckets?\s+((?:\d+\s*[-–]\s*\d+\s*,\s*)+\d+\s*\+?(?:\s*days?)?)",
                    clause,
                    re.I,
                )
                if aging_m:
                    raw_intervals = aging_m.group(1).strip()
                    has_days = bool(re.search(r"\bdays?\b", raw_intervals, re.I))
                    intervals: List[str] = []
                    for iv in raw_intervals.split(","):
                        iv_clean = re.sub(r"\s+", " ", iv.strip())
                        if iv_clean:
                            intervals.append(iv_clean)
                    if intervals:
                        aging_intervals_found.extend(iv for iv in intervals if iv not in aging_intervals_found)
                        _add_field(
                            "Aging Buckets",
                            declared_type="DIMENSION",
                            evidence="Structured KPI condition",
                            metadata={"aging_intervals": intervals, "original_text": clause},
                        )
                        if has_days:
                            _add_field(
                                "Days",
                                declared_type="TIME_DIMENSION",
                                evidence="Structured KPI condition",
                                metadata={"original_text": clause, "aging_intervals": intervals},
                            )
                    continue

                # D2: Segment/slice/group breakdowns (e.g., "segment by region/channel/customer group")
                seg_m = re.match(r"^(?:segment|slice|group|break\s*down)\s+by\s+(.+)$", clause, re.I)
                if seg_m:
                    for dim_tok in _split_condition_items(seg_m.group(1)):
                        _add_field(
                            dim_tok,
                            declared_type="DIMENSION",
                            evidence="Structured KPI condition",
                            metadata={"original_text": clause},
                        )
                    continue

                # D3: Context-aware filter lists (e.g., "filter by company code, plant, vendor, category and period")
                flt_m = re.match(r"^filter\s+by\s+(.+)$", clause, re.I)
                if flt_m:
                    dim_toks = _split_condition_items(flt_m.group(1))
                    dim_techs = [_technical_field_name(d) for d in dim_toks]
                    if re.fullmatch(r"customer\s+and\s+company\s+code", flt_m.group(1).strip(" .;"), re.I):
                        filter_label = "FilterByCustomerAndCompanyCode"
                    elif any(t.casefold() == "companycode" for t in dim_techs):
                        filter_label = "FilterByCompanyCode"
                    elif len(dim_techs) == 1:
                        filter_label = f"FilterBy{dim_techs[0]}"
                    else:
                        filter_label = clause
                    _add_field(
                        filter_label,
                        declared_type="FILTER",
                        evidence="Structured KPI condition",
                        metadata={
                            "original_text": clause,
                            "requirement_type": "Filter",
                            "filter_details": {"condition": clause, "dimensions": dim_techs},
                            "related_dimensions": dim_techs,
                        },
                    )
                    for dim_tok in dim_toks:
                        _add_field(
                            dim_tok,
                            declared_type="DIMENSION",
                            evidence="Structured KPI condition",
                            metadata={"original_text": clause},
                        )
                    continue

                # D4: Monitor open/cleared items -> keep analytical req AND OpenClearedStatus dimension
                if re.search(r"\bmonitor\s+open\s*/\s*cleared\s+items?\b", clause, re.I):
                    _add_field(
                        "MonitorOpenClearedItems",
                        declared_type="",
                        evidence="Structured KPI condition",
                        metadata={
                            "original_text": clause,
                            "requirement_type": "Monitoring Requirement",
                            "related_dimensions": ["OpenClearedStatus"],
                        },
                    )
                    _add_field(
                        "OpenClearedStatus",
                        declared_type="DIMENSION",
                        evidence="Structured KPI condition",
                        metadata={"original_text": clause},
                    )
                    continue

                # D7: Current vs prior period comparison -> canonical CurrentVsPriorPeriod (never YoYGrowth)
                if re.search(r"\b(?:compare\s+)?current\s+(?:vs\.?|versus)\s+prior\s+periods?\b", clause, re.I):
                    _add_field(
                        "CurrentVsPriorPeriod",
                        declared_type="",
                        evidence="Structured KPI condition",
                        metadata={
                            "original_text": clause,
                            "requirement_type": "Period Comparison",
                            "comparison_details": {
                                "comparison_type": "current_vs_prior_period",
                                "base_kpi": None,
                                "original_text": clause,
                            },
                        },
                    )
                    continue

                # D1: Active customers only scope filter
                if re.search(r"\b(?:analyze|analyse|include|show)\s+active\s+customers?\s+only\b", clause, re.I):
                    _add_field(
                        clause,
                        declared_type="FILTER",
                        evidence="Structured KPI condition",
                        metadata={
                            "original_text": clause,
                            "requirement_type": "Filter",
                            "filter_details": {"condition": clause, "scope": "active_customers_only"},
                            "related_dimensions": ["Customer"],
                        },
                    )
                    continue

                # Drill-down or general condition fallback
                for c_item in split_top_level(clause):
                    _add_field(
                        c_item.strip(),
                        declared_type="",
                        evidence="Structured KPI condition",
                        metadata={"original_text": c_item.strip()},
                    )
        elif re.match(r"^(?:dashboard\s+pages?|dashboard\s+count\s+pages?|story\s+pages?)\s*:\s*(.+)$", line_clean, re.I):
            pages_val = re.sub(r"^(?:dashboard\s+pages?|dashboard\s+count\s+pages?|story\s+pages?)\s*:\s*", "", line_clean, flags=re.I).strip()
            if pages_val:
                dashboard_pages = pages_val

    # E / E2. Calculation & YoY formula lines
    non_empty_lines = [ln.strip() for ln in doc_lines if ln.strip() and "|" not in ln]
    formula_line_rx = re.compile(r"(?:÷|/|×|\*|%[\s\-]*(?:change|growth|variance)|\b(?:divided\s+by|vs\.?\s+(?:the\s+)?(?:previous|prior|last)\s+year|year[- ]over[- ]year|yoy)\b)", re.I)
    for idx_ln, cur_ln in enumerate(non_empty_lines):
        if len(cur_ln) > 220 or not formula_line_rx.search(cur_ln):
            continue
        if re.match(r"^(?:sme|owner|subject\s+matter\s+expert|requirement(?:\s+id)?|source\s+system|system\s+to\s+get|dashboard\s+(?:count\s+)?pages?|story\s+pages?)\b", cur_ln, re.I):
            continue
        inline_kpi_m = re.match(r"^([A-Za-z][A-Za-z0-9\s/%&-]{2,55}?)\s*[:=]\s*(.+)$", cur_ln)
        if inline_kpi_m and not re.match(r"^(?:formula|calculation|logic|kpi|note|source|requirement|dashboard|sme)\b", inline_kpi_m.group(1), re.I):
            _add_field(inline_kpi_m.group(1).strip(), declared_type="MEASURE", evidence=cur_ln[:100], extra={"formula": inline_kpi_m.group(2).strip()})
        elif idx_ln > 0:
            prev_ln = non_empty_lines[idx_ln - 1].strip(" :.-")
            if 3 <= len(prev_ln) <= 65 and len(prev_ln.split()) <= 8 and not re.search(r"[.;!?÷/×*=:]", prev_ln) and not is_non_field_noise(prev_ln):
                _add_field(prev_ln, declared_type="MEASURE", evidence=f"{prev_ln}: {cur_ln[:80]}", extra={"formula": cur_ln})

        is_condition_line = bool(re.match(r"^(?:kpi\s+conditions?|kpi\s+logic|filter\s+conditions?)\s*:", cur_ln, re.I))
        has_explicit_math = bool(re.search(r"(?:÷|×|\*|%|\bdivided\s+by\b|=)", cur_ln, re.I))
        div_m = None
        if not (is_condition_line and not has_explicit_math):
            div_m = re.search(r"([A-Za-z][A-Za-z0-9\s]{2,40}?)\s*(?:÷|/|\bdivided\s+by\b)\s*([A-Za-z][A-Za-z0-9\s]{2,40}?)(?=[.,;\n]|$|\bwith\b|\bvs\b)", cur_ln, re.I)
        if div_m and not re.search(r"\b(?:open\s*/\s*cleared|sme\s*/\s*owner|yes\s*/\s*no|and\s*/\s*or|segment\s+by|filter\s+by)\b", div_m.group(0), re.I):
            num_p, den_p = div_m.group(1).strip(), div_m.group(2).strip()
            if len(num_p.split()) <= 5 and not is_non_field_noise(num_p):
                _add_field(num_p, declared_type="MEASURE", evidence=cur_ln[:80])
            if len(den_p.split()) <= 5 and not is_non_field_noise(den_p):
                _add_field(den_p, declared_type="MEASURE", evidence=cur_ln[:80])

        if re.search(r"(?:%\s*change\s+(?:vs\.?|versus|over)\s+(?:the\s+)?(?:previous|prior|last)\s+year|\byear[- ]over[- ]year\b|\byoy\b)", cur_ln, re.I):
            if "yoygrowth" in extracted:
                existing_yoy = extracted["yoygrowth"]
                if not existing_yoy.formula:
                    existing_yoy.formula = "% change vs previous year"
                if "YoY Growth" not in existing_yoy.variants:
                    existing_yoy.variants.append("YoY Growth")
            else:
                _add_field("YoYGrowth", declared_type="MEASURE", evidence=cur_ln[:80], extra={"formula": "% change vs previous year"})

    # F. Inline dimensions
    for m in re.finditer(r"(?im)^[ \t]*(?:analytical\s+dimensions?|dimensions?|attributes?|by\s+dimensions?)[ \t]*:[ \t]*([^\n;|]{1,300})$", analysis_text):
        for item in re.split(r"(?:\n|\s*[,;|]\s*|\band\b\s*)", m.group(1)):
            if item.strip():
                _add_field(item.strip(), declared_type="DIMENSION", evidence=m.group(0)[:80])

    # H. Known SAP CamelCase & DDIC technical tokens
    for tok in _SAP_TOKENS_REGEX.findall(analysis_text):
        _add_field(tok, evidence="In-Scope Technical Field Match")

    if any(k in extracted for k in ("transactioncurrency", "companycodecurrency", "documentcurrency")):
        extracted.pop("currency", None)

    # I. Ensure primary entity key is present when domain-grounded
    if has_po and "purchaseorder" not in extracted and any(t in {"EKKO", "EKPO", "EBAN", "EKBE"} for t in detected_tables):
        _add_field("PurchaseOrder", declared_type="DIMENSION", evidence="Primary Purchase Order key")
    elif re.search(r"\b(sales\s+order|vbak|vbap|customer\s+order)\b", text_lower) and "salesorder" not in extracted:
        _add_field("SalesOrder", declared_type="DIMENSION", evidence="Primary Sales Order key")

    entity_inventory = list(entity_registry.values())
    entities = [rec["name"] for rec in entity_inventory] or [f"{primary_domain} Entities"]

    return {
        "doc_structure": doc_structure,
        "domain": primary_domain,
        "domains": domains,
        "entities": entities,
        "entity_inventory": entity_inventory,
        "detected_tables": detected_tables,
        "detected_views": detected_views,
        "extracted_fields": list(extracted.values()),
        "dashboard_pages": dashboard_pages,
        "kpi_conditions": "; ".join(kpi_conditions_raw),
        "aging_intervals": aging_intervals_found,
        "sme": "; ".join(dict.fromkeys(sme_values)),
        "rejected_noise": rejected_noise,
    }


def _merge_doc_structures(structures: List[DocumentStructure]) -> DocumentStructure:
    if not structures:
        return DocumentStructure()
    if len(structures) == 1:
        return structures[0]

    detected_sections: List[str] = []
    in_scope_parts: List[str] = []
    blocks: List[DocumentSection] = []
    explicit_kpis: List[Dict[str, Any]] = []
    explicit_mappings: List[Dict[str, Any]] = []
    explicit_sources: List[Dict[str, str]] = []
    explicit_views: List[str] = []
    explicit_tables: List[str] = []
    out_of_scope: List[str] = []
    optional_ext: List[str] = []
    external_deps: List[str] = []
    config_params: List[Dict[str, str]] = []

    for st in structures:
        for s in st.detected_sections:
            if s not in detected_sections:
                detected_sections.append(s)
        if st.in_scope_text:
            in_scope_parts.append(st.in_scope_text)
        blocks.extend(st.section_blocks)
        explicit_kpis.extend(st.explicit_kpis)
        explicit_mappings.extend(st.explicit_field_mappings)
        explicit_sources.extend(st.explicit_sources)
        for v in st.explicit_cds_views:
            if v not in explicit_views:
                explicit_views.append(v)
        for t in st.explicit_tables:
            if t not in explicit_tables:
                explicit_tables.append(t)
        for o in st.out_of_scope:
            if o not in out_of_scope:
                out_of_scope.append(o)
        for op in st.optional_extensions:
            if op not in optional_ext:
                optional_ext.append(op)
        for ed in st.external_dependencies:
            if ed not in external_deps:
                external_deps.append(ed)
        config_params.extend(st.configuration_parameters)

    return DocumentStructure(
        detected_sections=detected_sections,
        in_scope_text="\n\n".join(in_scope_parts),
        section_blocks=blocks,
        explicit_kpis=explicit_kpis,
        explicit_field_mappings=explicit_mappings,
        explicit_sources=explicit_sources,
        explicit_cds_views=explicit_views,
        explicit_tables=explicit_tables,
        out_of_scope=out_of_scope,
        optional_extensions=optional_ext,
        external_dependencies=external_deps,
        configuration_parameters=config_params,
    )


def _merge_dimension_analyses(analyses: List[DimensionAnalysis]) -> DimensionAnalysis:
    biz_by_key: Dict[str, Any] = {}
    supp_by_key: Dict[str, Any] = {}
    m2d_seen: set[str] = set()
    m2d_list: List[Dict[str, Any]] = []
    for da in analyses:
        for d in da.business_dimensions:
            biz_by_key.setdefault(d.name.casefold(), d)
        for sd in da.supporting_dimensions:
            supp_by_key.setdefault(sd.name.casefold(), sd)
        for m in da.measure_to_dimension_map:
            key = str(m.get("measure") or "").casefold()
            if key and key not in m2d_seen:
                m2d_seen.add(key)
                m2d_list.append(m)
    return DimensionAnalysis(
        business_dimensions=list(biz_by_key.values()),
        supporting_dimensions=list(supp_by_key.values()),
        measure_to_dimension_map=m2d_list,
    )


class RequirementAnalyzer:
    """Orchestrator for the standalone Slice 2 Requirement Intelligence pipeline."""

    def __init__(self, config: Optional[RequirementIntelligenceConfig] = None) -> None:
        self.config = config or get_ri_config()

    def _run_pipeline(
        self,
        req_input: RequirementInput,
        *,
        llm_candidates: Optional[List[SemanticFieldCandidate]] = None,
        llm_used: bool = False,
        extra_warnings: Optional[List[str]] = None,
    ) -> RequirementAnalysisResult:
        stages: List[StageStatus] = []
        warnings: List[str] = list(extra_warnings or [])

        if not self.config.is_supported_release:
            warnings.append(
                f"Configured SAP_S4HANA_RELEASE '{self.config.s4hana_release}' is outside "
                "the primary tested releases (2023, 2025)."
            )

        # Build independent units so unrelated Excel rows never merge together.
        units: List[Dict[str, Any]] = []
        if req_input.requirement and req_input.requirement.strip():
            units.append({
                "text": req_input.requirement.strip(),
                "source_requirement_id": None,
                "req_number": None,
                "source_sheet": None,
                "source_row_number": None,
            })
        if req_input.tabular_rows:
            for row in req_input.tabular_rows:
                para = format_row_as_paragraph(row)
                if para["text"]:
                    units.append({
                        "text": para["text"],
                        "source_requirement_id": para["source_requirement_id"],
                        "req_number": para["req_number"] or None,
                        "source_sheet": para["source_sheet"],
                        "source_row_number": para["source_row_number"],
                    })

        if not units:
            units.append({
                "text": "",
                "source_requirement_id": None,
                "req_number": None,
                "source_sheet": None,
                "source_row_number": None,
            })

        # Stage 1 & 2: Per-unit document parsing + deterministic extraction + semantic mapping
        unit_docs: List[DocumentStructure] = []
        unit_blueprints: List[SemanticBlueprint] = []
        unit_dim_analyses: List[DimensionAnalysis] = []
        requirement_results: List[Dict[str, Any]] = []

        all_entities: List[str] = []
        entity_inv_by_key: Dict[str, Dict[str, Any]] = {}
        all_tables: List[str] = []
        all_views: List[str] = []
        all_rejected_noise: List[Dict[str, str]] = []
        all_measure_candidates: List[SemanticFieldCandidate] = []
        all_dim_candidates: List[SemanticFieldCandidate] = []
        all_analytical_reqs: List[SemanticFieldCandidate] = []
        dashboard_pages_list: List[str] = []
        detected_domains: List[str] = []

        for unit in units:
            # On multi-row Excel/CSV workbooks, infer each row's domain independently so a
            # single default UI filter (e.g., ["Sales"]) never forces Procurement/Finance into Sales.
            per_unit_user_domains = [] if len(units) > 1 else req_input.business_domains
            ext = _extract_unit(
                unit["text"],
                user_domains=per_unit_user_domains,
                source_requirement_id=unit["source_requirement_id"],
                req_number=unit["req_number"],
                source_sheet=unit["source_sheet"],
                source_row_number=unit["source_row_number"],
            )
            unit_docs.append(ext["doc_structure"])
            all_rejected_noise.extend(ext["rejected_noise"])
            if ext["dashboard_pages"] and ext["dashboard_pages"] not in dashboard_pages_list:
                dashboard_pages_list.append(ext["dashboard_pages"])
            for dom in ext["domains"]:
                if dom not in detected_domains:
                    detected_domains.append(dom)
            for ent in ext["entities"]:
                if ent not in all_entities:
                    all_entities.append(ent)
            for inv in ext["entity_inventory"]:
                k = re.sub(r"[^a-z0-9]", "", inv["name"].casefold())
                if k not in entity_inv_by_key:
                    entity_inv_by_key[k] = {
                        "name": inv["name"],
                        "sap_tables": list(inv["sap_tables"]),
                        "cds_views": list(inv["cds_views"]),
                        "aliases": list(inv["aliases"]),
                    }
                else:
                    for t in inv["sap_tables"]:
                        if t not in entity_inv_by_key[k]["sap_tables"]:
                            entity_inv_by_key[k]["sap_tables"].append(t)
                    for v in inv["cds_views"]:
                        if v not in entity_inv_by_key[k]["cds_views"]:
                            entity_inv_by_key[k]["cds_views"].append(v)
                    for a in inv["aliases"]:
                        if a not in entity_inv_by_key[k]["aliases"]:
                            entity_inv_by_key[k]["aliases"].append(a)
            for tbl in ext["detected_tables"]:
                if tbl not in all_tables:
                    all_tables.append(tbl)
            for vw in ext["detected_views"]:
                if vw not in all_views:
                    all_views.append(vw)

            unit_fields = list(ext["extracted_fields"])
            if llm_candidates and len(units) == 1:
                unit_fields.extend(llm_candidates)

            bp = build_sap_technical_blueprint(
                entities=ext["entities"],
                detected_tables=ext["detected_tables"],
                extracted_fields=unit_fields,
                explicit_kpis=ext["doc_structure"].explicit_kpis,
                explicit_field_mappings=ext["doc_structure"].explicit_field_mappings,
                domain=ext["domain"],
                domains=ext["domains"],
            )
            unit_blueprints.append(bp)
            for tbl in bp.detected_tables:
                if tbl not in all_tables:
                    all_tables.append(tbl)
            for vw in bp.detected_views:
                if vw not in all_views:
                    all_views.append(vw)

            da = extract_dimensions(
                active_tables=bp.detected_tables,
                extracted_dimensions=bp.dimensions + bp.time_dimensions,
                active_measures=[m.name for m in bp.measures + bp.calculated_measures],
            )
            unit_dim_analyses.append(da)

            all_measure_candidates.extend(bp.measures + bp.calculated_measures)
            all_dim_candidates.extend(bp.dimensions + bp.time_dimensions)

            unit_measure_names = [m.name for m in bp.measures + bp.calculated_measures]
            unit_dim_names = [d.name for d in bp.dimensions + bp.time_dimensions]
            unit_kpi_conds = str(ext.get("kpi_conditions") or "")
            unit_aging = list(ext.get("aging_intervals") or [])
            unit_ar_items = bp.filters + bp.ranking_requirements + bp.drill_down_requirements
            for ar in unit_ar_items:
                ar_meta = dict(ar.metadata or {})
                ar_meta.setdefault("original_text", ar.concept or ar.evidence or ar.name)
                ar_meta.setdefault("domain", ext["domain"])
                ar_meta["domains"] = list(dict.fromkeys(list(ar_meta.get("domains") or []) + [ext["domain"]]))
                if unit_kpi_conds and not ar_meta.get("kpi_conditions"):
                    ar_meta["kpi_conditions"] = unit_kpi_conds
                ar_meta["related_kpis"] = list(dict.fromkeys(list(ar_meta.get("related_kpis") or []) + unit_measure_names))
                ar_meta["related_dimensions"] = list(dict.fromkeys(list(ar_meta.get("related_dimensions") or []) + unit_dim_names))
                if ar.name == "TopProducts":
                    ar_meta.setdefault("requirement_type", "Ranking Requirement")
                    ar_meta.setdefault("ranking_details", {"ranked_dimension": "Product", "top_n": None, "ranking_metric_candidates": unit_measure_names})
                elif ar.name == "TopCustomers":
                    ar_meta.setdefault("requirement_type", "Ranking Requirement")
                    ar_meta.setdefault("ranking_details", {"ranked_dimension": "Customer", "top_n": None, "ranking_metric_candidates": unit_measure_names})
                elif ar.name == "TopVendors":
                    ar_meta.setdefault("requirement_type", "Ranking Requirement")
                    ar_meta.setdefault("ranking_details", {"ranked_dimension": "Supplier", "top_n": None, "ranking_metric_candidates": unit_measure_names})
                elif ar.name == "CustomerRanking":
                    ar_meta.setdefault("requirement_type", "Ranking Requirement")
                    ar_meta.setdefault("ranking_details", {"ranked_dimension": "Customer", "top_n": None, "ranking_metric_candidates": unit_measure_names})
                elif ar.name == "DrillDownFromSummaryToInvoiceLevel":
                    ar_meta.setdefault("requirement_type", "Drill-Down Requirement")
                    ar_meta.setdefault("drill_down_details", {"path": "Summary (CompanyCode / SalesOrg) -> Customer / Product -> Sales Order -> Billing Document"})
                elif ar.name == "AgingBucketAnalysis" and unit_aging:
                    ar_meta.setdefault("requirement_type", "Aging Analysis")
                    ar_meta["aging_intervals"] = list(dict.fromkeys(list(ar_meta.get("aging_intervals") or []) + unit_aging))
                elif ar.name == "MonitorOpenClearedItems":
                    ar_meta.setdefault("requirement_type", "Monitoring Requirement")
                elif ar.name == "CurrentVsPriorPeriod":
                    ar_meta.setdefault("requirement_type", "Period Comparison")
                    ar_meta.setdefault("comparison_details", {"comparison_type": "current_vs_prior_period", "base_kpi": None})
                elif ar.name in {"SpendByVendor", "SpendByCategory"}:
                    ar_meta.setdefault("requirement_type", "Analytical Breakdown")
                elif ar.classification == "Filter":
                    ar_meta.setdefault("requirement_type", "Filter")
                    ar_meta.setdefault("filter_details", {"condition": ar_meta.get("original_text") or ar.name})
                ar.metadata = ar_meta
            all_analytical_reqs.extend(unit_ar_items)

            requirement_results.append({
                "source_requirement_id": unit["source_requirement_id"],
                "req_number": unit["req_number"],
                "source_sheet": unit["source_sheet"],
                "source_row_number": unit["source_row_number"],
                "domain": ext["domain"],
                "entities": ext["entities"],
                "detected_tables": bp.detected_tables,
                "measures": unit_measure_names,
                "dimensions": unit_dim_names,
                "analytical_requirements": [ar.name for ar in unit_ar_items],
                "analytical_requirement_details": [],
                "kpi_conditions": unit_kpi_conds,
                "aging_intervals": unit_aging,
                "dashboard_pages": ext["dashboard_pages"],
                "sme": ext.get("sme", ""),
                "paragraph_text": unit["text"],
            })

        if llm_candidates and len(units) > 1:
            llm_bp = build_sap_technical_blueprint(
                entities=all_entities,
                detected_tables=all_tables,
                extracted_fields=llm_candidates,
                domain=detected_domains[0] if detected_domains else "",
                domains=detected_domains,
            )
            all_measure_candidates.extend(llm_bp.measures + llm_bp.calculated_measures)
            all_dim_candidates.extend(llm_bp.dimensions + llm_bp.time_dimensions)
            all_analytical_reqs.extend(llm_bp.filters + llm_bp.ranking_requirements + llm_bp.drill_down_requirements)

        doc_structure = _merge_doc_structures(unit_docs)
        domain_counts: Dict[str, int] = {}
        for rr in requirement_results:
            rd = str(rr.get("domain") or "").strip()
            if rd:
                domain_counts[rd] = domain_counts.get(rd, 0) + 1

        if len(domain_counts) > 1:
            primary_domain = "Multiple Domains"
            final_domains = list(domain_counts.keys())
        elif req_input.business_domains:
            primary_domain = req_input.business_domains[0]
            final_domains = list(req_input.business_domains)
        else:
            primary_domain = detected_domains[0] if detected_domains else "Core SAP S/4HANA Analytics"
            final_domains = detected_domains or [primary_domain]

        if primary_domain != "Multiple Domains" and not is_known_sap_domain(primary_domain):
            warnings.append(
                f"Business domain '{primary_domain}' is not a standard SAP module mapping; "
                "unverified technical suggestions remain marked REQUIRES_VALIDATION."
            )

        merged_blueprint = SemanticBlueprint(
            domain=primary_domain,
            domains=final_domains,
            detected_tables=all_tables,
            detected_views=all_views,
            measures=[m for bp in unit_blueprints for m in bp.measures],
            calculated_measures=[m for bp in unit_blueprints for m in bp.calculated_measures],
            dimensions=[d for bp in unit_blueprints for d in bp.dimensions],
            time_dimensions=[d for bp in unit_blueprints for d in bp.time_dimensions],
            filters=[f for bp in unit_blueprints for f in bp.filters],
            ranking_requirements=[r for bp in unit_blueprints for r in bp.ranking_requirements],
            drill_down_requirements=[dd for bp in unit_blueprints for dd in bp.drill_down_requirements],
            supporting_tables=list(dict.fromkeys(t for bp in unit_blueprints for t in bp.supporting_tables)),
            supporting_joins=[j for bp in unit_blueprints for j in bp.supporting_joins],
        )
        # Deduplicate supporting joins across units
        seen_joins: set[Tuple[str, str, str]] = set()
        dedup_joins: List[Dict[str, Any]] = []
        for j in merged_blueprint.supporting_joins:
            jk = (str(j.get("left_table")), str(j.get("right_table")), str(j.get("on_condition")))
            if jk not in seen_joins:
                seen_joins.add(jk)
                dedup_joins.append(j)
        merged_blueprint.supporting_joins = dedup_joins

        dim_analysis = _merge_dimension_analyses(unit_dim_analyses)

        stages.append(
            StageStatus(
                stage="document_analysis",
                status="completed",
                detail=f"Parsed {len(units)} requirement unit(s) ({len(doc_structure.in_scope_text)} chars in-scope, {len(doc_structure.explicit_kpis)} catalog KPI(s)).",
            )
        )
        stages.append(
            StageStatus(
                stage="sap_semantic_mapping",
                status="completed",
                detail=f"Mapped {len(all_measure_candidates)} measure(s) and {len(all_dim_candidates)} dimension(s) across {len(all_tables)} table(s) (suggestions pending metadata validation).",
            )
        )
        stages.append(
            StageStatus(
                stage="dimension_extraction",
                status="completed",
                detail=f"Identified {len(dim_analysis.business_dimensions)} business and {len(dim_analysis.supporting_dimensions)} supporting dimension(s).",
            )
        )

        # Stage 4: Semantic validation & cleaning (pass analytical requirements so provenance & metadata merge cleanly)
        sem_validation = validate_and_clean_semantics(
            domain=primary_domain,
            entities=all_entities,
            detected_tables=all_tables,
            measure_candidates=all_measure_candidates,
            dimension_candidates=all_dim_candidates,
            document_structure=doc_structure,
            analytical_requirements_input=all_analytical_reqs,
        )

        # D1 / D6: Refresh requirement_results post-validation so per-row and consolidated views never contradict.
        for rr in requirement_results:
            rr_id = rr.get("source_requirement_id")
            if rr_id:
                rr["measures"] = [
                    m.name for m in sem_validation.validated_measures
                    if rr_id in (m.source_requirement_ids or ([m.source_requirement_id] if m.source_requirement_id else []))
                ]
                rr["dimensions"] = [
                    d.name for d in sem_validation.validated_dimensions
                    if rr_id in (d.source_requirement_ids or ([d.source_requirement_id] if d.source_requirement_id else []))
                ]
                rr_ars = [
                    ar for ar in sem_validation.analytical_requirements
                    if rr_id in (ar.get("source_requirement_ids") or ([ar.get("source_requirement_id")] if ar.get("source_requirement_id") else []))
                ]
                rr["analytical_requirements"] = [str(ar.get("name") or "") for ar in rr_ars if ar.get("name")]
                rr["analytical_requirement_details"] = rr_ars
            elif len(requirement_results) == 1:
                rr["measures"] = [m.name for m in sem_validation.validated_measures]
                rr["dimensions"] = [d.name for d in sem_validation.validated_dimensions]
                rr["analytical_requirements"] = [str(ar.get("name") or "") for ar in sem_validation.analytical_requirements if ar.get("name")]
                rr["analytical_requirement_details"] = list(sem_validation.analytical_requirements)

        stages.append(
            StageStatus(
                stage="semantic_validation",
                status="completed",
                detail=(
                    f"Validated {len(sem_validation.validated_measures)} measure(s), "
                    f"{len(sem_validation.validated_dimensions)} dimension(s); "
                    f"removed {len(sem_validation.removed_invalid_items)} invalid, "
                    f"merged {len(sem_validation.merged_duplicates)} duplicate(s)."
                ),
            )
        )

        # Stage 5: Independent read-only SAP metadata validation gate
        all_candidates = sem_validation.validated_measures + sem_validation.validated_dimensions
        metadata_summary = validate_candidates_against_metadata(
            all_candidates,
            config=self.config,
        )
        stages.append(
            StageStatus(
                stage="sap_metadata_validation",
                status="completed" if metadata_summary.catalog_available else "skipped",
                detail=(
                    f"catalog_available={metadata_summary.catalog_available} "
                    f"(verified={metadata_summary.verified_count}, "
                    f"partial={metadata_summary.partial_count}, "
                    f"requires_validation={metadata_summary.requires_validation_count}, "
                    f"release={self.config.s4hana_release})."
                ),
            )
        )

        # Build backward-compatible RequiredFieldPayload list for CDSDiscoveryService
        required_fields: List[RequiredFieldPayload] = []
        for idx, cand in enumerate(all_candidates):
            check = metadata_summary.results[idx] if idx < len(metadata_summary.results) else None
            status = check.status if check else MetadataVerificationStatus.REQUIRES_VALIDATION
            disc_type = map_classification_to_discovery_type(
                classification=cand.classification,
                primary_category=cand.primary_category,
                formula=cand.formula,
                aggregation=cand.aggregation,
            )
            underlying = list(dict.fromkeys(cand.underlying_concepts + ([cand.suggested_sap_table] if cand.suggested_sap_table else []) + ([cand.suggested_sap_field] if cand.suggested_sap_field else [])))
            required_fields.append(
                RequiredFieldPayload(
                    name=cand.name,
                    variants=cand.variants or [cand.name],
                    field_type=disc_type,
                    underlying_concepts=underlying,
                    calculation_approach=cand.calculation_approach or cand.formula or "",
                    concept=cand.concept or cand.name,
                    semantic_type=cand.semantic_type,
                    classification=cand.classification,
                    suggested_sap_table=cand.suggested_sap_table,
                    suggested_sap_field=cand.suggested_sap_field,
                    verified_cds_view=check.verified_cds_view if check else None,
                    verified_cds_field=check.verified_cds_field if check else None,
                    verification_status=status,
                    origin=cand.origin,
                    evidence=cand.evidence,
                    validation_note=cand.validation_note or (check.note if check else ""),
                    source_requirement_id=cand.source_requirement_id,
                    source_requirement_ids=list(
                        cand.source_requirement_ids
                        or ([cand.source_requirement_id] if cand.source_requirement_id else [])
                    ),
                    req_number=cand.req_number,
                    source_sheet=cand.source_sheet,
                    source_row_number=cand.source_row_number,
                    metadata=dict(cand.metadata or {}),
                )
            )

        completeness = build_completeness_validation(
            doc_structure=doc_structure,
            domain=primary_domain,
            domains=final_domains,
            entities=all_entities,
            measures=sem_validation.validated_measures,
            dimensions=sem_validation.validated_dimensions,
            supporting_dimensions_count=len(dim_analysis.supporting_dimensions),
            rejected_noise=all_rejected_noise + [
                {"label": r.get("name", ""), "reason": r.get("reason", ""), "evidence": r.get("original_role", "")}
                for r in sem_validation.removed_invalid_items
            ],
        )
        completeness["domain_counts"] = dict(domain_counts)

        overall_status = "completed" if metadata_summary.catalog_available else "partial"
        logger.info(
            "Requirement analysis %s (source=%s, units=%d, fields=%d, verified=%d, release=%s)",
            overall_status,
            req_input.source_type.value,
            len(units),
            len(required_fields),
            metadata_summary.verified_count,
            self.config.s4hana_release,
        )

        return RequirementAnalysisResult(
            status=overall_status,
            source_type=req_input.source_type,
            s4hana_release=self.config.s4hana_release,
            domain=primary_domain,
            domains=final_domains,
            domain_counts=domain_counts,
            entities=all_entities,
            entity_inventory=list(entity_inv_by_key.values()),
            detected_tables=all_tables,
            detected_views=all_views,
            required_fields=required_fields,
            kpi_catalog_details=doc_structure.explicit_kpis,
            dashboard_pages="; ".join(dashboard_pages_list),
            out_of_scope=doc_structure.out_of_scope,
            optional_extensions=doc_structure.optional_extensions,
            external_dependencies=doc_structure.external_dependencies,
            configuration_parameters=sem_validation.configuration_parameters or doc_structure.configuration_parameters,
            requirement_results=requirement_results,
            completeness_validation=completeness,
            document_structure=doc_structure,
            semantic_blueprint=merged_blueprint,
            dimension_analysis=dim_analysis,
            semantic_validation=sem_validation,
            metadata_validation=metadata_summary,
            stages=stages,
            warnings=warnings,
            llm_enrichment_used=llm_used,
        )

    def analyze(self, req_input: RequirementInput) -> RequirementAnalysisResult:
        """Execute deterministic requirement analysis synchronously (zero LLM calls)."""
        extra_warnings: List[str] = []
        if req_input.use_llm_enrichment:
            extra_warnings.append(
                "Optional Gemini enrichment requires async execution via analyze_async() "
                "(POST /api/v1/requirements/analyze or /import-excel)."
            )
        return self._run_pipeline(req_input, extra_warnings=extra_warnings)

    async def analyze_async(
        self,
        req_input: RequirementInput,
        *,
        gemini_service: Optional[Any] = None,
    ) -> RequirementAnalysisResult:
        """Execute deterministic analysis plus optional SAP Consultant Gemini enrichment.

        When ``use_llm_enrichment=True`` and Gemini is enabled, the LLM acts as a
        senior SAP S/4HANA Analytics & SAC consultant to propose complete
        Cube/Consumption/SAC fields and discovery search synonyms. Every
        LLM-proposed field flows through ``semantic_validator`` and
        ``sap_metadata_validator`` and remains marked ``REQUIRES_VALIDATION``
        until verified against SAP metadata.
        """
        if not req_input.use_llm_enrichment:
            return self._run_pipeline(req_input)

        baseline = self._run_pipeline(req_input)

        extra_warnings: List[str] = []
        llm_candidates: List[SemanticFieldCandidate] = []
        llm_used = False

        try:
            if gemini_service is None:
                from src.services.gemini_service import GeminiService
                gemini_service = GeminiService()

            combined_parts = [req_input.requirement.strip()] if req_input.requirement.strip() else []
            for row in req_input.tabular_rows:
                para = format_row_as_paragraph(row)
                if para["text"]:
                    combined_parts.append(para["text"])
            combined_text = "\n\n".join(combined_parts).strip()

            if combined_text:
                logger.info(
                    "[Gemini] Starting SAP Consultant field enrichment (chars=%d, domains=%s, baseline_fields=%d)",
                    len(combined_text),
                    req_input.business_domains or baseline.domains,
                    len(baseline.required_fields),
                )
                llm_resp = await gemini_service.extract_fields_and_variants(
                    business_requirement=combined_text,
                    business_domains=req_input.business_domains or baseline.domains or None,
                )
                gemini_enabled = bool(isinstance(llm_resp, dict) and llm_resp.get("enabled"))
                model_used = llm_resp.get("model_used") if isinstance(llm_resp, dict) else None
                # When Gemini is unavailable/unconfigured and deterministic extraction already succeeded,
                # return the clean deterministic baseline without injecting generic fallback guesses.
                if not gemini_enabled and baseline.required_fields:
                    logger.warning(
                        "[Gemini] Enrichment skipped/unavailable (enabled=%s, warning=%s); keeping %d deterministic field(s).",
                        gemini_enabled,
                        llm_resp.get("warning") if isinstance(llm_resp, dict) else None,
                        len(baseline.required_fields),
                    )
                    if isinstance(llm_resp, dict) and llm_resp.get("warning"):
                        baseline.warnings.append(str(llm_resp["warning"]))
                    return baseline
                logger.info(
                    "[Gemini] Enrichment response received (enabled=%s, model_used=%s)",
                    gemini_enabled,
                    model_used,
                )

                result_block = (llm_resp or {}).get("result") if isinstance(llm_resp, dict) else None
                raw_fields = (
                    (result_block.get("fields") if isinstance(result_block, dict) else None)
                    or (llm_resp.get("fields") if isinstance(llm_resp, dict) else None)
                    or (llm_resp.get("required_fields") if isinstance(llm_resp, dict) else None)
                    or []
                )
                for rf in raw_fields:
                    if not isinstance(rf, dict) or not str(rf.get("name") or "").strip():
                        continue
                    name = str(rf["name"]).strip()
                    ft = str(rf.get("field_type") or "").upper()
                    biz_role = str(rf.get("business_role") or "").upper()
                    target_layer = str(rf.get("target_layer") or "BOTH").upper()
                    rationale = str(rf.get("consultant_rationale") or rf.get("notes") or "").strip()

                    if biz_role == "CALCULATED_MEASURE" or ft == "CALCULATED":
                        sem_type = "MEASURE"
                        classification = "Calculated Measure"
                    elif biz_role == "MEASURE" or ft in {"AGGREGATED", "MEASURE"}:
                        sem_type = "MEASURE"
                        classification = "Measure"
                    elif biz_role == "TIME_DIMENSION":
                        sem_type = "DIMENSION"
                        classification = "Time Dimension"
                    elif biz_role == "CURRENCY":
                        sem_type = "DIMENSION"
                        classification = "Currency Dimension"
                    elif biz_role == "UNIT":
                        sem_type = "DIMENSION"
                        classification = "Unit of Measure Dimension"
                    elif biz_role == "FILTER" or ft == "FILTER/CONDITION":
                        sem_type = "REQUIREMENT"
                        classification = "Filter"
                    else:
                        sem_type = "DIMENSION"
                        classification = "Dimension"

                    meta: Dict[str, Any] = {
                        "target_layer": target_layer if target_layer in {"CUBE", "CONSUMPTION", "BOTH"} else "BOTH",
                        "business_role": biz_role or classification.upper().replace(" ", "_"),
                    }
                    if rationale:
                        meta["consultant_rationale"] = rationale

                    llm_candidates.append(
                        SemanticFieldCandidate(
                            name=name,
                            concept=name,
                            semantic_type=sem_type,
                            classification=classification,
                            variants=list(dict.fromkeys([name] + [str(v) for v in (rf.get("variants") or []) if str(v).strip()])),
                            underlying_concepts=list(rf.get("underlying_concepts") or []),
                            calculation_approach=str(rf.get("calculation_approach") or ""),
                            origin="llm_proposed",
                            evidence="SAP Consultant LLM enrichment (pending SAP metadata validation)",
                            validation_note=(
                                rationale
                                or "Proposed by SAP Consultant LLM for Cube/Consumption/SAC completeness; verify in SAP metadata."
                            ),
                            metadata=meta,
                            verification_status=MetadataVerificationStatus.REQUIRES_VALIDATION,
                        )
                    )
                llm_used = bool(llm_candidates and gemini_enabled)
                if isinstance(llm_resp, dict) and llm_resp.get("warning"):
                    extra_warnings.append(str(llm_resp["warning"]))
        except Exception as exc:
            logger.warning("Optional Gemini enrichment failed; returning deterministic result: %s", exc)
            extra_warnings.append(f"Optional Gemini enrichment failed ({exc}); deterministic results returned.")

        if not llm_candidates:
            if extra_warnings:
                baseline.warnings.extend(extra_warnings)
            return baseline

        return self._run_pipeline(
            req_input,
            llm_candidates=llm_candidates,
            llm_used=llm_used,
            extra_warnings=extra_warnings,
        )
