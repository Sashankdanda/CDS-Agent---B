"""11-Category Semantic Classification, Requirement Coverage Ledger & Validation Engine.

Adapted from ADLC ``orchestrator/semantic_validator.py`` with standalone rules:
- Pure Layer-1 module (imports only ``models``) to eliminate ADLC's circular imports
- Standalone logging (zero ``print`` statements)
- Preserves requirement provenance (``source_requirement_id``, ``req_number``,
  ``source_sheet``, ``source_row_number``)
- Keeps semantic/dictionary suggestions strictly separate from authoritative SAP
  metadata verification (all verification lives in ``sap_metadata_validator.py``)
- Never deletes ambiguous requirements silently: unmapped items remain marked
  ``REQUIRES_VALIDATION`` or ``UnresolvedItem``
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from src.services.requirement_intelligence.models import (
    DocumentStructure,
    MetadataVerificationStatus,
    SemanticCategory,
    SemanticFieldCandidate,
    SemanticValidationResult,
)

logger = logging.getLogger("sap_cds_platform.requirement_intelligence.semantic_validator")

PRIMARY_CATEGORIES: Tuple[str, ...] = (
    "BusinessMeasure",
    "CalculatedMeasure",
    "BusinessDimension",
    "TimeDimension",
    "TechnicalDimension",
    "CalculationDependency",
    "ConfigurationParameter",
    "AnalyticalRequirement",
    "ExternalRequirement",
    "UnresolvedItem",
    "InvalidExtraction",
)

_PRIMARY_TO_ENUM: Dict[str, SemanticCategory] = {
    "BusinessMeasure": SemanticCategory.BUSINESS_MEASURE,
    "CalculatedMeasure": SemanticCategory.CALCULATED_MEASURE,
    "BusinessDimension": SemanticCategory.BUSINESS_DIMENSION,
    "TimeDimension": SemanticCategory.TIME_DIMENSION,
    "TechnicalDimension": SemanticCategory.TECHNICAL_DIMENSION,
    "CalculationDependency": SemanticCategory.CALCULATION_DEPENDENCY,
    "ConfigurationParameter": SemanticCategory.CONFIGURATION_PARAMETER,
    "AnalyticalRequirement": SemanticCategory.ANALYTICAL_REQUIREMENT,
    "ExternalRequirement": SemanticCategory.EXTERNAL_REQUIREMENT,
    "UnresolvedItem": SemanticCategory.UNRESOLVED_ITEM,
    "InvalidExtraction": SemanticCategory.INVALID_EXTRACTION,
}

# Canonical technical DDIC field -> semantic business definition (domain-aware overrides)
DDIC_FIELD_SEMANTICS: Dict[str, Dict[str, Any]] = {
    "NETPR": {
        "name": "NetPriceAmount",
        "role": "BusinessMeasure",
        "aggregation": "AVG",
        "sap_table_pur": "EKPO",
        "sap_field_pur": "EKPO.NETPR",
        "currency_or_unit": "EKKO.WAERS (per EKPO.PEINH)",
        "domain": "procurement",
    },
    "NETWR": {
        "name": "NetAmount",
        "role": "BusinessMeasure",
        "aggregation": "SUM",
        "sap_table_pur": "EKPO",
        "sap_field_pur": "EKPO.NETWR",
        "sap_table_sd": "VBAP / VBRP",
        "sap_field_sd": "VBAP.NETWR / VBRP.NETWR",
        "currency_or_unit_pur": "EKKO.WAERS",
        "currency_or_unit_sd": "VBAP.WAERK / VBRK.WAERK",
    },
    "MENGE": {
        "name": "OrderQuantity",
        "role": "BusinessMeasure",
        "aggregation": "SUM",
        "sap_table_pur": "EKPO",
        "sap_field_pur": "EKPO.MENGE",
        "currency_or_unit_pur": "EKPO.MEINS",
        "domain": "procurement",
    },
    "KWMENG": {
        "name": "OrderQuantity",
        "role": "BusinessMeasure",
        "aggregation": "SUM",
        "sap_table_sd": "VBAP",
        "sap_field_sd": "VBAP.KWMENG",
        "currency_or_unit_sd": "VBAP.VRKME",
        "domain": "sales",
    },
    "FKIMG": {
        "name": "SalesVolume",
        "role": "BusinessMeasure",
        "aggregation": "SUM",
        "sap_table_sd": "VBRP",
        "sap_field_sd": "VBRP.FKIMG",
        "currency_or_unit_sd": "VBRP.VRKME",
        "domain": "sales",
    },
    "HSL": {
        "name": "AmountInCompanyCodeCurrency",
        "role": "BusinessMeasure",
        "aggregation": "SUM",
        "sap_table": "ACDOCA",
        "sap_field": "ACDOCA.HSL",
        "currency_or_unit": "ACDOCA.RHCUR",
        "domain": "finance",
    },
    "DMBTR": {
        "name": "AmountInLocalCurrency",
        "role": "BusinessMeasure",
        "aggregation": "SUM",
        "sap_table": "BSEG / MATDOC",
        "sap_field": "BSEG.DMBTR / MATDOC.DMBTR",
        "currency_or_unit": "T001.WAERS",
        "domain": "finance",
    },
    "WRBTR": {
        "name": "AmountInDocumentCurrency",
        "role": "BusinessMeasure",
        "aggregation": "SUM",
        "sap_table": "EKBE / BSEG",
        "sap_field": "EKBE.WRBTR / BSEG.WRBTR",
        "currency_or_unit": "WAERS",
    },
    "EBELN": {"name": "PurchaseOrder", "role": "BusinessDimension", "sap_table": "EKKO / EKPO", "sap_field": "EKKO.EBELN", "domain": "procurement"},
    "EBELP": {"name": "PurchaseOrderItem", "role": "TechnicalDimension", "sap_table": "EKPO", "sap_field": "EKPO.EBELP", "domain": "procurement"},
    "LIFNR": {"name": "Supplier", "role": "BusinessDimension", "sap_table": "EKKO / LFA1", "sap_field": "EKKO.LIFNR / LFA1.LIFNR", "domain": "procurement"},
    "EKORG": {"name": "PurchasingOrganization", "role": "BusinessDimension", "sap_table": "EKKO", "sap_field": "EKKO.EKORG", "domain": "procurement"},
    "EKGRP": {"name": "PurchasingGroup", "role": "BusinessDimension", "sap_table": "EKKO", "sap_field": "EKKO.EKGRP", "domain": "procurement"},
    "BEDAT": {"name": "PurchasingDocumentDate", "role": "TimeDimension", "sap_table": "EKKO", "sap_field": "EKKO.BEDAT", "domain": "procurement"},
    "EINDT": {"name": "RequestedDeliveryDate", "role": "TimeDimension", "sap_table": "EKET", "sap_field": "EKET.EINDT", "domain": "procurement"},
    "LGORT": {"name": "StorageLocation", "role": "BusinessDimension", "sap_table": "EKPO / MATDOC", "sap_field": "EKPO.LGORT", "domain": "procurement"},
    "WERKS": {"name": "Plant", "role": "BusinessDimension", "sap_table": "EKPO / MARC", "sap_field": "EKPO.WERKS"},
    "MATNR": {"name": "Material", "role": "BusinessDimension", "sap_table": "MARA / EKPO / VBAP", "sap_field": "MARA.MATNR"},
    "BUKRS": {"name": "CompanyCode", "role": "BusinessDimension", "sap_table": "T001 / EKKO / ACDOCA", "sap_field": "T001.BUKRS"},
    "RBUKRS": {"name": "CompanyCode", "role": "BusinessDimension", "sap_table": "ACDOCA", "sap_field": "ACDOCA.RBUKRS"},
    "KUNNR": {"name": "Customer", "role": "BusinessDimension", "sap_table": "KNA1 / VBAK", "sap_field": "KNA1.KUNNR / VBAK.KUNNR", "domain": "sales"},
    "VKORG": {"name": "SalesOrganization", "role": "BusinessDimension", "sap_table": "TVKO / VBAK / VBRK", "sap_field": "VBAK.VKORG", "domain": "sales"},
    "VBELN": {"name": "SalesOrder", "role": "BusinessDimension", "sap_table": "VBAK / VBRK", "sap_field": "VBAK.VBELN", "domain": "sales"},
    "POSNR": {"name": "SalesOrderItem", "role": "TechnicalDimension", "sap_table": "VBAP / VBRP", "sap_field": "VBAP.POSNR", "domain": "sales"},
    "FKDAT": {"name": "BillingDate", "role": "TimeDimension", "sap_table": "VBRK", "sap_field": "VBRK.FKDAT", "domain": "sales"},
    "BUDAT": {"name": "PostingDate", "role": "TimeDimension", "sap_table": "ACDOCA / EKBE / MATDOC", "sap_field": "ACDOCA.BUDAT"},
    "ERDAT": {"name": "CreationDate", "role": "TimeDimension", "sap_table": "VBAK / EKKO", "sap_field": "VBAK.ERDAT"},
    "WAERS": {"name": "DocumentCurrency", "role": "TechnicalDimension", "sap_table": "EKKO / T001", "sap_field": "EKKO.WAERS"},
    "WAERK": {"name": "DocumentCurrency", "role": "TechnicalDimension", "sap_table": "VBAK / VBRK", "sap_field": "VBAK.WAERK", "domain": "sales"},
    "RHCUR": {"name": "CompanyCodeCurrency", "role": "TechnicalDimension", "sap_table": "ACDOCA", "sap_field": "ACDOCA.RHCUR"},
    "MEINS": {"name": "OrderUnit", "role": "TechnicalDimension", "sap_table": "EKPO / MARA", "sap_field": "EKPO.MEINS / MARA.MEINS"},
    "VRKME": {"name": "SalesUnit", "role": "TechnicalDimension", "sap_table": "VBAP / VBRP", "sap_field": "VBAP.VRKME", "domain": "sales"},
    "PEINH": {
        "name": "PriceUnit",
        "role": "CalculationDependency",
        "sap_table": "EKPO",
        "sap_field": "EKPO.PEINH",
        "domain": "procurement",
        "note": "Numeric price-unit denominator used inside NetPrice calculation formulas rather than a standalone business KPI.",
    },
    "GJAHR": {"name": "FiscalYear", "role": "TimeDimension", "sap_table": "ACDOCA / BKPF", "sap_field": "ACDOCA.GJAHR"},
    "POPER": {"name": "FiscalPeriod", "role": "TimeDimension", "sap_table": "ACDOCA", "sap_field": "ACDOCA.POPER"},
    "RACCT": {"name": "GLAccount", "role": "TechnicalDimension", "sap_table": "ACDOCA", "sap_field": "ACDOCA.RACCT"},
    "RLDNR": {"name": "Ledger", "role": "TechnicalDimension", "sap_table": "ACDOCA", "sap_field": "ACDOCA.RLDNR"},
    "DOCLN": {"name": "AccountingDocumentItem", "role": "TechnicalDimension", "sap_table": "ACDOCA", "sap_field": "ACDOCA.DOCLN"},
}

# Semantic alias -> canonical business key (distinct roles/grains are intentionally NOT merged)
SEMANTIC_SYNONYM_GROUPS: Dict[str, str] = {
    "netprice": "NetPriceAmount",
    "netpr": "NetPriceAmount",
    "netpriceamount": "NetPriceAmount",
    "netamount": "NetAmount",
    "netwr": "NetAmount",
    "netordervalue": "NetAmount",
    "purchasingorg": "PurchasingOrganization",
    "purchasingorganization": "PurchasingOrganization",
    "ekorg": "PurchasingOrganization",
    "purchasinggroup": "PurchasingGroup",
    "ekgrp": "PurchasingGroup",
    "storagelocation": "StorageLocation",
    "lgort": "StorageLocation",
    "supplier": "Supplier",
    "vendor": "Supplier",
    "lifnr": "Supplier",
    "purchaseorder": "PurchaseOrder",
    "ebeln": "PurchaseOrder",
    "purchaseorderitem": "PurchaseOrderItem",
    "ebelp": "PurchaseOrderItem",
    "companycode": "CompanyCode",
    "bukrs": "CompanyCode",
    "rbukrs": "CompanyCode",
    "filterbycompanycode": "CompanyCode",
    "plant": "Plant",
    "werks": "Plant",
    "postingdate": "PostingDate",
    "budat": "PostingDate",
    "documentcurrency": "DocumentCurrency",
    "companycodecurrency": "CompanyCodeCurrency",
    "rhcur": "CompanyCodeCurrency",
    "salesorg": "SalesOrganization",
    "salesorganization": "SalesOrganization",
    "vkorg": "SalesOrganization",
    "salesorder": "SalesOrder",
    "salesorderitem": "SalesOrderItem",
    "customer": "Customer",
    "soldtoparty": "SoldToParty",
    "shiptoparty": "ShipToParty",
    "payer": "Payer",
    "priceunit": "PriceUnit",
    "peinh": "PriceUnit",
}

SAP_TABLE_TOKENS = frozenset({
    "VBAK", "VBAP", "VBPA", "VBRK", "VBRP", "LIKP", "LIPS",
    "EKKO", "EKPO", "EKBE", "EKET", "EBAN", "EINA", "EINE", "LFA1", "LFB1", "LFM1",
    "ACDOCA", "BKPF", "BSEG", "SKA1", "SKAT", "CSKS", "CEPC",
    "MATDOC", "MSEG", "MKPF", "MARD", "MARC", "MARA", "MAKT", "MBEW",
    "KNA1", "KNVV", "T001", "TVKO", "TVKOT", "BUT000", "CKMLHD", "CKMLCR",
})

SALES_ONLY_CONCEPTS = frozenset({
    "salesorder", "salesorderitem", "salesorganization", "salesorg", "distributionchannel",
    "division", "billingdocument", "billingdocumentitem", "billingdate", "billingcancelledindicator",
    "salesunit", "salesdocumentcurrency", "orderintake", "salesvolume",
    "customer", "soldtoparty", "shiptoparty", "payer",
})

PROCUREMENT_ONLY_CONCEPTS = frozenset({
    "purchaseorder", "purchaseorderitem", "purchasingorganization", "purchasinggroup",
    "purchasingdocumentdate", "purchaserequisition", "supplier", "suppliercountry",
    "suppliercomplaintrate", "returntovendorrate", "compositesupplierscore",
    "supplierevaluationscore", "invoicepricevariance", "ontimedeliveryrate",
    "polineotif", "schedulelineotif", "yearssincefirstpo", "priceunit",
})

SUPPORTED_DOMAIN_MARKERS: Tuple[str, ...] = (
    "sales", "distribution", "o2c", "order-to-cash", "sd",
    "procurement", "purchasing", "sourcing", "p2p", "mm-pur", "mm",
    "finance", "financial", "accounting", "general ledger", "fi",
    "controlling", "cost", "profit center", "co",
    "quality", "qm",
    "production", "manufacturing", "pp",
    "maintenance", "plant maintenance", "pm",
    "inventory", "warehouse", "logistics", "mm-im", "le", "wm",
    "master data", "mdg",
    "s/4hana", "enterprise", "core sap",
)


def to_pascal_case(label: str) -> str:
    """Normalize a clean business label into consistent PascalCase."""
    raw = str(label or "").strip()
    if not raw:
        return ""
    if re.fullmatch(r"[A-Z][A-Za-z0-9]*", raw):
        return raw
    acronyms = {
        "po": "PO", "pr": "PR", "gr": "GR", "ir": "IR", "gl": "GL", "id": "ID",
        "otif": "OTIF", "kpi": "KPI", "yoy": "YoY", "mom": "MoM", "qoq": "QoQ",
        "uom": "UoM", "bp": "BP", "ytd": "YTD", "mtd": "MTD", "qtd": "QTD",
        "dso": "DSO", "dpo": "DPO", "cogs": "COGS", "ebitda": "EBITDA", "roi": "ROI",
        "sla": "SLA",
    }
    words = re.findall(r"[A-Za-z0-9]+", raw)
    out: List[str] = []
    for w in words:
        lw = w.casefold()
        if lw in acronyms:
            out.append(acronyms[lw])
        elif w.isupper() and len(w) <= 5:
            out.append(w)
        elif re.match(r"^[a-z].*[A-Z]", w):
            out.append(w[0].upper() + w[1:])
        else:
            out.append(w[0].upper() + w[1:])
    return "".join(out)


def _split_camel_tokens(name: str) -> List[str]:
    """Split PascalCase/camelCase or space-delimited strings into readable tokens."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(name or ""))
    spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", spaced)
    spaced = re.sub(r"(\d+)([A-Za-z])", r"\1 \2", spaced)
    spaced = re.sub(r"([A-Za-z])(\d+)", r"\1 \2", spaced)
    return [t for t in re.split(r"[\s_\-]+", spaced) if t]


