"""SAP Semantic & Technical Field Mapping Engine (suggestions only).

Adapted from ADLC ``orchestrator/sap_semantic_mapper.py`` with strict standalone
boundaries:
- Proposes business-to-SAP semantic mappings (tables, fields, candidate CDS
  views, join paths, 7-way classification, and DiscoveryFieldType mapping).
- NEVER queries ADLC's database path and NEVER labels dictionary/heuristic
  suggestions as verified. All authoritative verification lives exclusively in
  ``sap_metadata_validator.py``.
- Enforces SAP domain isolation so Sales defaults never leak into Procurement
  or unrelated domains.
- Clean DAG dependency: imports ``dimension_extractor`` and ``semantic_validator``.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from src.services.requirement_intelligence.models import (
    DiscoveryFieldType,
    MetadataVerificationStatus,
    SemanticBlueprint,
    SemanticCategory,
    SemanticFieldCandidate,
)

logger = logging.getLogger("sap_cds_platform.requirement_intelligence.sap_semantic_mapper")

# Entity name -> primary / supporting SAP DDIC tables
ENTITY_TO_TABLES: Dict[str, List[str]] = {
    "sales orders": ["VBAK", "VBAP"],
    "sales order": ["VBAK", "VBAP"],
    "vbak": ["VBAK"],
    "vbap": ["VBAP"],
    "vbak/vbap": ["VBAK", "VBAP"],
    "billing document": ["VBRK", "VBRP"],
    "billing documents": ["VBRK", "VBRP"],
    "vbrp": ["VBRP", "VBRK"],
    "vbrk": ["VBRK", "VBRP"],
    "journal entry / gl": ["ACDOCA"],
    "acdoca": ["ACDOCA"],
    "material ledger": ["MATERIAL_LEDGER"],
    "customer / business partner": ["KNA1", "BUT000"],
    "customer master": ["KNA1", "BUT000"],
    "kna1": ["KNA1"],
    "but000": ["BUT000"],
    "product / material": ["MARA", "MAKT"],
    "mara": ["MARA", "MAKT"],
    "makt": ["MAKT"],
    "company code": ["T001"],
    "t001": ["T001"],
    "sales organization": ["TVKO"],
    "tvko": ["TVKO"],
    "purchase orders": ["EKKO", "EKPO"],
    "purchase order": ["EKKO", "EKPO"],
    "purchasing": ["EKKO", "EKPO"],
    "ekko": ["EKKO"],
    "ekpo": ["EKPO"],
    "ekbe": ["EKBE"],
    "purchasing history": ["EKBE"],
    "purchase requisition": ["EBAN"],
    "purchase requisitions": ["EBAN"],
    "eban": ["EBAN"],
    "supplier": ["LFA1"],
    "suppliers": ["LFA1"],
    "supplier master": ["LFA1"],
    "vendor": ["LFA1"],
    "vendors": ["LFA1"],
    "lfa1": ["LFA1"],
    "accounting document": ["BKPF", "BSEG"],
    "bkpf": ["BKPF"],
    "bseg": ["BSEG"],
    "gl account": ["SKA1"],
    "ska1": ["SKA1"],
    "delivery": ["LIKP", "LIPS"],
    "deliveries": ["LIKP", "LIPS"],
    "delivery documents": ["LIKP", "LIPS"],
    "likp": ["LIKP"],
    "lips": ["LIPS"],
    "material document": ["MATDOC"],
    "inventory": ["MATDOC", "MBEW"],
    "matdoc": ["MATDOC"],
    "marc": ["MARC"],
    "mbew": ["MBEW"],
    "eket": ["EKET"],
    "qals": ["QALS"],
    "qave": ["QAVE"],
    "qmel": ["QMEL"],
    "afko": ["AFKO"],
    "afpo": ["AFPO"],
    "aufk": ["AUFK"],
    "resb": ["RESB"],
    "afih": ["AFIH"],
    "equi": ["EQUI"],
    "iflot": ["IFLOT"],
    "csks": ["CSKS"],
    "cepc": ["CEPC"],
}

# Known business concept -> suggested SAP technical mapping (always REQUIRES_VALIDATION)
BUSINESS_CONCEPT_MAPPINGS: Dict[str, Dict[str, Any]] = {
    "revenue": {
        "name": "Revenue",
        "label": "Revenue",
        "classification": "Measure",
        "sap_table": "VBRP / ACDOCA",
        "sap_field": "VBRP.NETWR / ACDOCA.HSL",
        "cds_view": None,
        "cds_field": None,
        "aggregation": "SUM",
        "currency_or_unit": "VBRK.WAERK / ACDOCA.RHCUR",
        "ambiguous": True,
        "validation_note": "Ambiguous mapping: confirm Revenue source — billed net value (VBRP.NETWR) vs posted GL revenue (ACDOCA.HSL filtered by revenue RACCT).",
    },
    "salesvolume": {
        "name": "SalesVolume",
        "label": "Sales Volume",
        "classification": "Measure",
        "sap_table": "VBRP / VBAP",
        "sap_field": "VBRP.FKIMG / VBAP.KWMENG",
        "cds_view": None,
        "cds_field": None,
        "aggregation": "SUM",
        "currency_or_unit": "VBRP.VRKME / VBAP.VRKME",
        "ambiguous": True,
        "validation_note": "Ambiguous mapping: confirm whether Sales Volume means invoiced quantity (VBRP.FKIMG) or ordered quantity (VBAP.KWMENG).",
    },
    "orderintake": {
        "name": "OrderIntake",
        "label": "Order Intake",
        "classification": "Measure",
        "sap_table": "VBAP / VBAK",
        "sap_field": "VBAP.NETWR",
        "cds_view": "I_SalesOrderItem",
        "cds_field": "NetAmount",
        "aggregation": "SUM",
        "currency_or_unit": "VBAP.WAERK / VBAK.WAERK",
        "validation_note": "Confirm item (VBAP.NETWR) vs header (VBAK.NETWR) grain and exclusion rules for rejected items (VBAP.ABGRU).",
    },
    "grossmargin": {
        "name": "GrossMargin",
        "label": "Gross Margin",
        "classification": "Calculated Measure",
        "sap_table": "VBRP / ACDOCA",
        "sap_field": "VBRP.NETWR - (VBRP.WAVWR / ACDOCA.HSL [COGS])",
        "cds_view": None,
        "cds_field": None,
        "aggregation": "FORMULA",
        "currency_or_unit": "VBRK.WAERK / ACDOCA.RHCUR",
        "formula": "Gross Margin = Revenue - COGS; Gross Margin % = (Revenue - COGS) / Revenue * 100",
        "ambiguous": True,
        "validation_note": "Ambiguous mapping: confirm COGS source (VBRP.WAVWR vs ACDOCA.HSL COGS accounts vs Material Ledger actual costing).",
    },
    "yoygrowth": {
        "name": "YoYGrowth",
        "label": "YoY Growth",
        "classification": "Calculated Measure",
        "sap_table": "VBRK / ACDOCA / VBAK",
        "sap_field": "Current Period KPI vs Prior Year Period KPI",
        "cds_view": None,
        "cds_field": None,
        "aggregation": "FORMULA",
        "currency_or_unit": "%",
        "formula": "((Metric_Current_Period - Metric_Prior_Year_Period) / Metric_Prior_Year_Period) * 100",
        "ambiguous": True,
        "validation_note": "Confirm base metric for YoY comparison and calendar vs fiscal period basis.",
    },
    "netamount": {
        "name": "NetAmount",
        "label": "Net Amount",
        "classification": "Measure",
        "sap_table": "VBAP / VBRP",
        "sap_field": "VBAP.NETWR / VBRP.NETWR",
        "cds_view": "I_SalesOrderItem",
        "cds_field": "NetAmount",
        "aggregation": "SUM",
        "currency_or_unit": "VBAP.WAERK / VBRK.WAERK",
    },
    "totalnetamount": {
        "name": "TotalNetAmount",
        "label": "Total Net Amount",
        "classification": "Measure",
        "sap_table": "VBAK / VBRK",
        "sap_field": "VBAK.NETWR / VBRK.NETWR",
        "cds_view": "I_SalesOrder",
        "cds_field": "TotalNetAmount",
        "aggregation": "SUM",
        "currency_or_unit": "VBAK.WAERK / VBRK.WAERK",
    },
    "orderquantity": {
        "name": "OrderQuantity",
        "label": "Order Quantity",
        "classification": "Measure",
        "sap_table": "VBAP",
        "sap_field": "VBAP.KWMENG",
        "cds_view": "I_SalesOrderItem",
        "cds_field": "OrderQuantity",
        "aggregation": "SUM",
        "currency_or_unit": "VBAP.VRKME",
    },
    "purchaseorderquantity": {
        "name": "OrderQuantity",
        "label": "Purchase Order Quantity",
        "classification": "Measure",
        "sap_table": "EKPO",
        "sap_field": "EKPO.MENGE",
        "cds_view": "I_PurchaseOrderItemAPI01",
        "cds_field": "OrderQuantity",
        "aggregation": "SUM",
        "currency_or_unit": "EKPO.MEINS",
    },
    "netordervalue": {
        "name": "NetAmount",
        "label": "Net Order Value",
        "classification": "Measure",
        "sap_table": "EKPO",
        "sap_field": "EKPO.NETWR",
        "cds_view": "I_PurchaseOrderItemAPI01",
        "cds_field": "NetAmount",
        "aggregation": "SUM",
        "currency_or_unit": "EKKO.WAERS",
    },
    "companycode": {
        "name": "CompanyCode",
        "label": "Company Code",
        "classification": "Dimension",
        "sap_table": "ACDOCA / VBRK / VBAK / EKKO / T001",
        "sap_field": "T001.BUKRS",
        "cds_view": "I_CompanyCode",
        "cds_field": "CompanyCode",
    },
    "salesorg": {
        "name": "SalesOrg",
        "label": "Sales Organization",
        "classification": "Dimension",
        "sap_table": "VBAK / VBRK / TVKO",
        "sap_field": "VBAK.VKORG",
        "cds_view": "I_SalesOrganization",
        "cds_field": "SalesOrganization",
    },
    "salesorganization": {
        "name": "SalesOrg",
        "label": "Sales Organization",
        "classification": "Dimension",
        "sap_table": "VBAK / VBRK / TVKO",
        "sap_field": "VBAK.VKORG",
        "cds_view": "I_SalesOrganization",
        "cds_field": "SalesOrganization",
    },
    "purchasingorganization": {
        "name": "PurchasingOrganization",
        "label": "Purchasing Organization",
        "classification": "Dimension",
        "sap_table": "EKKO",
        "sap_field": "EKKO.EKORG",
        "cds_view": "I_PurchasingOrganization",
        "cds_field": "PurchasingOrganization",
    },
    "purchasinggroup": {
        "name": "PurchasingGroup",
        "label": "Purchasing Group",
        "classification": "Dimension",
        "sap_table": "EKKO",
        "sap_field": "EKKO.EKGRP",
        "cds_view": "I_PurchasingGroup",
        "cds_field": "PurchasingGroup",
    },
    "supplier": {
        "name": "Supplier",
        "label": "Supplier / Vendor",
        "classification": "Dimension",
        "sap_table": "EKKO / LFA1",
        "sap_field": "EKKO.LIFNR",
        "cds_view": "I_Supplier",
        "cds_field": "Supplier",
    },
    "vendor": {
        "name": "Supplier",
        "label": "Supplier / Vendor",
        "classification": "Dimension",
        "sap_table": "EKKO / LFA1",
        "sap_field": "EKKO.LIFNR",
        "cds_view": "I_Supplier",
        "cds_field": "Supplier",
    },
    "purchaseorder": {
        "name": "PurchaseOrder",
        "label": "Purchase Order",
        "classification": "Dimension",
        "sap_table": "EKKO / EKPO",
        "sap_field": "EKKO.EBELN",
        "cds_view": "I_PurchaseOrderAPI01",
        "cds_field": "PurchaseOrder",
    },
    "purchaseorderitem": {
        "name": "PurchaseOrderItem",
        "label": "Purchase Order Item",
        "classification": "Dimension",
        "sap_table": "EKPO",
        "sap_field": "EKPO.EBELP",
        "cds_view": "I_PurchaseOrderItemAPI01",
        "cds_field": "PurchaseOrderItem",
    },
    "product": {
        "name": "Product",
        "label": "Product / Material",
        "classification": "Dimension",
        "sap_table": "MARA / VBAP / VBRP / EKPO / ACDOCA",
        "sap_field": "MARA.MATNR",
        "cds_view": "I_Product",
        "cds_field": "Product",
    },
    "material": {
        "name": "Product",
        "label": "Product / Material",
        "classification": "Dimension",
        "sap_table": "MARA / VBAP / VBRP / EKPO / ACDOCA",
        "sap_field": "MARA.MATNR",
        "cds_view": "I_Product",
        "cds_field": "Product",
    },
    "customer": {
        "name": "Customer",
        "label": "Customer / Sold-To Party",
        "classification": "Dimension",
        "sap_table": "KNA1 / VBAK / VBRK / ACDOCA",
        "sap_field": "KNA1.KUNNR",
        "cds_view": "I_Customer",
        "cds_field": "Customer",
    },
    "salesorder": {
        "name": "SalesOrder",
        "label": "Sales Order",
        "classification": "Dimension",
        "sap_table": "VBAK / VBAP",
        "sap_field": "VBAK.VBELN",
        "cds_view": "I_SalesOrder",
        "cds_field": "SalesOrder",
    },
    "salesorderitem": {
        "name": "SalesOrderItem",
        "label": "Sales Order Item",
        "classification": "Dimension",
        "sap_table": "VBAP",
        "sap_field": "VBAP.POSNR",
        "cds_view": "I_SalesOrderItem",
        "cds_field": "SalesOrderItem",
    },
    "billingdocument": {
        "name": "BillingDocument",
        "label": "Billing Document",
        "classification": "Dimension",
        "sap_table": "VBRK / VBRP",
        "sap_field": "VBRK.VBELN",
        "cds_view": "I_BillingDocument",
        "cds_field": "BillingDocument",
    },
    "period": {
        "name": "Period",
        "label": "Period (Time Dimension)",
        "classification": "Time Dimension",
        "sap_table": "ACDOCA / VBRK / VBAK",
        "sap_field": "ACDOCA.GJAHR + ACDOCA.POPER / VBRK.FKDAT / VBAK.ERDAT",
        "cds_view": None,
        "cds_field": None,
        "ambiguous": True,
        "validation_note": "Ambiguous time grain: confirm Fiscal Year/Period (ACDOCA.GJAHR+POPER) vs Billing Date (VBRK.FKDAT) vs Order Creation Date (VBAK.ERDAT).",
    },
    "creationdate": {
        "name": "OrderCreationDate",
        "label": "Creation Date",
        "classification": "Time Dimension",
        "sap_table": "VBAK",
        "sap_field": "VBAK.ERDAT",
        "cds_view": "I_SalesOrder",
        "cds_field": "CreationDate",
    },
    "postingdate": {
        "name": "PostingDate",
        "label": "Posting Date",
        "classification": "Time Dimension",
        "sap_table": "ACDOCA / BKPF",
        "sap_field": "ACDOCA.BUDAT",
        "cds_view": "I_JournalEntryItem",
        "cds_field": "PostingDate",
    },
    "billingdate": {
        "name": "BillingDate",
        "label": "Billing Date",
        "classification": "Time Dimension",
        "sap_table": "VBRK",
        "sap_field": "VBRK.FKDAT",
        "cds_view": "I_BillingDocument",
        "cds_field": "BillingDocumentDate",
    },
    "fiscalyear": {
        "name": "FiscalYear",
        "label": "Fiscal Year",
        "classification": "Time Dimension",
        "sap_table": "ACDOCA",
        "sap_field": "ACDOCA.GJAHR",
        "cds_view": "I_JournalEntryItem",
        "cds_field": "FiscalYear",
    },
    "filterbycompanycode": {
        "name": "FilterByCompanyCode",
        "label": "Filter by Company Code",
        "classification": "Filter",
        "target_dimension": "CompanyCode",
        "sap_table": "ACDOCA / VBRK / VBAK / T001",
        "sap_field": "T001.BUKRS",
        "cds_view": "I_CompanyCode",
        "cds_field": "CompanyCode",
    },
    "filterbycustomer": {
        "name": "FilterByCustomer",
        "label": "Filter by Customer",
        "classification": "Filter",
        "target_dimension": "Customer",
        "sap_table": "KNA1 / VBAK / VBRK / ACDOCA",
        "sap_field": "KNA1.KUNNR",
        "cds_view": "I_Customer",
        "cds_field": "Customer",
    },
    "filterbycustomerandcompanycode": {
        "name": "FilterByCustomerAndCompanyCode",
        "label": "Filter by Customer and Company Code",
        "classification": "Filter",
        "target_dimension": "Customer, CompanyCode",
        "sap_table": "ACDOCA / VBRK / KNA1 / T001",
        "sap_field": None,
        "validation_note": "Combined filter requirement on Customer and CompanyCode; validate exact target view fields.",
    },
    "analyzeactivecustomersonly": {
        "name": "AnalyzeActiveCustomersOnly",
        "label": "Analyze Active Customers Only",
        "classification": "Filter",
        "sap_table": None,
        "sap_field": None,
        "validation_note": "Scope/filter requirement restricting analysis to active customers only; confirm active-customer rule/indicator in S/4HANA.",
    },
    "category": {
        "name": "Category",
        "label": "Category / Material Group",
        "classification": "Dimension",
        "sap_table": "MARA / EKPO",
        "sap_field": "MARA.MATKL",
        "cds_view": None,
        "cds_field": None,
        "ambiguous": True,
        "validation_note": "Ambiguous mapping: confirm Category source (Material Group MARA.MATKL / ProductGroup vs Purchasing Category).",
    },
    "topproducts": {
        "name": "TopProducts",
        "label": "Top Products Ranking",
        "classification": "Ranking Requirement",
        "ranked_dimension": "Product",
        "ranking_metric": "Revenue / SalesVolume",
        "sap_table": "VBRP / VBAP / MARA",
        "sap_field": "MATNR ranked by VBRP.NETWR / VBRP.FKIMG",
    },
    "topcustomers": {
        "name": "TopCustomers",
        "label": "Top Customers Ranking",
        "classification": "Ranking Requirement",
        "ranked_dimension": "Customer",
        "ranking_metric": "Revenue / OrderIntake",
        "sap_table": "VBAK / VBRK / KNA1",
        "sap_field": "KUNNR ranked by VBRP.NETWR / VBAP.NETWR",
    },
    "drilldownfromsummarytoinvoicelevel": {
        "name": "DrillDownFromSummaryToInvoiceLevel",
        "label": "Drill-Down: Summary -> Invoice Level",
        "classification": "Drill-Down Requirement",
        "drill_path": "Summary (CompanyCode / SalesOrg) -> Customer / Product -> Sales Order -> Billing Document",
        "sap_table": "T001 -> TVKO -> VBAK/VBAP -> VBRK/VBRP",
        "sap_field": "BUKRS -> VKORG -> VBAK.VBELN -> VBRK.VBELN",
    },
    "customerrevenue": {
        "name": "CustomerRevenue",
        "label": "Customer Revenue",
        "classification": "Measure",
        "sap_table": "VBRP / ACDOCA",
        "sap_field": "VBRP.NETWR / ACDOCA.HSL",
        "aggregation": "SUM",
        "currency_or_unit": "VBRK.WAERK / ACDOCA.RHCUR",
        "ambiguous": True,
        "validation_note": "Confirm Customer Revenue source (billed net value VBRP.NETWR vs posted GL revenue ACDOCA.HSL) and customer key.",
    },
    "profitability": {
        "name": "Profitability",
        "label": "Profitability",
        "classification": "Calculated Measure",
        "sap_table": "VBRP / ACDOCA",
        "sap_field": None,
        "aggregation": "FORMULA",
        "ambiguous": True,
        "validation_note": "Formula definition required: confirm profitability definition (e.g., Gross Profit = Revenue - COGS vs Margin %).",
    },
    "averageordervalue": {
        "name": "AverageOrderValue",
        "label": "Average Order Value",
        "classification": "Calculated Measure",
        "sap_table": "VBAK / VBRP",
        "sap_field": None,
        "aggregation": "FORMULA",
        "formula": "Aggregated Revenue / Distinct Order Count",
        "ambiguous": True,
        "validation_note": "Requires verified Revenue measure and SalesOrder header key for #COUNT_DISTINCT (not ordinary FORMULA_AVERAGE).",
    },
    "repeatpurchase": {
        "name": "RepeatPurchase",
        "label": "Repeat Purchase",
        "classification": "Calculated Measure",
        "sap_table": None,
        "sap_field": None,
        "aggregation": "FORMULA",
        "ambiguous": True,
        "validation_note": "Requires explicit business definition and operands (e.g., repeat customer count vs total active customers over a defined period).",
    },
    "openorders": {
        "name": "OpenOrders",
        "label": "Open Orders",
        "classification": "Measure",
        "sap_table": "VBAK / VBAP",
        "sap_field": None,
        "ambiguous": True,
        "validation_note": "Confirm whether Open Orders is an order count or open order amount, and specify open-status criteria.",
    },
    "channel": {
        "name": "Channel",
        "label": "Distribution Channel",
        "classification": "Dimension",
        "sap_table": "VBAK / VBRK",
        "sap_field": "VBAK.VTWEG / VBRK.VTWEG",
        "cds_view": "I_DistributionChannel",
        "cds_field": "DistributionChannel",
    },
    "distributionchannel": {
        "name": "DistributionChannel",
        "label": "Distribution Channel",
        "classification": "Dimension",
        "sap_table": "VBAK / VBRK",
        "sap_field": "VBAK.VTWEG / VBRK.VTWEG",
        "cds_view": "I_DistributionChannel",
        "cds_field": "DistributionChannel",
    },
    "customergroup": {
        "name": "CustomerGroup",
        "label": "Customer Group",
        "classification": "Dimension",
        "sap_table": "KNVV / VBAK",
        "sap_field": "KNVV.KDGRP",
    },
    "region": {
        "name": "Region",
        "label": "Region",
        "classification": "Dimension",
        "sap_table": "KNA1 / T005S",
        "sap_field": "KNA1.REGIO",
    },
    "businesspartner": {
        "name": "BusinessPartner",
        "label": "Business Partner",
        "classification": "Dimension",
        "sap_table": "BUT000",
        "sap_field": "BUT000.PARTNER",
        "cds_view": "I_BusinessPartner",
        "cds_field": "BusinessPartner",
    },
    "totalspend": {
        "name": "TotalSpend",
        "label": "Total Spend",
        "classification": "Measure",
        "sap_table": "EKPO / EKBE",
        "sap_field": "EKPO.NETWR",
        "aggregation": "SUM",
        "currency_or_unit": "EKKO.WAERS",
        "validation_note": "Confirm Total Spend source (PO net value EKPO.NETWR vs invoiced spend EKBE.WRBTR).",
    },
    "maverickspend": {
        "name": "MaverickSpend",
        "label": "Maverick Spend",
        "classification": "Measure",
        "sap_table": "EKPO / EBAN",
        "sap_field": None,
        "ambiguous": True,
        "validation_note": "Confirm Maverick Spend rule (e.g., PO spend without contract/requisition reference or off-catalog spend).",
    },
    "pocompliance": {
        "name": "POCompliance",
        "label": "PO Compliance",
        "classification": "Calculated Measure",
        "sap_table": "EKKO / EKPO",
        "sap_field": None,
        "aggregation": "FORMULA",
        "ambiguous": True,
        "validation_note": "Confirm PO Compliance formula (e.g., Compliant PO Count or Spend / Total PO Count or Spend * 100).",
    },
    "spendbyvendor": {
        "name": "SpendByVendor",
        "label": "Spend by Vendor (Analytical Breakdown)",
        "classification": "Analytical Requirement",
        "sap_table": "EKKO / EKPO / LFA1",
        "sap_field": "EKPO.NETWR grouped by EKKO.LIFNR",
    },
    "spendbycategory": {
        "name": "SpendByCategory",
        "label": "Spend by Category (Analytical Breakdown)",
        "classification": "Analytical Requirement",
        "sap_table": "EKPO / MARA",
        "sap_field": "EKPO.NETWR grouped by MARA.MATKL",
    },
    "outstandingar": {
        "name": "OutstandingAR",
        "label": "Outstanding Accounts Receivable",
        "classification": "Measure",
        "sap_table": "ACDOCA / BSID",
        "sap_field": "ACDOCA.HSL",
        "aggregation": "SUM",
        "currency_or_unit": "ACDOCA.RHCUR",
        "ambiguous": True,
        "validation_note": "Confirm open AR balance criteria (account type KOART='D', clearing status AUGDT IS INITIAL or > P_KeyDate).",
    },
    "agingbucketanalysis": {
        "name": "AgingBucketAnalysis",
        "label": "Aging Bucket Analysis (Analytical Breakdown)",
        "classification": "Analytical Requirement",
        "sap_table": "ACDOCA / BSID",
        "sap_field": None,
        "validation_note": "Analytical breakdown grouping open AR amounts by derived aging buckets based on due/posting date and key date.",
    },
    "monitoropencleareditems": {
        "name": "MonitorOpenClearedItems",
        "label": "Monitor Open / Cleared Items",
        "classification": "Analytical Requirement",
        "sap_table": "ACDOCA",
        "sap_field": None,
        "validation_note": "Analytical requirement involving status and date conditions (PostingDate, ClearingDate/ClearingStatus, P_KeyDate).",
    },
    "agingbuckets": {
        "name": "AgingBuckets",
        "label": "Aging Buckets (Derived Dimension)",
        "classification": "Dimension",
        "sap_table": "ACDOCA",
        "sap_field": None,
        "validation_note": "Derived bucket dimension based on overdue days relative to key date (P_KeyDate).",
    },
    "agingbucket": {
        "name": "AgingBucket",
        "label": "Aging Bucket (Derived Dimension)",
        "classification": "Dimension",
        "sap_table": "ACDOCA",
        "sap_field": None,
        "validation_note": "Derived bucket dimension based on overdue days relative to key date (P_KeyDate).",
    },
    "openclearedstatus": {
        "name": "OpenClearedStatus",
        "label": "Open / Cleared Status",
        "classification": "Dimension",
        "sap_table": "ACDOCA",
        "sap_field": None,
        "validation_note": "Dimension/filter distinguishing open vs cleared accounting items.",
    },
    "days": {
        "name": "Days",
        "label": "Days (Aging / Time Attribute)",
        "classification": "Time Dimension",
        "sap_table": None,
        "sap_field": None,
        "validation_note": "Aging/time-related attribute; do not automatically aggregate as a standalone measure.",
    },
    "currentvspriorperiod": {
        "name": "CurrentVsPriorPeriod",
        "label": "Current vs Prior Period Comparison",
        "classification": "Analytical Requirement",
        "sap_table": None,
        "sap_field": None,
        "validation_note": "Time comparison requirement needing explicit base KPI, fiscal/calendar period basis, and period parameters.",
    },
    "currentvspriorperiods": {
        "name": "CurrentVsPriorPeriod",
        "label": "Current vs Prior Period Comparison",
        "classification": "Analytical Requirement",
        "sap_table": None,
        "sap_field": None,
        "validation_note": "Time comparison requirement needing explicit base KPI, fiscal/calendar period basis, and period parameters.",
    },
    "comparecurrentvspriorperiod": {
        "name": "CurrentVsPriorPeriod",
        "label": "Current vs Prior Period Comparison",
        "classification": "Analytical Requirement",
        "sap_table": None,
        "sap_field": None,
        "validation_note": "Time comparison requirement needing explicit base KPI, fiscal/calendar period basis, and period parameters.",
    },
    "comparecurrentvspriorperiods": {
        "name": "CurrentVsPriorPeriod",
        "label": "Current vs Prior Period Comparison",
        "classification": "Analytical Requirement",
        "sap_table": None,
        "sap_field": None,
        "validation_note": "Time comparison requirement needing explicit base KPI, fiscal/calendar period basis, and period parameters.",
    },
    "currentversuspriorperiod": {
        "name": "CurrentVsPriorPeriod",
        "label": "Current vs Prior Period Comparison",
        "classification": "Analytical Requirement",
        "sap_table": None,
        "sap_field": None,
        "validation_note": "Time comparison requirement needing explicit base KPI, fiscal/calendar period basis, and period parameters.",
    },
}

STANDARD_JOIN_CATALOG: List[Dict[str, Any]] = [
    {"left_table": "VBAK", "right_table": "VBAP", "join_type": "INNER JOIN", "on_condition": "VBAK.VBELN = VBAP.VBELN", "purpose": "Sales Order header to items", "verification_status": "REQUIRES_VALIDATION"},
    {"left_table": "VBAP", "right_table": "VBRP", "join_type": "LEFT OUTER JOIN", "on_condition": "VBAP.VBELN = VBRP.AUBEL AND VBAP.POSNR = VBRP.AUPOS", "purpose": "Sales Order items to Billing items", "verification_status": "REQUIRES_VALIDATION"},
    {"left_table": "VBRP", "right_table": "VBRK", "join_type": "INNER JOIN", "on_condition": "VBRP.VBELN = VBRK.VBELN", "purpose": "Billing items to header (FKDAT, BUKRS, VKORG, WAERK)", "verification_status": "REQUIRES_VALIDATION"},
    {"left_table": "VBRK", "right_table": "ACDOCA", "join_type": "LEFT OUTER JOIN", "on_condition": "VBRK.VBELN = ACDOCA.AWREF AND VBRK.BUKRS = ACDOCA.RBUKRS", "purpose": "Billing documents to Universal Journal (confirm RLDNR/AWTYP)", "verification_status": "REQUIRES_VALIDATION"},
    {"left_table": "VBAK / VBRK", "right_table": "KNA1", "join_type": "LEFT OUTER JOIN", "on_condition": "VBAK.KUNNR = KNA1.KUNNR (or VBRK.KUNAG = KNA1.KUNNR)", "purpose": "Customer master attributes", "verification_status": "REQUIRES_VALIDATION"},
    {"left_table": "VBAP / VBRP", "right_table": "MARA", "join_type": "LEFT OUTER JOIN", "on_condition": "VBAP.MATNR = MARA.MATNR (or VBRP.MATNR = MARA.MATNR)", "purpose": "Material master attributes", "verification_status": "REQUIRES_VALIDATION"},
    {"left_table": "MARA", "right_table": "MAKT", "join_type": "LEFT OUTER JOIN", "on_condition": "MARA.MATNR = MAKT.MATNR AND MAKT.SPRAS = sy-langu", "purpose": "Language-dependent material description", "verification_status": "REQUIRES_VALIDATION"},
    {"left_table": "VBRK / ACDOCA", "right_table": "T001", "join_type": "LEFT OUTER JOIN", "on_condition": "VBRK.BUKRS = T001.BUKRS (or ACDOCA.RBUKRS = T001.BUKRS)", "purpose": "Company Code master", "verification_status": "REQUIRES_VALIDATION"},
    {"left_table": "VBAK / VBRK", "right_table": "TVKO", "join_type": "LEFT OUTER JOIN", "on_condition": "VBAK.VKORG = TVKO.VKORG", "purpose": "Sales Organization master", "verification_status": "REQUIRES_VALIDATION"},
    {"left_table": "EKKO", "right_table": "EKPO", "join_type": "INNER JOIN", "on_condition": "EKKO.EBELN = EKPO.EBELN", "purpose": "Purchase Order header to items", "verification_status": "REQUIRES_VALIDATION"},
    {"left_table": "EKKO", "right_table": "LFA1", "join_type": "LEFT OUTER JOIN", "on_condition": "EKKO.LIFNR = LFA1.LIFNR", "purpose": "Supplier / Vendor master attributes", "verification_status": "REQUIRES_VALIDATION"},
    {"left_table": "EKKO", "right_table": "T001", "join_type": "LEFT OUTER JOIN", "on_condition": "EKKO.BUKRS = T001.BUKRS", "purpose": "Company Code master for Purchasing", "verification_status": "REQUIRES_VALIDATION"},
    {"left_table": "EKPO", "right_table": "EKBE", "join_type": "LEFT OUTER JOIN", "on_condition": "EKPO.EBELN = EKBE.EBELN AND EKPO.EBELP = EKBE.EBELP", "purpose": "PO items to GR/IR history", "verification_status": "REQUIRES_VALIDATION"},
    {"left_table": "EKPO", "right_table": "MARA", "join_type": "LEFT OUTER JOIN", "on_condition": "EKPO.MATNR = MARA.MATNR", "purpose": "Material master attributes for Purchasing", "verification_status": "REQUIRES_VALIDATION"},
    {"left_table": "EBAN", "right_table": "EKPO", "join_type": "LEFT OUTER JOIN", "on_condition": "EBAN.EBELN = EKPO.EBELN", "purpose": "Purchase Requisitions to Purchase Orders", "verification_status": "REQUIRES_VALIDATION"},
    {"left_table": "BKPF", "right_table": "BSEG", "join_type": "INNER JOIN", "on_condition": "BKPF.BUKRS = BSEG.BUKRS AND BKPF.BELNR = BSEG.BELNR AND BKPF.GJAHR = BSEG.GJAHR", "purpose": "Accounting document header to segments", "verification_status": "REQUIRES_VALIDATION"},
    {"left_table": "ACDOCA / BSEG", "right_table": "SKA1", "join_type": "LEFT OUTER JOIN", "on_condition": "ACDOCA.RACCT = SKA1.SAKNR", "purpose": "G/L Account master", "verification_status": "REQUIRES_VALIDATION"},
    {"left_table": "LIKP", "right_table": "LIPS", "join_type": "INNER JOIN", "on_condition": "LIKP.VBELN = LIPS.VBELN", "purpose": "Delivery header to items", "verification_status": "REQUIRES_VALIDATION"},
    {"left_table": "MATDOC", "right_table": "MARA", "join_type": "LEFT OUTER JOIN", "on_condition": "MATDOC.MATNR = MARA.MATNR", "purpose": "Material documents to Material master", "verification_status": "REQUIRES_VALIDATION"},
]

_KNOWN_TABLES = frozenset({
    "VBAK", "VBAP", "VBFA", "VBRK", "VBRP", "ACDOCA", "BKPF", "BSEG", "SKA1",
    "KNA1", "KNVV", "BUT000", "LFA1", "LFM1", "MARA", "MAKT", "MARC", "T001", "TVKO", "TVKOT",
    "LIKP", "LIPS", "EKKO", "EKPO", "EKBE", "EKET", "EBAN", "EINA", "EINE",
    "MATDOC", "MSEG", "MKPF", "MARD", "MBEW", "CKMLHD", "CKMLCR",
    "QMEL", "QMFE", "QALS", "QAVE", "AFKO", "AFPO", "AUFK", "RESB", "CRHD",
    "AFIH", "AFVC", "EQUI", "IFLOT", "CSKS", "CEPC", "COBK", "COEP",
})

_SALES_TABLES = frozenset({"VBAK", "VBAP", "VBFA", "VBRK", "VBRP", "TVKO", "LIKP", "LIPS"})


def split_top_level(text: str, separators: str = ",;|") -> List[str]:
    """Split text on top-level separators only (never breaking inside parentheses)."""
    if not text:
        return []
    parts: List[str] = []
    buf: List[str] = []
    depth = 0
    sep_set = set(separators)
    for ch in text:
        if ch in "([{":
            depth += 1
            buf.append(ch)
        elif ch in ")]}":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch in sep_set and depth == 0:
            item = "".join(buf).strip()
            if item:
                parts.append(item)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def parse_source_system_entities(raw_value: str) -> Tuple[List[str], List[str]]:
    """Parse ``Source System`` strings like ``SAP S/4HANA (ACDOCA, VBRP, VBAK/VBAP)`` cleanly."""
    clean_entities: List[str] = []
    detected_tables: List[str] = []

    for chunk in split_top_level(raw_value):
        paren_match = re.match(r"^(.*?)\(([^()]+)\)\s*$", chunk.strip())
        if paren_match:
            outer = paren_match.group(1).strip()
            inner = paren_match.group(2).strip()
            inner_items = split_top_level(inner)
            candidates = inner_items if inner_items else ([outer] if outer else [])
        else:
            candidates = [chunk.strip()]

        for cand in candidates:
            if not cand:
                continue
            if "/" in cand and all(re.fullmatch(r"[A-Za-z0-9_]{2,15}", p.strip()) for p in cand.split("/")):
                sub_parts = [p.strip().upper() for p in cand.split("/") if p.strip()]
            else:
                sub_parts = [cand]

            for sp in sub_parts:
                up = sp.upper()
                if up in _KNOWN_TABLES:
                    if up not in detected_tables:
                        detected_tables.append(up)
                    if up not in clean_entities:
                        clean_entities.append(up)
                elif sp not in clean_entities:
                    clean_entities.append(sp)

    return clean_entities, detected_tables


_CURRENT_VS_PRIOR_ALIASES = frozenset({
    "currentvspriorperiod",
    "currentvspriorperiods",
    "comparecurrentvspriorperiod",
    "comparecurrentvspriorperiods",
    "currentversuspriorperiod",
    "currentversuspriorperiods",
    "comparecurrentversuspriorperiod",
    "comparecurrentversuspriorperiods",
})


def canonicalize_analytical_requirement_name(label: str) -> str:
    """Normalize equivalent analytical requirement names (without affecting YoYGrowth)."""
    raw = str(label or "").strip()
    compact = re.sub(r"[^a-z0-9]", "", raw.casefold())
    if compact in _CURRENT_VS_PRIOR_ALIASES:
        return "CurrentVsPriorPeriod"
    if compact == "analyzeactivecustomersonly":
        return "AnalyzeActiveCustomersOnly"
    return raw


def classify_field_concept(label: str, declared_type: str = "") -> str:
    """Classify a concept into one of ADLC's 7 analytical categories."""
    raw = str(label or "").strip()
    compact = re.sub(r"[^a-z0-9]", "", raw.casefold())
    lower = raw.casefold()

    if compact in BUSINESS_CONCEPT_MAPPINGS:
        return BUSINESS_CONCEPT_MAPPINGS[compact]["classification"]

    if (
        re.search(r"\b(filter|where|restrict|only\s+for|scoped\s+to)\b", lower)
        or re.search(r"\b(?:analyze|analyse|include|show|report)\b.*\bonly\b", lower)
        or re.search(r"\bactive\s+customers?\s+only\b", lower)
        or compact.startswith("filterby")
        or compact == "analyzeactivecustomersonly"
    ):
        return "Filter"
    if re.search(r"\b(top\s*\d*|bottom\s*\d*|rank|ranking|highest|lowest)\b", lower) or compact.startswith(("top", "bottom")):
        return "Ranking Requirement"
    if re.search(r"\b(drill[- ]?down|drilldown|drill\s+to|summary\s+to|invoice\s+level|detail\s+level)\b", lower) or "drilldown" in compact:
        return "Drill-Down Requirement"
    if (
        compact in _CURRENT_VS_PRIOR_ALIASES
        or re.search(r"\b(?:spend|revenue|sales|margin|cost|orders)\s+by\s+[a-z]", lower)
        or re.search(r"^(?:spend|revenue|sales|margin|cost|orders)by[a-z]", compact)
        or any(k in compact for k in ("agingbucketanalysis", "monitoropencleared", "currentvspriorperiod", "currentversuspriorperiod"))
    ):
        return "Analytical Requirement"

    if compact in {"period", "fiscalyearperiod", "fiscyearper", "postingperiod", "fiscalperiod", "fiscalyear", "year", "month", "quarter", "week", "date", "days"} or any(
        k in lower for k in ("date", "period", "fiscal year", "month", "quarter", "posting date", "creation date", "billing date", "delivery date")
    ):
        if not any(t in lower for t in ("processing time", "lead time", "cycle time", "duration")):
            return "Time Dimension"

    if any(k in compact for k in ("customerrevenue", "totalspend", "maverickspend", "outstandingar", "profitability")):
        return "Calculated Measure" if "profitability" in compact else "Measure"

    if any(k in compact for k in (
        "companycode", "salesorg", "salesorganization", "distributionchannel", "channel", "division",
        "purchasingorg", "purchasingorganization", "purchasinggroup", "storagelocation",
        "product", "material", "customer", "soldtoparty", "shiptoparty", "billtoparty", "businesspartner",
        "customergroup", "supplier", "vendor", "plant", "costcenter", "profitcenter", "glaccount",
        "salesorder", "purchaseorder", "billingdocument", "accountingdocument",
        "inspectionlot", "productionorder", "maintenanceorder", "equipment",
        "currency", "waerk", "waers", "vrkme", "meins", "bukrs", "vkorg", "matnr", "kunnr", "vbeln", "posnr",
        "ebeln", "ebelp", "lifnr", "ekorg", "ekgrp", "lgort", "werks", "ordernumber", "documentnumber",
        "ordertype", "orderreason", "taxcode", "category", "classification", "status", "country", "region",
        "agingbucket", "openclearedstatus",
    )):
        return "Dimension"

    if any(k in compact for k in ("margin", "yoy", "growth", "variance", "ratio", "percentage", "pct", "rate", "average", "avg", "otif", "compliance", "repeatpurchase")) or "/" in raw or " - " in raw:
        return "Calculated Measure"

    sec = (declared_type or "").strip().upper()
    if sec in {"FILTER", "FILTERS"}:
        return "Filter"
    if sec in {"RANKING", "RANK"}:
        return "Ranking Requirement"
    if sec in {"DRILLDOWN", "DRILL_DOWN"}:
        return "Drill-Down Requirement"
    if sec in {"TIME", "TIME_DIMENSION"}:
        return "Time Dimension"
    if sec in {"DIMENSION", "DIMENSIONS", "ATTRIBUTE", "ATTRIBUTES"}:
        return "Dimension"

    if re.search(r"\b(revenue|salesvolume|orderintake|amount|quantity|qty|volume|price|spend|cost|profit|balance|debit|credit|count|score|tax|discount|weight|hours|days)\b", lower) or any(
        compact.endswith(suf) for suf in ("amount", "value", "quantity", "qty", "volume", "price", "cost", "spend", "count", "score", "total")
    ):
        return "Measure"

    if sec in {"MEASURE", "MEASURES", "METRIC", "METRICS", "KPI", "KPIS"}:
        return "Measure"

    return "Dimension"