def _is_concatenated_text(name: str) -> bool:
    """Return True if ``name`` looks like a concatenated paragraph rather than a field name."""
    raw = str(name or "").strip()
    if not raw:
        return False
    tokens = _split_camel_tokens(raw)
    if len(raw) > 65 and len(tokens) >= 7:
        return True
    if len(raw) > 100 and not re.search(r"[\s\-_/]", raw):
        return True
    return False


def is_known_sap_domain(domain: str) -> bool:
    """Return True if ``domain`` matches a recognized SAP S/4HANA domain label."""
    low = str(domain or "").strip().casefold()
    if not low:
        return True
    return any(re.search(rf"\b{re.escape(m)}\b", low) for m in SUPPORTED_DOMAIN_MARKERS)


def validate_semantic_noise(raw_name: str, concept: str = "", evidence: str = "") -> Optional[str]:
    """Detect headings, TOC entries, sentences, architecture/UI/config notes, and invalid extractions."""
    raw = str(raw_name or "").strip()
    label = str(concept or raw).strip()
    if not raw or len(raw) < 2:
        return "Empty or too short to represent a valid analytical field."
    if _is_concatenated_text(raw) or _is_concatenated_text(label):
        return "Concatenated paragraph or sentence extracted as a field name."

    if re.match(r"^\d+", raw) or re.match(r"^\d+(?:\.\d+)*\b", label):
        return "Document heading or Table of Contents entry with section number."
    if re.search(r"(appendix|summary|definition|definitions|section|chapter|overview|scope|glossary)\d+$", raw, re.I):
        return "Table of Contents or section heading with concatenated page number."
    if re.search(r"[a-z]{3,}\d+$", raw) and not re.search(r"(q[1-4]|fy\d+|api\d+|level\d+|tier\d+|top\d+|phase\d+)$", raw, re.I):
        return "Malformed extraction ending with trailing page or reference digits."

    tokens = _split_camel_tokens(label)
    lower_tokens = [t.casefold() for t in tokens]
    joined_low = " ".join(lower_tokens)

    if any(ch in label for ch in ("?", ";", "|", "\n")):
        return "Open question or concatenated multi-cell text rather than an analytical field."

    if re.fullmatch(r"[ICEZP]_[A-Za-z0-9_]{3,}", raw):
        return "Bare SAP CDS view name without an associated analytical field."
    if raw.upper() in SAP_TABLE_TOKENS:
        return "Bare SAP database table name without a specific field."

    doc_structure_phrases = (
        "appendix", "table of contents", "kpi summary", "detailed kpi", "common definition",
        "executive summary", "document history", "revision history", "open question",
    )
    if any(p in joined_low for p in doc_structure_phrases):
        return "Document structure heading, appendix, or Table of Contents label."

    tech_non_analytical_markers = {
        "fiori", "view browser", "analytic model", "analytic models", "consumption view",
        "consumption views", "progressive chart", "chart rendering", "partitioned by",
        "partitioning", "private cloud", "public cloud", "uat", "sit", "ci cd",
        "deployment", "transport request", "performance optimization", "query optimization",
        "index tuning", "reconciliation against", "standard consumption", "replication flow",
        "story layout", "parameters are", "written as", "not held in", "master data db",
        "datasphere", "sac", "snowflake", "power bi", "tableau", "databricks",
    }
    if any(marker in joined_low for marker in tech_non_analytical_markers) or re.search(r"\bF\d{4}\b", raw):
        return "Architecture, Fiori app, cloud platform, testing, performance, or implementation artifact."

    question_starters = {"from", "which", "what", "how", "why", "when", "where", "or", "and", "whether", "if", "for"}
    imperative_or_clause_verbs = {
        "are", "is", "was", "were", "be", "been", "being", "enable", "disable",
        "ensure", "written", "held", "partitioned", "used", "using", "should", "must", "shall", "can", "will",
    }
    if lower_tokens and lower_tokens[0] in question_starters and len(lower_tokens) >= 2:
        return "Incomplete sentence fragment or question clause rather than an analytical field."
    if any(v in lower_tokens for v in imperative_or_clause_verbs) and len(lower_tokens) >= 3:
        return "Explanatory sentence, parameter instruction, or configuration note rather than an analytical field."
    if len(tokens) >= 8:
        return "Concatenated sentence or multi-concept phrase rather than a concise field name."

    if joined_low in {"sum", "avg", "average", "count", "min", "max", "median", "variance", "stddev", "distinct count"}:
        return "Statistical aggregation operator rather than a business measure or dimension."
    if joined_low in {"p name", "param", "parameter", "parameters", "placeholder", "tbd", "n a", "na", "none"}:
        return "Placeholder or parameter syntax token."

    return None


def classify_eleven_way(
    name: str,
    *,
    sap_field: str = "",
    current_role: str = "",
    evidence: str = "",
    scope: str = "",
    formula: str = "",
    formula_only_inputs: Optional[set] = None,
    in_ledger: bool = False,
    ledger_role: str = "",
) -> Tuple[str, str]:
    """Classify an item into exactly one mutually exclusive primary category."""
    compact = re.sub(r"[^a-z0-9]", "", str(name or "").casefold())
    lower_tokens = [t.casefold() for t in _split_camel_tokens(name)]
    joined = " ".join(lower_tokens)
    ev_low = str(evidence or "").casefold()
    scope_low = str(scope or "").casefold()

    if (
        any(tok in scope_low for tok in ("external", "third-party", "3rd party"))
        or re.search(r"\b(d&b|dun\s*&?\s*bradstreet|ecovadis|moody|s&p\s+rating|external\s+provider|not\s+in\s+s/4hana)\b", f"{joined} {ev_low}")
    ):
        return "ExternalRequirement", "External data attribute/KPI sourced outside native SAP S/4HANA."

    if _is_concatenated_text(name) or re.search(
        r"\b(cdc\s+note|automatic\s+cdc|must\s+be\s+able\s+to|should\s+trace|primary\s+key\s+consists\s+of|composite\s+view|technical\s+fields\s+key)\b",
        joined,
    ):
        return "ImplementationNote", "Implementation, CDC, or architecture note rather than an analytical field."

    if not in_ledger:
        noise = validate_semantic_noise(name, name, evidence)
        if noise:
            return "InvalidExtraction", noise

    field_code = ""
    if sap_field and "." in sap_field and "requires validation" not in sap_field.casefold() and "requiresvalidation" not in sap_field.casefold():
        field_code = sap_field.split(".")[-1].split("/")[0].strip().upper()

    kpi_metric_indicators = (
        "average", "avg", "price", "amount", "spend", "cost", "value", "rate", "ratio",
        "pct", "percentage", "variance", "margin", "score", "index", "count", "quantity", "qty", "otif",
    )
    has_kpi_metric_word = any(m in lower_tokens for m in kpi_metric_indicators)
    explicit_param_pattern = bool(
        re.match(r"^(?:p|param)_", str(name or ""), re.I)
        or re.search(
            r"^(?:scoring|score|kpi|eval|evaluation)?_?(?:weight|weighting|threshold|tolerance|target_sla|sla|valid_from|valid_to|validity_date|cutoff|grace_period|batch_size|page_size|timeout)",
            "_".join(lower_tokens),
        )
        or (joined in {"valid from", "valid to", "validity date", "target sla", "grace period", "scoring weight"})
        or any(k in lower_tokens for k in ("threshold", "tolerance", "weight", "weighting", "sla", "cutoff", "timeout"))
    )
    if ("configuration" in ev_low and "kpi" not in ev_low) or (explicit_param_pattern and not has_kpi_metric_word):
        return "ConfigurationParameter", "Configuration parameter, threshold, weight, tolerance, or validity setting separated from analytical fields."

    if (
        current_role in {"Filter", "Ranking Requirement", "Drill-Down Requirement", "Analytical Requirement", "AnalyticalRequirement"}
        or re.match(r"^(?:filter|where|restrict|rank|top\s*\d|bottom\s*\d|drill|compare)\b", joined)
        or re.search(r"\b(?:analyze|analyse|include|show|report)\b.*\bonly\b", joined)
        or compact == "analyzeactivecustomersonly"
        or re.search(r"\b(?:spend|revenue|sales|margin|cost|orders)\s+by\s+[a-z]", joined)
        or re.search(r"^(?:spend|revenue|sales|margin|cost|orders)by[a-z]", compact)
        or any(k in compact for k in ("agingbucketanalysis", "monitoropencleared", "currentvspriorperiod", "currentversuspriorperiod"))
    ):
        return "AnalyticalRequirement", "Reporting filter, ranking, analytical breakdown, comparison, or drill-down behavior requirement."

    independently_requested_measure = (
        str(current_role or "").strip().casefold() in {"measure", "businessmeasure", "calculated measure", "calculatedmeasure"}
        and any(
            marker in ev_low
            for marker in (
                "in-scope technical field",
                "sap concept recognition",
                "structured kpi",
                "kpis",
                "track ",
                "analyze ",
                "analyse ",
                "monitor ",
                "report ",
                "calculate ",
            )
        )
    )
    if (
        field_code == "PEINH"
        or compact in {"priceunit", "peinh", "priceunitquantity", "conversionfactor", "denominatorinput"}
        or (
            formula_only_inputs
            and compact in formula_only_inputs
            and ledger_role != "Measure"
            and not independently_requested_measure
        )
    ):
        return "CalculationDependency", "Numeric input or scaling factor (e.g. PriceUnit) required strictly for formula computation."

    identifier_markers = (
        "company code", "purchasing organization", "purchasing org", "purchasing group",
        "sales organization", "sales org", "distribution channel", "channel", "division", "plant",
        "storage location", "cost center", "profit center", "gl account", "ledger",
        "supplier", "vendor", "customer", "business partner", "sold to", "ship to", "bill to", "payer",
        "material", "product", "purchase order", "purchase order item", "sales order",
        "sales order item", "billing document", "billing document item", "accounting document",
        "inspection lot", "production order", "maintenance order", "equipment", "work center",
        "country", "region", "currency", "unit of measure", "order unit", "sales unit",
        "base unit", "type", "category", "group", "status", "reason", "indicator", "flag",
        "classification", "hierarchy", "name", "description", "code", "identifier", "key", "number",
        "aging bucket", "aging buckets",
    )
    is_clear_identifier_or_attr = (
        any(m == joined or joined.endswith(f" {m}") or joined.startswith(f"{m} ") for m in identifier_markers)
        or any(s in lower_tokens[-1:] for s in ("id", "code", "number", "type", "status", "category", "group", "key", "flag", "reason", "indicator"))
    ) and not any(k in lower_tokens for k in (
        "count", "rate", "ratio", "score", "amount", "value", "quantity", "qty",
        "time", "variance", "margin", "total", "revenue", "spend", "profit",
        "profitability", "sales", "orders", "invoices", "cost", "price",
    ))

    if is_clear_identifier_or_attr or (field_code in DDIC_FIELD_SEMANTICS and DDIC_FIELD_SEMANTICS[field_code]["role"] in {"BusinessDimension", "TechnicalDimension"}):
        if any(k in joined for k in ("currency", "unit", "uom", "ledger", "line item", "order item", "document item", "gl account")) or (
            field_code in {"EBELP", "POSNR", "DOCLN", "RLDNR", "RACCT", "WAERS", "WAERK", "RHCUR", "RKCUR", "MEINS", "VRKME"}
        ):
            return "TechnicalDimension", "Technical grain key, ledger, currency, unit of measure, or account attribute."
        return "BusinessDimension", "Business identifier, organizational unit, master data attribute, classification, or location code."

    duration_markers = (
        "lead time", "processing time", "cycle time", "turnaround time", "delivery time",
        "age", "days since", "years since", "months since", "days open", "lag",
    )
    if any(d in joined for d in duration_markers):
        return "CalculatedMeasure", "Duration or numerical time-difference metric."

    if (
        compact == "days"
        or any(k in joined for k in ("date", "fiscal year", "fiscal period", "calendar year", "calendar month", "calendar quarter", "posting period", "period", "month", "quarter", "year"))
        or field_code in {"BEDAT", "BUDAT", "FKDAT", "ERDAT", "EINDT", "GJAHR", "POPER"}
    ) and "variance" not in joined:
        return "TimeDimension", "Reporting date, calendar attribute, or fiscal period dimension."

    calc_keywords = (
        "rate", "ratio", "pct", "percentage", "composite", "variance", "deviation",
        "margin", "growth", "yoy", "mom", "qoq", "otif", "compliance", "complaint",
        "return to vendor", "on time", "fill rate", "turnover", "average", "avg",
        "repeat purchase", "profitability",
    )
    if any(k in joined for k in calc_keywords) or (formula and any(op in formula for op in ("/", "÷", "×", " - ", "+", "*"))):
        if "evaluation score" in joined and "composite" not in joined and not formula:
            return "BusinessMeasure", "Direct supplier evaluation score KPI."
        return "CalculatedMeasure", "Derived ratio, rate, percentage, variance, composite score, or multi-term KPI formula."

    measure_keywords = (
        "amount", "value", "spend", "revenue", "sales", "cost", "price", "quantity", "qty",
        "volume", "count", "total", "balance", "debit", "credit", "tax", "discount",
        "weight", "score", "orders", "invoices", "deliveries", "complaints", "returns",
        "outstanding ar",
    )
    if ledger_role == "Measure" or any(k in joined for k in measure_keywords) or (
        field_code in DDIC_FIELD_SEMANTICS and DDIC_FIELD_SEMANTICS[field_code]["role"] in {"BusinessMeasure", "CalculatedMeasure"}
    ):
        return "BusinessMeasure", "Quantifiable numeric KPI, monetary amount, quantity, price, or count."

    if ledger_role == "Dimension":
        return "BusinessDimension", "Explicitly documented business or analytical dimension."

    is_kpi_metric_evidence = (
        "structured kpi metrics" in ev_low
        or (
            "kpi" in ev_low
            and "condition" not in ev_low
            and "filter" not in ev_low
            and "logic" not in ev_low
        )
    )
    if "measure" in str(current_role).casefold() or is_kpi_metric_evidence:
        return "BusinessMeasure", "Document-extracted analytical measure."
    if "dimension" in str(current_role).casefold() and lower_tokens and len(lower_tokens) <= 5:
        return "BusinessDimension", "Document-extracted analytical dimension."

    return "UnresolvedItem", "Could not unambiguously verify as a measure, dimension, parameter, or dependency; preserved for review."