def map_classification_to_discovery_type(
    classification: str = "",
    primary_category: Optional[SemanticCategory] = None,
    formula: Optional[str] = None,
    aggregation: Optional[str] = None,
) -> DiscoveryFieldType:
    """Map ADLC semantic classifications to ``CDSDiscoveryService`` ``DiscoveryFieldType``."""
    cls_low = (classification or "").strip().casefold()
    if cls_low in {"filter", "ranking requirement", "drill-down requirement"} or primary_category == SemanticCategory.ANALYTICAL_REQUIREMENT:
        return DiscoveryFieldType.FILTER_CONDITION
    if cls_low == "calculated measure" or primary_category == SemanticCategory.CALCULATED_MEASURE or formula:
        return DiscoveryFieldType.CALCULATED
    if cls_low == "measure" or primary_category == SemanticCategory.BUSINESS_MEASURE:
        if (aggregation or "").strip().upper() in {"SUM", "AVG", "COUNT", "MIN", "MAX"}:
            return DiscoveryFieldType.AGGREGATED
        return DiscoveryFieldType.DIRECT
    if cls_low == "time dimension" or primary_category == SemanticCategory.TIME_DIMENSION:
        return DiscoveryFieldType.DIRECT
    return DiscoveryFieldType.DIRECT


def _is_sales_only_mapping(known_spec: Dict[str, Any]) -> bool:
    tbl_str = str(known_spec.get("sap_table") or "").upper()
    tbl_tokens = set(re.findall(r"\b([A-Z0-9_]{3,15})\b", tbl_str))
    return bool(tbl_tokens & _SALES_TABLES) and not bool(
        tbl_tokens - _SALES_TABLES - {"ACDOCA", "T001", "MARA", "MAKT", "MATERIAL_LEDGER"}
    )