def _build_requirement_coverage_ledger(doc_structure: DocumentStructure) -> Tuple[List[Dict[str, Any]], set]:
    """Build Requirement Coverage Ledger from explicit KPI catalogs and field mapping tables."""
    ledger: List[Dict[str, Any]] = []
    seen_keys = set()
    formula_only_inputs = set()

    explicit_measure_compacts = set()
    for ek in doc_structure.explicit_kpis or []:
        name = str(ek.get("name") or "").strip()
        if not name:
            continue
        compact = re.sub(r"[^a-z0-9]", "", to_pascal_case(name).casefold())
        explicit_measure_compacts.add(compact)
        key = f"KPI::{ek.get('kpi_id') or ''}::{compact}"
        if key not in seen_keys:
            seen_keys.add(key)
            ledger.append({
                "ledger_id": ek.get("kpi_id") or f"KPI_{len(ledger) + 1}",
                "name": name,
                "canonical_name": to_pascal_case(name),
                "expected_kind": "Measure",
                "formula": ek.get("formula", ""),
                "data_grain": ek.get("data_grain", ""),
                "source_sap_fields": ek.get("source_sap_fields") or [],
                "evidence": ek.get("evidence") or name,
            })

    for ek in doc_structure.explicit_kpis or []:
        for expr in (ek.get("formula") or "", ek.get("numerator") or "", ek.get("denominator") or ""):
            for tok in re.findall(r"\b([A-Za-z][A-Za-z0-9_]{2,})\b", str(expr)):
                c = re.sub(r"[^a-z0-9]", "", tok.casefold())
                if c not in explicit_measure_compacts:
                    formula_only_inputs.add(c)

    for em in doc_structure.explicit_field_mappings or []:
        name = str(em.get("name") or "").strip()
        if not name:
            continue
        compact = re.sub(r"[^a-z0-9]", "", to_pascal_case(name).casefold())
        role_low = str(em.get("role") or "").casefold()
        expected = "Measure" if ("measure" in role_low or "kpi" in role_low) else "Dimension"
        key = f"MAP::{expected}::{compact}"
        if key not in seen_keys:
            seen_keys.add(key)
            ledger.append({
                "ledger_id": f"MAP_{len(ledger) + 1}",
                "name": name,
                "canonical_name": to_pascal_case(name),
                "expected_kind": expected,
                "sap_table": em.get("sap_table", ""),
                "sap_field": em.get("sap_field", ""),
                "evidence": em.get("evidence") or name,
            })

    return ledger, formula_only_inputs


def _is_unmapped_marker(value: Optional[str]) -> bool:
    if not value:
        return True
    norm = str(value).replace(" ", "").casefold()
    return norm in {"", "requiresvalidation", "unmapped", "none", "tbd"} or "requiresvalidation" in norm


def _merge_req_ids(
    existing_ids: Optional[List[str]],
    existing_single: Optional[str],
    new_ids: Optional[List[str]],
    new_single: Optional[str],
) -> Tuple[Optional[str], List[str]]:
    """Merge requirement provenance IDs preserving order and setting first as canonical."""
    merged: List[str] = []
    for raw in list(existing_ids or []) + ([existing_single] if existing_single else []) + list(new_ids or []) + ([new_single] if new_single else []):
        val = str(raw or "").strip()
        if val and val not in merged:
            merged.append(val)
    return (merged[0] if merged else None), merged