def build_sap_technical_blueprint(
    *,
    entities: List[str],
    detected_tables: List[str],
    extracted_fields: List[SemanticFieldCandidate],
    explicit_kpis: Optional[List[Dict[str, Any]]] = None,
    explicit_field_mappings: Optional[List[Dict[str, Any]]] = None,
    domain: str = "",
    domains: Optional[List[str]] = None,
) -> SemanticBlueprint:
    """Build an unverified ``SemanticBlueprint`` of SAP technical suggestions & joins."""
    explicit_kpis = explicit_kpis or []
    explicit_field_mappings = explicit_field_mappings or []

    table_set: List[str] = []
    for t in detected_tables:
        up = str(t or "").strip().upper()
        if up and up not in table_set:
            table_set.append(up)

    for em in explicit_field_mappings:
        tbl = str(em.get("sap_table") or "").strip().upper()
        if tbl and tbl not in table_set and re.fullmatch(r"[A-Z0-9_]{3,16}", tbl):
            table_set.append(tbl)

    for ek in explicit_kpis:
        for sf in ek.get("source_sap_fields") or []:
            if "." in str(sf):
                tbl = str(sf).split(".", 1)[0].strip().upper()
                if tbl and tbl not in table_set and re.fullmatch(r"[A-Z0-9_]{3,16}", tbl):
                    table_set.append(tbl)

    for ent in entities:
        low = str(ent or "").strip().lower()
        for key, mapped_tables in ENTITY_TO_TABLES.items():
            if key == low or key in low:
                for mt in mapped_tables:
                    if mt not in table_set:
                        table_set.append(mt)

    domain_lower = (domain or "").casefold()
    sales_domain_active = bool(set(table_set) & _SALES_TABLES) or any(
        tok in domain_lower for tok in ("sales", "order-to-cash", "o2c", "billing", "(sd)")
    )

    supporting_additions: List[str] = []
    if "VBRP" in table_set and "VBRK" not in table_set:
        supporting_additions.append("VBRK")
    if "VBAP" in table_set and "VBAK" not in table_set:
        supporting_additions.append("VBAK")
    if "EKPO" in table_set and "EKKO" not in table_set:
        supporting_additions.append("EKKO")
    if "BSEG" in table_set and "BKPF" not in table_set:
        supporting_additions.append("BKPF")
    if "LIPS" in table_set and "LIKP" not in table_set:
        supporting_additions.append("LIKP")

    all_tables = list(dict.fromkeys(table_set + supporting_additions))

    explicit_kpi_by_compact: Dict[str, Dict[str, Any]] = {}
    for ek in explicit_kpis:
        key = re.sub(r"[^a-z0-9]", "", str(ek.get("name") or "").casefold())
        if key:
            explicit_kpi_by_compact.setdefault(key, ek)

    explicit_map_by_compact: Dict[str, Dict[str, Any]] = {}
    for em in explicit_field_mappings:
        key = re.sub(r"[^a-z0-9]", "", str(em.get("name") or "").casefold())
        if key:
            explicit_map_by_compact.setdefault(key, em)

    measures: List[SemanticFieldCandidate] = []
    calculated_measures: List[SemanticFieldCandidate] = []
    dimensions: List[SemanticFieldCandidate] = []
    time_dimensions: List[SemanticFieldCandidate] = []
    filters: List[SemanticFieldCandidate] = []
    ranking_reqs: List[SemanticFieldCandidate] = []
    drill_reqs: List[SemanticFieldCandidate] = []
    detected_views: List[str] = []

    for item in extracted_fields:
        compact = re.sub(r"[^a-z0-9]", "", item.name.casefold())
        ek_raw = explicit_kpi_by_compact.get(compact) or {}
        ek = {} if (item.kpi_id and ek_raw.get("kpi_id") and item.kpi_id != ek_raw.get("kpi_id")) else ek_raw
        em = explicit_map_by_compact.get(compact) or {}

        classification = item.classification or classify_field_concept(item.concept or item.name, item.semantic_type)
        known_raw = BUSINESS_CONCEPT_MAPPINGS.get(compact, {})
        if known_raw and not sales_domain_active and _is_sales_only_mapping(known_raw):
            known: Dict[str, Any] = {}
        else:
            known = dict(known_raw)

        doc_sap_table = item.suggested_sap_table or em.get("sap_table") or None
        doc_sap_field = item.suggested_sap_field or em.get("sap_field") or None
        src_fields_list = list(item.source_sap_fields or ek.get("source_sap_fields") or [])
        if not doc_sap_field and src_fields_list:
            doc_sap_field = ", ".join(str(s) for s in src_fields_list if s)
            if not doc_sap_table and "." in str(src_fields_list[0]):
                doc_sap_table = " / ".join(dict.fromkeys(str(s).split(".", 1)[0] for s in src_fields_list if "." in str(s)))
        if doc_sap_field and "." in doc_sap_field and not doc_sap_table:
            doc_sap_table = doc_sap_field.split(".", 1)[0]

        resolved_table = doc_sap_table or known.get("sap_table") or None
        resolved_field = doc_sap_field or known.get("sap_field") or None
        resolved_cds_view = item.suggested_cds_view or em.get("cds_view") or known.get("cds_view") or None
        resolved_cds_field = item.suggested_cds_field or em.get("cds_element") or known.get("cds_field") or None
        if resolved_cds_view and resolved_cds_view not in detected_views:
            detected_views.append(resolved_cds_view)

        origin = (
            item.origin
            if item.origin == "llm_proposed"
            else ("document_explicit" if (ek or em or doc_sap_field) else ("dictionary_suggested" if known else item.origin))
        )
        validation_note = item.validation_note or known.get("validation_note") or (
            "No direct SAP technical mapping found in dictionary; requires target S/4HANA metadata validation."
            if not resolved_field
            else "Suggested mapping pending authoritative verification against standalone sap_cds.db / SAP ADT."
        )

        # Normalize semantic_type strictly from classification
        if classification in {"Measure", "Calculated Measure"}:
            sem_type = "MEASURE"
        elif classification in {"Dimension", "Time Dimension"}:
            sem_type = "DIMENSION"
        else:
            sem_type = "REQUIREMENT"

        formula = item.formula or ek.get("formula") or em.get("formula") or known.get("formula")
        agg = item.aggregation or ek.get("aggregation") or em.get("aggregation") or known.get("aggregation")
        underlying = list(item.underlying_concepts or [])
        if resolved_table and resolved_table not in underlying:
            underlying.append(resolved_table)
        if resolved_field and resolved_field not in underlying:
            underlying.append(resolved_field)

        resolved_name = (
            canonicalize_analytical_requirement_name(item.name)
            if classification in {"Filter", "Analytical Requirement", "Ranking Requirement", "Drill-Down Requirement"}
            else item.name
        )
        req_ids = list(dict.fromkeys([
            str(r) for r in (item.source_requirement_ids or ([item.source_requirement_id] if item.source_requirement_id else []))
            if r
        ]))
        primary_req_id = item.source_requirement_id or (req_ids[0] if req_ids else None)

        mapped = SemanticFieldCandidate(
            name=resolved_name,
            concept=known.get("label") or item.concept or item.name,
            semantic_type=sem_type,
            classification=classification,
            primary_category=item.primary_category,
            suggested_sap_table=resolved_table,
            suggested_sap_field=resolved_field,
            suggested_cds_view=resolved_cds_view,
            suggested_cds_field=resolved_cds_field,
            aggregation=agg,
            currency_or_unit=item.currency_or_unit or ek.get("currency_or_unit") or em.get("currency_or_unit") or known.get("currency_or_unit"),
            formula=formula,
            numerator=item.numerator or ek.get("numerator"),
            denominator=item.denominator or ek.get("denominator"),
            data_grain=item.data_grain or ek.get("data_grain"),
            kpi_id=item.kpi_id or ek.get("kpi_id"),
            scope=item.scope or ek.get("scope") or "In-Scope",
            source_sap_fields=src_fields_list,
            variants=list(dict.fromkeys((item.variants or [item.name]) + ([item.name] if item.name != resolved_name else []))),
            underlying_concepts=underlying,
            calculation_approach=item.calculation_approach or formula or "",
            origin=origin,
            evidence=item.evidence or ek.get("evidence") or em.get("evidence") or item.name,
            validation_note=validation_note,
            source_requirement_id=primary_req_id,
            source_requirement_ids=req_ids,
            req_number=item.req_number,
            source_sheet=item.source_sheet,
            source_row_number=item.source_row_number,
            metadata=dict(item.metadata or {}),
            verification_status=MetadataVerificationStatus.REQUIRES_VALIDATION,
        )

        if classification == "Measure":
            measures.append(mapped)
        elif classification == "Calculated Measure":
            calculated_measures.append(mapped)
        elif classification == "Time Dimension":
            time_dimensions.append(mapped)
        elif classification == "Filter":
            filters.append(mapped)
        elif classification == "Ranking Requirement":
            ranking_reqs.append(mapped)
        elif classification == "Drill-Down Requirement":
            drill_reqs.append(mapped)
        elif classification == "Analytical Requirement":
            filters.append(mapped)
        else:
            dimensions.append(mapped)

    # Filter relevant supporting joins (all marked REQUIRES_VALIDATION until verified in SAP metadata)
    active_upper = set(all_tables)
    supporting_joins: List[Dict[str, Any]] = []
    for j in STANDARD_JOIN_CATALOG:
        left_tokens = set(re.findall(r"\b([A-Z0-9_]+)\b", j["left_table"].upper()))
        right_tokens = set(re.findall(r"\b([A-Z0-9_]+)\b", j["right_table"].upper()))
        if (left_tokens & active_upper) and (right_tokens & active_upper):
            supporting_joins.append(dict(j))

    logger.debug(
        "sap_semantic_mapper built blueprint (domain='%s', tables=%d, measures=%d, calc=%d, dims=%d, time=%d, joins=%d)",
        domain,
        len(all_tables),
        len(measures),
        len(calculated_measures),
        len(dimensions),
        len(time_dimensions),
        len(supporting_joins),
    )

    return SemanticBlueprint(
        domain=domain,
        domains=list(domains or ([domain] if domain else [])),
        detected_tables=all_tables,
        detected_views=detected_views,
        measures=measures,
        calculated_measures=calculated_measures,
        dimensions=dimensions,
        time_dimensions=time_dimensions,
        filters=filters,
        ranking_requirements=ranking_reqs,
        drill_down_requirements=drill_reqs,
        supporting_tables=supporting_additions,
        supporting_joins=supporting_joins,
    )