def _merge_metadata(existing_meta: Optional[Dict[str, Any]], new_meta: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Merge structured field metadata (such as aging_intervals) without dropping values."""
    out = dict(existing_meta or {})
    for k, v in (new_meta or {}).items():
        if isinstance(v, list):
            prev = list(out.get(k) or []) if isinstance(out.get(k), list) else []
            out[k] = list(dict.fromkeys(prev + v))
        elif k not in out or out[k] in (None, "", []):
            out[k] = v
    return out


def _candidate_to_dict(cand: SemanticFieldCandidate) -> Dict[str, Any]:
    first_id, req_ids = _merge_req_ids(cand.source_requirement_ids, cand.source_requirement_id, None, None)
    return {
        "name": cand.name,
        "label": cand.concept or cand.name,
        "concept": cand.concept or cand.name,
        "semantic_type": cand.semantic_type,
        "classification": cand.classification,
        "sap_table": cand.suggested_sap_table or "",
        "sap_field": cand.suggested_sap_field or "",
        "cds_view": cand.suggested_cds_view or "",
        "cds_field": cand.suggested_cds_field or "",
        "aggregation": cand.aggregation,
        "currency_or_unit": cand.currency_or_unit,
        "formula": cand.formula,
        "numerator": cand.numerator,
        "denominator": cand.denominator,
        "data_grain": cand.data_grain,
        "kpi_id": cand.kpi_id,
        "scope": cand.scope,
        "source_sap_fields": list(cand.source_sap_fields or []),
        "business_aliases": list(cand.variants or [cand.name]),
        "underlying_concepts": list(cand.underlying_concepts or []),
        "calculation_approach": cand.calculation_approach,
        "origin": cand.origin,
        "evidence": cand.evidence,
        "validation_note": cand.validation_note,
        "source_requirement_id": first_id,
        "source_requirement_ids": req_ids,
        "req_number": cand.req_number,
        "source_sheet": cand.source_sheet,
        "source_row_number": cand.source_row_number,
        "metadata": dict(cand.metadata or {}),
        "verification_status": cand.verification_status,
    }


def _dict_to_candidate(entry: Dict[str, Any], *, is_measure: bool) -> SemanticFieldCandidate:
    primary_cat_str = str(entry.get("primary_category") or "")
    primary_cat = _PRIMARY_TO_ENUM.get(
        primary_cat_str,
        SemanticCategory.BUSINESS_MEASURE if is_measure else SemanticCategory.BUSINESS_DIMENSION,
    )
    sap_table = entry.get("sap_table") or None
    if _is_unmapped_marker(sap_table):
        sap_table = None
    sap_field = entry.get("sap_field") or None
    if _is_unmapped_marker(sap_field):
        sap_field = None
    cds_view = entry.get("cds_view") or None
    if _is_unmapped_marker(cds_view) or "requires cds discovery" in str(cds_view).casefold():
        cds_view = None
    cds_field = entry.get("cds_field") or None
    if _is_unmapped_marker(cds_field):
        cds_field = None

    aliases = list(dict.fromkeys([str(a) for a in (entry.get("business_aliases") or [entry["name"]]) if str(a).strip()]))
    raw_status = entry.get("verification_status")
    if isinstance(raw_status, MetadataVerificationStatus):
        ver_status = raw_status
    else:
        ver_status = MetadataVerificationStatus.REQUIRES_VALIDATION

    first_id, req_ids = _merge_req_ids(
        entry.get("source_requirement_ids"),
        entry.get("source_requirement_id"),
        None,
        None,
    )
    return SemanticFieldCandidate(
        name=entry["name"],
        concept=str(entry.get("label") or entry.get("concept") or entry["name"]),
        semantic_type="MEASURE" if is_measure else "DIMENSION",
        classification=str(entry.get("classification") or ("Measure" if is_measure else "Dimension")),
        primary_category=primary_cat,
        suggested_sap_table=sap_table,
        suggested_sap_field=sap_field,
        suggested_cds_view=cds_view,
        suggested_cds_field=cds_field,
        aggregation=entry.get("aggregation"),
        currency_or_unit=entry.get("currency_or_unit"),
        formula=entry.get("formula"),
        numerator=entry.get("numerator"),
        denominator=entry.get("denominator"),
        data_grain=entry.get("data_grain"),
        kpi_id=entry.get("kpi_id"),
        scope=str(entry.get("scope") or "In-Scope"),
        source_sap_fields=list(entry.get("source_sap_fields") or []),
        variants=aliases or [entry["name"]],
        underlying_concepts=list(entry.get("underlying_concepts") or []),
        calculation_approach=str(entry.get("calculation_approach") or entry.get("formula") or ""),
        origin=str(entry.get("origin") or "deterministic"),
        evidence=str(entry.get("evidence") or entry["name"]),
        validation_note=str(entry.get("validation_note") or ""),
        source_requirement_id=first_id,
        source_requirement_ids=req_ids,
        req_number=entry.get("req_number"),
        source_sheet=entry.get("source_sheet"),
        source_row_number=entry.get("source_row_number"),
        metadata=dict(entry.get("metadata") or {}),
        verification_status=ver_status,
    )


def validate_and_clean_semantics(
    *,
    domain: str,
    entities: List[str],
    detected_tables: List[str],
    measure_candidates: List[SemanticFieldCandidate],
    dimension_candidates: List[SemanticFieldCandidate],
    document_structure: DocumentStructure,
    analytical_requirements_input: Optional[List[SemanticFieldCandidate]] = None,
) -> SemanticValidationResult:
    """Execute 11-category semantic classification, cross-domain cleanup, deduplication, and ledger audit."""
    ledger, formula_only_inputs = _build_requirement_coverage_ledger(document_structure)

    ledger_by_compact: Dict[str, Dict[str, Any]] = {}
    for l_item in ledger:
        ledger_by_compact.setdefault(re.sub(r"[^a-z0-9]", "", l_item["canonical_name"].casefold()), l_item)
        ledger_by_compact.setdefault(re.sub(r"[^a-z0-9]", "", l_item["name"].casefold()), l_item)

    text_blob = f"{domain} {' '.join(entities)} {' '.join(detected_tables)} {(document_structure.in_scope_text or '')[:4000]}".casefold()
    table_set = {str(t).upper() for t in detected_tables}
    explicit_sales = bool(table_set & {"VBAK", "VBAP", "VBRK", "VBRP", "TVKO", "KNA1"}) or bool(
        re.search(r"\b(sales\s+order|order[- ]to[- ]cash|o2c|billing\s+document|sold[- ]to)\b", text_blob)
    )
    explicit_proc = bool(table_set & {"EKKO", "EKPO", "EKBE", "EKET", "EBAN", "LFA1"}) or bool(
        re.search(r"\b(purchase\s+order|purchasing|procurement|\bp2p\b|procure[- ]to[- ]pay|supplier|vendor)\b", text_blob)
    )
    is_proc_primary = explicit_proc and not explicit_sales
    is_sales_primary = explicit_sales and not explicit_proc

    removed_invalid_items: List[Dict[str, str]] = []
    reclassified_items: List[Dict[str, str]] = []
    technical_dependencies: List[Dict[str, Any]] = []
    config_parameters_classified: List[Dict[str, Any]] = []
    for cfg in document_structure.configuration_parameters or []:
        if isinstance(cfg, dict):
            config_parameters_classified.append({
                "name": to_pascal_case(cfg.get("parameter") or "") or cfg.get("parameter", ""),
                "raw": cfg.get("parameter", ""),
                "value": cfg.get("value", ""),
                "primary_category": "ConfigurationParameter",
                "reason": "Document configuration parameter table/section entry.",
            })

    def _ar_req_type(cls_label: str, name_val: str) -> str:
        cl = (cls_label or "").casefold()
        nk = re.sub(r"[^a-z0-9]", "", (name_val or "").casefold())
        if "rank" in cl or nk.startswith(("top", "bottom")) or "ranking" in nk:
            return "Ranking Requirement"
        if "drill" in cl or "drilldown" in nk:
            return "Drill-Down Requirement"
        if "filter" in cl or nk.startswith("filterby") or nk == "analyzeactivecustomersonly":
            return "Filter"
        if "currentvspriorperiod" in nk or "currentversuspriorperiod" in nk:
            return "Period Comparison"
        if "agingbucket" in nk:
            return "Aging Analysis"
        if "monitoropencleared" in nk:
            return "Monitoring Requirement"
        if "by" in nk and any(nk.startswith(p) for p in ("spendby", "revenueby", "salesby", "marginby", "costby", "ordersby")):
            return "Analytical Breakdown"
        return "Analytical Requirement"

    def _upsert_analytical_req(
        ar_list: List[Dict[str, Any]],
        ar_index: Dict[str, int],
        entry: Dict[str, Any],
    ) -> None:
        raw_ar_name = str(entry.get("name") or "").strip()
        if not raw_ar_name:
            return
        key = re.sub(r"[^a-z0-9]", "", raw_ar_name.casefold())
        if key in {
            "currentvspriorperiod",
            "currentvspriorperiods",
            "comparecurrentvspriorperiod",
            "comparecurrentvspriorperiods",
            "currentversuspriorperiod",
            "currentversuspriorperiods",
        }:
            raw_ar_name = "CurrentVsPriorPeriod"
            key = "currentvspriorperiod"
        first_id, req_ids = _merge_req_ids(
            entry.get("source_requirement_ids"),
            entry.get("source_requirement_id"),
            None,
            None,
        )
        domains_in = list(dict.fromkeys([
            str(d) for d in (entry.get("domains") or ([entry.get("domain")] if entry.get("domain") else []))
            if d
        ]))
        if key in ar_index:
            cur = ar_list[ar_index[key]]
            cur_first, cur_ids = _merge_req_ids(
                cur.get("source_requirement_ids"),
                cur.get("source_requirement_id"),
                req_ids,
                first_id,
            )
            cur["source_requirement_id"] = cur_first
            cur["source_requirement_ids"] = cur_ids
            cur_doms = list(dict.fromkeys(list(cur.get("domains") or []) + domains_in))
            if cur_doms:
                cur["domains"] = cur_doms
                if not cur.get("domain"):
                    cur["domain"] = cur_doms[0]
            if entry.get("aging_intervals"):
                cur["aging_intervals"] = list(dict.fromkeys(list(cur.get("aging_intervals") or []) + list(entry["aging_intervals"])))
            for list_key in ("related_kpis", "related_dimensions"):
                if entry.get(list_key):
                    cur[list_key] = list(dict.fromkeys(list(cur.get(list_key) or []) + list(entry[list_key])))
            for k_fill in (
                "original_text", "requirement_type", "kpi_conditions", "evidence", "validation_note",
                "sap_table", "sap_field", "suggested_sap_table", "suggested_sap_field",
                "ranking_details", "drill_down_details", "comparison_details", "filter_details",
                "req_number", "source_sheet", "source_row_number",
            ):
                if entry.get(k_fill) and not cur.get(k_fill):
                    cur[k_fill] = entry[k_fill]
            return

        rec = dict(entry)
        rec["name"] = raw_ar_name
        rec["primary_category"] = "AnalyticalRequirement"
        rec["classification"] = rec.get("classification") or _ar_req_type(str(rec.get("requirement_type") or ""), raw_ar_name)
        rec["requirement_type"] = rec.get("requirement_type") or _ar_req_type(str(rec.get("classification") or ""), raw_ar_name)
        rec["original_text"] = rec.get("original_text") or rec.get("evidence") or raw_ar_name
        rec["source_requirement_id"] = first_id
        rec["source_requirement_ids"] = req_ids
        rec["domains"] = domains_in
        if domains_in and not rec.get("domain"):
            rec["domain"] = domains_in[0]
        rec.setdefault("aging_intervals", [])
        rec.setdefault("related_kpis", [])
        rec.setdefault("related_dimensions", [])
        rec.setdefault("kpi_conditions", "")
        rec.setdefault("validation_note", "")
        rec.setdefault("verification_status", MetadataVerificationStatus.REQUIRES_VALIDATION.value)
        ar_index[key] = len(ar_list)
        ar_list.append(rec)

    analytical_requirements: List[Dict[str, Any]] = []
    ar_index: Dict[str, int] = {}
    for ar in (analytical_requirements_input or []):
        ar_meta = dict(ar.metadata or {})
        _upsert_analytical_req(
            analytical_requirements,
            ar_index,
            {
                "name": ar.name,
                "original_text": ar_meta.get("original_text") or ar.concept or ar.evidence or ar.name,
                "classification": ar.classification,
                "requirement_type": ar_meta.get("requirement_type") or _ar_req_type(ar.classification, ar.name),
                "sap_table": ar.suggested_sap_table or "",
                "sap_field": ar.suggested_sap_field or "",
                "suggested_sap_table": ar.suggested_sap_table,
                "suggested_sap_field": ar.suggested_sap_field,
                "evidence": ar.evidence,
                "validation_note": ar.validation_note,
                "source_requirement_id": ar.source_requirement_id,
                "source_requirement_ids": list(ar.source_requirement_ids or []),
                "req_number": ar.req_number,
                "source_sheet": ar.source_sheet,
                "source_row_number": ar.source_row_number,
                "domain": ar_meta.get("domain"),
                "domains": list(ar_meta.get("domains") or []),
                "kpi_conditions": str(ar_meta.get("kpi_conditions") or ""),
                "related_kpis": list(ar_meta.get("related_kpis") or []),
                "related_dimensions": list(ar_meta.get("related_dimensions") or []),
                "ranking_details": ar_meta.get("ranking_details"),
                "drill_down_details": ar_meta.get("drill_down_details"),
                "comparison_details": ar_meta.get("comparison_details"),
                "filter_details": ar_meta.get("filter_details"),
                "aging_intervals": list(ar_meta.get("aging_intervals") or []),
                "verification_status": (
                    ar.verification_status.value
                    if isinstance(ar.verification_status, MetadataVerificationStatus)
                    else str(ar.verification_status or MetadataVerificationStatus.REQUIRES_VALIDATION.value)
                ),
            },
        )
    optional_requirements: List[Dict[str, Any]] = [
        {"name": o, "primary_category": "AnalyticalRequirement", "scope": "Optional", "source": "Document Optional Section"}
        for o in (document_structure.optional_extensions or [])
    ]
    external_requirements: List[Dict[str, Any]] = [
        {"name": e, "primary_category": "ExternalRequirement", "source": "Document External Dependency"}
        for e in (document_structure.external_dependencies or [])
    ]
    unresolved_items: List[Dict[str, Any]] = []

    work_items: List[Tuple[str, Dict[str, Any]]] = []
    for m in measure_candidates:
        work_items.append(("Measure", _candidate_to_dict(m)))
    for d in dimension_candidates:
        work_items.append(("Dimension", _candidate_to_dict(d)))

    consolidated_measures: Dict[str, Dict[str, Any]] = {}
    consolidated_dimensions: Dict[str, Dict[str, Any]] = {}
    merge_tracker: Dict[str, Dict[str, Any]] = {}
    seen_other_keys = set()

    def _variant_dedup_key(canonical_name: str, entry: Dict[str, Any], primary_cat: str) -> str:
        base = re.sub(r"[^a-z0-9]", "", canonical_name.casefold())
        if primary_cat in {"BusinessMeasure", "CalculatedMeasure"}:
            formula_sig = re.sub(r"\s+", "", str(entry.get("formula") or "").casefold())
            grain_sig = re.sub(r"[^a-z0-9]", "", str(entry.get("data_grain") or "").casefold())
            kpi_sig = re.sub(r"[^a-z0-9]", "", str(entry.get("kpi_id") or "").casefold())
            if formula_sig or grain_sig or kpi_sig:
                return f"{base}||{kpi_sig}||{formula_sig}||{grain_sig}"
        else:
            grain_sig = re.sub(r"[^a-z0-9]", "", str(entry.get("data_grain") or "").casefold())
            if grain_sig and grain_sig not in {"requiresvalidation", "dimension"}:
                return f"{base}||{grain_sig}"
        return base

    for orig_role, item in work_items:
        raw_name = str(item.get("name") or "").strip()
        evidence = str(item.get("evidence") or "").strip()
        scope_text = str(item.get("scope") or "").casefold()

        compact_raw = re.sub(r"[^a-z0-9]", "", raw_name.casefold())
        compact_pascal = re.sub(r"[^a-z0-9]", "", to_pascal_case(raw_name).casefold())
        ledger_entry = ledger_by_compact.get(compact_pascal) or ledger_by_compact.get(compact_raw)
        in_ledger = ledger_entry is not None
        ledger_role = ledger_entry["expected_kind"] if ledger_entry else ""

        if any(tok in scope_text for tok in ("optional", "phase 2", "future", "nice to have")):
            optional_requirements.append({
                "name": to_pascal_case(raw_name),
                "primary_category": "AnalyticalRequirement",
                "scope": "Optional",
                "reason": f"Marked optional in document scope ({item.get('scope')}).",
            })
            continue

        upper_code = raw_name.upper()
        sap_table = str(item.get("sap_table") or "").strip()
        sap_field = str(item.get("sap_field") or "").strip()
        ddic_spec = DDIC_FIELD_SEMANTICS.get(upper_code)
        resolved_aliases = list(dict.fromkeys([raw_name] + (item.get("business_aliases") or [])))

        if ddic_spec:
            resolved_name = ddic_spec["name"]
            has_doc_field = bool(sap_field and not _is_unmapped_marker(sap_field) and item.get("origin") == "document_explicit")
            if not has_doc_field:
                if is_proc_primary and ddic_spec.get("sap_field_pur"):
                    sap_table, sap_field = ddic_spec["sap_table_pur"], ddic_spec["sap_field_pur"]
                    if not item.get("currency_or_unit") and ddic_spec.get("currency_or_unit_pur"):
                        item["currency_or_unit"] = ddic_spec["currency_or_unit_pur"]
                elif is_sales_primary and ddic_spec.get("sap_field_sd"):
                    sap_table, sap_field = ddic_spec["sap_table_sd"], ddic_spec["sap_field_sd"]
                    if not item.get("currency_or_unit") and ddic_spec.get("currency_or_unit_sd"):
                        item["currency_or_unit"] = ddic_spec["currency_or_unit_sd"]
                else:
                    if _is_unmapped_marker(sap_table):
                        sap_table = ddic_spec.get("sap_table", ddic_spec.get("sap_table_pur", ""))
                    if _is_unmapped_marker(sap_field):
                        sap_field = ddic_spec.get("sap_field", ddic_spec.get("sap_field_pur", ""))
            if not item.get("aggregation") and ddic_spec.get("aggregation"):
                item["aggregation"] = ddic_spec["aggregation"]
            if ddic_spec.get("note") and not item.get("validation_note"):
                item["validation_note"] = ddic_spec["note"]
        else:
            resolved_name = SEMANTIC_SYNONYM_GROUPS.get(compact_raw) or to_pascal_case(raw_name)

        compact_resolved = re.sub(r"[^a-z0-9]", "", resolved_name.casefold())

        # Cross-domain leakage guard (Sales vs Procurement)
        if not in_ledger and is_proc_primary and compact_resolved in SALES_ONLY_CONCEPTS:
            removed_invalid_items.append({
                "name": resolved_name,
                "original_role": orig_role,
                "primary_category": "InvalidExtraction",
                "reason": "Cross-domain Sales concept excluded because the requirement is procurement-focused.",
            })
            continue
        if not in_ledger and is_sales_primary and compact_resolved in PROCUREMENT_ONLY_CONCEPTS:
            removed_invalid_items.append({
                "name": resolved_name,
                "original_role": orig_role,
                "primary_category": "InvalidExtraction",
                "reason": "Cross-domain Procurement concept excluded because the requirement is sales-focused.",
            })
            continue

        # Clear misbound Sales SAP fields inside Procurement docs
        if is_proc_primary and sap_field and any(t in sap_field.upper() for t in ("VBAK.", "VBAP.", "VBRK.", "VBRP.", "TVKO.", "KNA1.")):
            if compact_resolved == "netamount":
                sap_table, sap_field, item["currency_or_unit"] = "EKPO", "EKPO.NETWR", "EKKO.WAERS"
            elif compact_resolved in {"orderquantity", "purchaseorderquantity"}:
                sap_table, sap_field, item["currency_or_unit"] = "EKPO", "EKPO.MENGE", "EKPO.MEINS"
            elif compact_resolved == "companycode":
                sap_table, sap_field = "EKKO / T001", "EKKO.BUKRS / T001.BUKRS"
            elif compact_resolved in {"material", "product"}:
                sap_table, sap_field = "MARA / EKPO", "MARA.MATNR / EKPO.MATNR"
            elif compact_resolved == "plant":
                sap_table, sap_field = "EKPO / MARC", "EKPO.WERKS / MARC.WERKS"
            elif compact_resolved == "documentcurrency":
                sap_table, sap_field = "EKKO", "EKKO.WAERS"
            else:
                sap_table, sap_field = "", ""

        primary_cat, cat_reason = classify_eleven_way(
            resolved_name,
            sap_field=sap_field,
            current_role=item.get("classification") or orig_role,
            evidence=evidence,
            scope=scope_text,
            formula=str(item.get("formula") or ""),
            formula_only_inputs=formula_only_inputs,
            in_ledger=in_ledger,
            ledger_role=ledger_role,
        )

        if primary_cat in {"InvalidExtraction", "ImplementationNote"}:
            removed_invalid_items.append({
                "name": raw_name,
                "original_role": orig_role,
                "primary_category": primary_cat,
                "reason": cat_reason,
            })
            continue

        if primary_cat == "ExternalRequirement":
            if resolved_name.casefold() not in seen_other_keys:
                seen_other_keys.add(resolved_name.casefold())
                external_requirements.append({"name": resolved_name, "primary_category": "ExternalRequirement", "reason": cat_reason})
            reclassified_items.append({"name": resolved_name, "from_role": orig_role, "to_role": "ExternalRequirement", "reason": cat_reason})
            continue

        if primary_cat == "ConfigurationParameter":
            if resolved_name.casefold() not in seen_other_keys:
                seen_other_keys.add(resolved_name.casefold())
                config_parameters_classified.append({"name": resolved_name, "primary_category": "ConfigurationParameter", "sap_field": sap_field or "RequiresValidation", "reason": cat_reason})
            reclassified_items.append({"name": resolved_name, "from_role": orig_role, "to_role": "ConfigurationParameter", "reason": cat_reason})
            continue

        if primary_cat == "CalculationDependency":
            if resolved_name.casefold() not in seen_other_keys:
                seen_other_keys.add(resolved_name.casefold())
                technical_dependencies.append({"name": resolved_name, "primary_category": "CalculationDependency", "sap_table": sap_table or "RequiresValidation", "sap_field": sap_field or "RequiresValidation", "reason": cat_reason})
            reclassified_items.append({"name": resolved_name, "from_role": orig_role, "to_role": "CalculationDependency", "reason": cat_reason})
            continue

        if primary_cat == "AnalyticalRequirement":
            item_meta = dict(item.get("metadata") or {})
            _upsert_analytical_req(
                analytical_requirements,
                ar_index,
                {
                    "name": resolved_name,
                    "original_text": item_meta.get("original_text") or item.get("concept") or item.get("evidence") or resolved_name,
                    "classification": item.get("classification") or "Analytical Requirement",
                    "requirement_type": item_meta.get("requirement_type") or _ar_req_type(str(item.get("classification") or ""), resolved_name),
                    "sap_table": sap_table or "",
                    "sap_field": sap_field or "",
                    "suggested_sap_table": sap_table or None,
                    "suggested_sap_field": sap_field or None,
                    "evidence": evidence or raw_name,
                    "validation_note": item.get("validation_note") or cat_reason,
                    "source_requirement_id": item.get("source_requirement_id"),
                    "source_requirement_ids": list(item.get("source_requirement_ids") or []),
                    "req_number": item.get("req_number"),
                    "source_sheet": item.get("source_sheet"),
                    "source_row_number": item.get("source_row_number"),
                    "domain": item_meta.get("domain"),
                    "domains": list(item_meta.get("domains") or []),
                    "kpi_conditions": str(item_meta.get("kpi_conditions") or ""),
                    "related_kpis": list(item_meta.get("related_kpis") or []),
                    "related_dimensions": list(item_meta.get("related_dimensions") or []),
                    "ranking_details": item_meta.get("ranking_details"),
                    "drill_down_details": item_meta.get("drill_down_details"),
                    "comparison_details": item_meta.get("comparison_details"),
                    "filter_details": item_meta.get("filter_details"),
                    "aging_intervals": list(item_meta.get("aging_intervals") or []),
                    "verification_status": MetadataVerificationStatus.REQUIRES_VALIDATION.value,
                },
            )
            reclassified_items.append({"name": resolved_name, "from_role": orig_role, "to_role": "AnalyticalRequirement", "reason": cat_reason})
            continue

        if primary_cat == "UnresolvedItem":
            if resolved_name.casefold() not in seen_other_keys:
                seen_other_keys.add(resolved_name.casefold())
                unresolved_items.append({
                    "name": resolved_name,
                    "primary_category": "UnresolvedItem",
                    "original_role": orig_role,
                    "sap_field": sap_field or "RequiresValidation",
                    "reason": cat_reason,
                    "source_requirement_id": item.get("source_requirement_id"),
                })
            reclassified_items.append({"name": resolved_name, "from_role": orig_role, "to_role": "UnresolvedItem", "reason": cat_reason})
            continue

        is_measure_target = primary_cat in {"BusinessMeasure", "CalculatedMeasure"}
        display_cls = {
            "BusinessMeasure": "Measure",
            "CalculatedMeasure": "Calculated Measure",
            "BusinessDimension": "Dimension",
            "TimeDimension": "Time Dimension",
            "TechnicalDimension": (
                item.get("classification")
                if item.get("classification") in {"Currency Dimension", "Unit of Measure Dimension", "Technical Dimension"}
                else "Technical Dimension"
            ),
        }[primary_cat]

        if orig_role == "Measure" and not is_measure_target:
            reclassified_items.append({"name": resolved_name, "from_role": item.get("classification") or "Measure", "to_role": primary_cat, "reason": cat_reason})
        elif orig_role == "Dimension" and is_measure_target:
            reclassified_items.append({"name": resolved_name, "from_role": item.get("classification") or "Dimension", "to_role": primary_cat, "reason": cat_reason})

        cleaned_entry = {
            **item,
            "name": resolved_name,
            "primary_category": primary_cat,
            "classification": display_cls,
            "sap_table": sap_table,
            "sap_field": sap_field,
            "business_aliases": resolved_aliases,
            "evidence": evidence or raw_name,
        }

        target_pool = consolidated_measures if is_measure_target else consolidated_dimensions
        dedup_key = _variant_dedup_key(resolved_name, cleaned_entry, primary_cat)

        if dedup_key in target_pool:
            existing = target_pool[dedup_key]
            existing_aliases = existing.setdefault("business_aliases", [existing["name"]])
            for al in resolved_aliases:
                if al and al not in existing_aliases:
                    existing_aliases.append(al)
            if _is_unmapped_marker(existing.get("sap_field")) and not _is_unmapped_marker(sap_field):
                existing["sap_field"] = sap_field
                existing["sap_table"] = sap_table
            merged_first, merged_ids = _merge_req_ids(
                existing.get("source_requirement_ids"),
                existing.get("source_requirement_id"),
                cleaned_entry.get("source_requirement_ids"),
                cleaned_entry.get("source_requirement_id"),
            )
            existing["source_requirement_id"] = merged_first
            existing["source_requirement_ids"] = merged_ids
            existing["metadata"] = _merge_metadata(existing.get("metadata"), cleaned_entry.get("metadata"))
            for k_meta in ("formula", "numerator", "denominator", "kpi_id", "aggregation", "currency_or_unit", "data_grain", "req_number", "source_sheet", "source_row_number"):
                if cleaned_entry.get(k_meta) and not existing.get(k_meta):
                    existing[k_meta] = cleaned_entry[k_meta]

            tr = merge_tracker.setdefault(dedup_key, {
                "canonical_name": existing["name"],
                "merged_aliases": [existing["name"]],
                "technical_fields": [],
                "reason": f"Equivalent business concept, formula, and grain consolidated into '{existing['name']}'.",
            })
            if raw_name not in tr["merged_aliases"]:
                tr["merged_aliases"].append(raw_name)
            if not _is_unmapped_marker(sap_field) and sap_field not in tr["technical_fields"]:
                tr["technical_fields"].append(sap_field)
        else:
            target_pool[dedup_key] = cleaned_entry
            if ddic_spec and raw_name != resolved_name:
                merge_tracker[dedup_key] = {
                    "canonical_name": resolved_name,
                    "merged_aliases": [resolved_name, raw_name],
                    "technical_fields": [sap_field] if not _is_unmapped_marker(sap_field) else [],
                    "reason": f"Normalized SAP technical code '{raw_name}' to '{resolved_name}'.",
                }

    # Requirement Coverage Ledger reconciliation & restoration
    covered_compacts = (
        {re.sub(r"[^a-z0-9]", "", v["name"].casefold()) for v in consolidated_measures.values()}
        | {re.sub(r"[^a-z0-9]", "", v["name"].casefold()) for v in consolidated_dimensions.values()}
        | {re.sub(r"[^a-z0-9]", "", str(x.get("name") or "").casefold()) for x in (technical_dependencies + config_parameters_classified + analytical_requirements + external_requirements)}
    )
    for v in list(consolidated_measures.values()) + list(consolidated_dimensions.values()):
        for al in v.get("business_aliases") or []:
            covered_compacts.add(re.sub(r"[^a-z0-9]", "", str(al).casefold()))

    restored_kpis: List[str] = []
    restored_dims: List[str] = []
    for l_item in ledger:
        canon = l_item["canonical_name"]
        canon_compact = re.sub(r"[^a-z0-9]", "", canon.casefold())
        raw_compact = re.sub(r"[^a-z0-9]", "", l_item["name"].casefold())
        if canon_compact not in covered_compacts and raw_compact not in covered_compacts:
            sf_list = l_item.get("source_sap_fields") or []
            sf_str = l_item.get("sap_field") or (", ".join(sf_list) if isinstance(sf_list, list) else "")
            st_str = l_item.get("sap_table") or (" / ".join(dict.fromkeys(s.split(".", 1)[0] for s in sf_list if "." in s)) if sf_list else "")
            if l_item["expected_kind"] == "Measure":
                pcat = "CalculatedMeasure" if l_item.get("formula") else "BusinessMeasure"
                consolidated_measures[f"restored::{canon_compact}::{l_item['ledger_id']}"] = {
                    "name": canon,
                    "label": l_item["name"],
                    "kpi_id": l_item["ledger_id"],
                    "primary_category": pcat,
                    "classification": "Calculated Measure" if pcat == "CalculatedMeasure" else "Measure",
                    "sap_table": st_str,
                    "sap_field": sf_str,
                    "formula": l_item.get("formula", ""),
                    "data_grain": l_item.get("data_grain", ""),
                    "business_aliases": [canon, l_item["name"]],
                    "origin": "restored_from_ledger",
                    "evidence": l_item["evidence"],
                }
                restored_kpis.append(canon)
            else:
                pcat, _ = classify_eleven_way(canon, sap_field=sf_str, ledger_role="Dimension", in_ledger=True)
                if pcat in {"BusinessMeasure", "CalculatedMeasure"}:
                    pcat = "BusinessDimension"
                consolidated_dimensions[f"restored::{canon_compact}::{l_item['ledger_id']}"] = {
                    "name": canon,
                    "label": l_item["name"],
                    "primary_category": pcat,
                    "classification": "Time Dimension" if pcat == "TimeDimension" else "Dimension",
                    "sap_table": st_str,
                    "sap_field": sf_str,
                    "business_aliases": [canon, l_item["name"]],
                    "origin": "restored_from_ledger",
                    "evidence": l_item["evidence"],
                }
                restored_dims.append(canon)
            covered_compacts.add(canon_compact)

    def _post_deduplicate(items: List[Dict[str, Any]], pool_kind: str) -> List[Dict[str, Any]]:
        deduped: List[Dict[str, Any]] = []
        distinct_role_qualifiers = {
            "ordered", "received", "invoiced", "requested", "confirmed", "actual",
            "schedule", "poline", "document", "company", "global", "sold", "ship", "payer", "bill",
            "price", "amount", "gross", "net", "open", "delayed", "completed", "cancelled",
        }

        def _norm_formula(f_val: Any) -> str:
            return re.sub(r"\s+", "", str(f_val or "").casefold())

        def _norm_grain(g_val: Any) -> str:
            g = re.sub(r"[^a-z0-9]", "", str(g_val or "").casefold())
            return "" if g in {"requiresvalidation", "dimension"} else g

        def _richness_score(e: Dict[str, Any]) -> Tuple[int, int, int, int, int]:
            return (
                1 if e.get("kpi_id") else 0,
                1 if e.get("formula") else 0,
                len(str(e.get("formula") or "")),
                1 if "document" in str(e.get("origin") or "").casefold() else 0,
                1 if not _is_unmapped_marker(e.get("sap_field")) else 0,
            )

        def _is_same_req_yoy_prose_dup(a: Dict[str, Any], b: Dict[str, Any], na: str, fa: str, fb: str) -> bool:
            if na != "yoygrowth":
                return False
            ra = str(a.get("source_requirement_id") or a.get("req_number") or "")
            rb = str(b.get("source_requirement_id") or b.get("req_number") or "")
            if ra != rb:
                return False
            yoy_markers = ("%changevspreviousyear", "yoy", "yearoveryear", "metric_current_period", "previousyear")
            return any(m in fa for m in yoy_markers) and any(m in fb for m in yoy_markers)

        def _can_merge(a: Dict[str, Any], b: Dict[str, Any]) -> Optional[str]:
            na = re.sub(r"[^a-z0-9]", "", str(a.get("name") or "").casefold())
            nb = re.sub(r"[^a-z0-9]", "", str(b.get("name") or "").casefold())
            fa, fb = _norm_formula(a.get("formula")), _norm_formula(b.get("formula"))
            ga, gb = _norm_grain(a.get("data_grain")), _norm_grain(b.get("data_grain"))
            ka, kb = str(a.get("kpi_id") or "").casefold(), str(b.get("kpi_id") or "").casefold()

            if (ga and gb and ga != gb) or (ka and kb and ka != kb):
                return None
            if fa and fb and fa != fb:
                if na == nb and _is_same_req_yoy_prose_dup(a, b, na, fa, fb):
                    return "Duplicate YoYGrowth entry for same requirement consolidated (canonical formula preserved)"
                return None

            if na == nb:
                return "Canonical business concept with non-conflicting formula and grain"

            sfa = str(a.get("sap_field") or "").strip().upper()
            sfb = str(b.get("sap_field") or "").strip().upper()
            if (
                sfa
                and sfb
                and sfa == sfb
                and "REQUIRES" not in sfa
                and "/" not in sfa
                and str(a.get("aggregation") or "") == str(b.get("aggregation") or "")
            ):
                toks_a = {t.casefold() for t in _split_camel_tokens(a.get("name", ""))} & distinct_role_qualifiers
                toks_b = {t.casefold() for t in _split_camel_tokens(b.get("name", ""))} & distinct_role_qualifiers
                if toks_a != toks_b and (toks_a or toks_b):
                    return None
                return f"Duplicate {pool_kind} sharing identical SAP field ({sfa}), role, and grain"
            return None

        for cand in items:
            merged_into = None
            merge_reason = ""
            for idx, existing in enumerate(deduped):
                reason = _can_merge(existing, cand)
                if reason:
                    merged_into = idx
                    merge_reason = reason
                    break

            if merged_into is not None:
                existing = deduped[merged_into]
                if _richness_score(cand) > _richness_score(existing):
                    primary, secondary = dict(cand), existing
                else:
                    primary, secondary = dict(existing), cand
                aliases = list(dict.fromkeys(
                    (primary.get("business_aliases") or [primary["name"]])
                    + [secondary["name"]]
                    + (secondary.get("business_aliases") or [])
                ))
                primary["business_aliases"] = aliases
                merged_first, merged_ids = _merge_req_ids(
                    primary.get("source_requirement_ids"),
                    primary.get("source_requirement_id"),
                    secondary.get("source_requirement_ids"),
                    secondary.get("source_requirement_id"),
                )
                primary["source_requirement_id"] = merged_first
                primary["source_requirement_ids"] = merged_ids
                primary["metadata"] = _merge_metadata(primary.get("metadata"), secondary.get("metadata"))
                for k_meta in ("formula", "numerator", "denominator", "kpi_id", "aggregation", "currency_or_unit", "data_grain", "evidence", "req_number", "source_sheet", "source_row_number"):
                    if secondary.get(k_meta) and not primary.get(k_meta):
                        primary[k_meta] = secondary[k_meta]
                if _is_unmapped_marker(primary.get("sap_field")) and not _is_unmapped_marker(secondary.get("sap_field")):
                    primary["sap_field"] = secondary["sap_field"]
                    primary["sap_table"] = secondary.get("sap_table", primary.get("sap_table"))
                deduped[merged_into] = primary

                cname_key = re.sub(r"[^a-z0-9]", "", primary["name"].casefold())
                tr = merge_tracker.setdefault(f"post::{cname_key}", {
                    "canonical_name": primary["name"],
                    "merged_aliases": [primary["name"]],
                    "technical_fields": [],
                    "reason": merge_reason,
                })
                for al_m in (secondary["name"], primary["name"]):
                    if al_m not in tr["merged_aliases"]:
                        tr["merged_aliases"].append(al_m)
                if not _is_unmapped_marker(primary.get("sap_field")) and primary["sap_field"] not in tr["technical_fields"]:
                    tr["technical_fields"].append(primary["sap_field"])
            else:
                deduped.append(cand)
        return deduped

    raw_measures = _post_deduplicate(list(consolidated_measures.values()), "measure")
    raw_dimensions = _post_deduplicate(list(consolidated_dimensions.values()), "dimension")

    clean_measures: List[SemanticFieldCandidate] = []
    for m in raw_measures:
        if _is_concatenated_text(m.get("name", "")) or m.get("primary_category") not in {"BusinessMeasure", "CalculatedMeasure"}:
            removed_invalid_items.append({
                "name": m.get("name", ""),
                "original_role": "Measure",
                "primary_category": "InvalidExtraction",
                "reason": "Blocked by final validation gate (concatenated text or invalid measure category).",
            })
        else:
            clean_measures.append(_dict_to_candidate(m, is_measure=True))

    clean_dimensions: List[SemanticFieldCandidate] = []
    for d in raw_dimensions:
        if _is_concatenated_text(d.get("name", "")) or d.get("primary_category") not in {"BusinessDimension", "TimeDimension", "TechnicalDimension"}:
            removed_invalid_items.append({
                "name": d.get("name", ""),
                "original_role": "Dimension",
                "primary_category": "InvalidExtraction",
                "reason": "Blocked by final validation gate (concatenated text or invalid dimension category).",
            })
        else:
            clean_dimensions.append(_dict_to_candidate(d, is_measure=False))

    merged_duplicates = [v for v in merge_tracker.values() if len(v["merged_aliases"]) > 1]

    kpi_ledger = [x for x in ledger if x["expected_kind"] == "Measure"]
    dim_ledger = [x for x in ledger if x["expected_kind"] == "Dimension"]
    missing_kpis = [x["canonical_name"] for x in kpi_ledger if re.sub(r"[^a-z0-9]", "", x["canonical_name"].casefold()) not in covered_compacts]
    missing_dims = [x["canonical_name"] for x in dim_ledger if re.sub(r"[^a-z0-9]", "", x["canonical_name"].casefold()) not in covered_compacts]

    unmapped_fields = [
        {
            "name": c.name,
            "role": c.primary_category.value,
            "reason": c.validation_note or "No direct SAP technical mapping found; requires SAP metadata validation.",
        }
        for c in (clean_measures + clean_dimensions)
        if _is_unmapped_marker(c.suggested_sap_field)
    ]

    coverage_report = {
        "total_explicit_kpis": len(kpi_ledger),
        "covered_explicit_kpis": len(kpi_ledger) - len(missing_kpis),
        "restored_explicit_kpis": restored_kpis,
        "missing_explicit_kpis": missing_kpis,
        "total_explicit_dimensions": len(dim_ledger),
        "covered_explicit_dimensions": len(dim_ledger) - len(missing_dims),
        "restored_explicit_dimensions": restored_dims,
        "missing_explicit_dimensions": missing_dims,
        "unmapped_fields": unmapped_fields,
        "domain_supported": is_known_sap_domain(domain),
        "invariant_checks": {
            "no_dimensions_in_measures": all(m.primary_category in {SemanticCategory.BUSINESS_MEASURE, SemanticCategory.CALCULATED_MEASURE} for m in clean_measures),
            "no_measures_in_dimensions": all(d.primary_category in {SemanticCategory.BUSINESS_DIMENSION, SemanticCategory.TIME_DIMENSION, SemanticCategory.TECHNICAL_DIMENSION} for d in clean_dimensions),
            "all_explicit_kpis_preserved": len(missing_kpis) == 0,
        },
        "ledger_entries": ledger,
    }

    logger.info(
        "Semantic validation completed (domain='%s', measures=%d, dimensions=%d, removed=%d, merged=%d, unresolved=%d)",
        domain,
        len(clean_measures),
        len(clean_dimensions),
        len(removed_invalid_items),
        len(merged_duplicates),
        len(unresolved_items),
    )

    return SemanticValidationResult(
        validated_measures=clean_measures,
        validated_dimensions=clean_dimensions,
        technical_dependencies=technical_dependencies,
        configuration_parameters=config_parameters_classified,
        analytical_requirements=analytical_requirements,
        external_requirements=external_requirements,
        optional_requirements=optional_requirements,
        reclassified_items=reclassified_items,
        removed_invalid_items=removed_invalid_items,
        merged_duplicates=merged_duplicates,
        unresolved_items=unresolved_items,
        requirement_coverage_report=coverage_report,
    )
