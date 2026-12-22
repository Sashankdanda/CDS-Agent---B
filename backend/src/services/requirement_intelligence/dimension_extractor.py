"""SAP S/4HANA Dimension Extraction & Supporting Dimension Analysis.

Adapted from ADLC ``orchestrator/dimension_extractor.py`` with standalone rules:
- 9-category dimension classification
- Preserves distinct partner roles (Sold-To Customer vs Ship-To Customer vs Payer)
- Separates physical SAP dates from derived calendar attributes
- Identifies supporting grain, currency, UoM, ledger, and status-guard dimensions
- Clean DAG dependency: imports ``validate_semantic_noise`` from ``semantic_validator``
- Never marks dictionary/catalog suggestions as verified (verification lives
  exclusively in ``sap_metadata_validator.py``)
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from src.services.requirement_intelligence.models import (
    DimensionAnalysis,
    DimensionSpec,
    MetadataVerificationStatus,
    SemanticFieldCandidate,
)
from src.services.requirement_intelligence.semantic_validator import (
    validate_semantic_noise,
)

logger = logging.getLogger("sap_cds_platform.requirement_intelligence.dimension_extractor")

# Distinct partner roles (Sold-To vs Ship-To vs Payer) are intentionally kept separate.
DIMENSION_ALIAS_GROUPS: Dict[str, str] = {
    "companycode": "companycode",
    "filterbycompanycode": "companycode",
    "bukrs": "companycode",
    "rbukrs": "companycode",
    "salesorg": "salesorg",
    "salesorganization": "salesorg",
    "vkorg": "salesorg",
    "distributionchannel": "distributionchannel",
    "vtweg": "distributionchannel",
    "division": "division",
    "spart": "division",
    "product": "product",
    "material": "product",
    "matnr": "product",
    "customer": "soldtocustomer",
    "soldtoparty": "soldtocustomer",
    "soldtocustomer": "soldtocustomer",
    "kunnr": "soldtocustomer",
    "shiptoparty": "shiptocustomer",
    "shiptocustomer": "shiptocustomer",
    "payer": "payer",
    "kunrg": "payer",
    "plant": "plant",
    "werks": "plant",
    "period": "period",
    "fiscalyearperiod": "period",
    "fiscyearper": "period",
    "creationdate": "ordercreationdate",
    "orderdate": "ordercreationdate",
    "erdat": "ordercreationdate",
    "audat": "orderdocumentdate",
    "billingdate": "billingdate",
    "fkdat": "billingdate",
    "postingdate": "postingdate",
    "budat": "postingdate",
    "fiscalyear": "fiscalyear",
    "gjahr": "fiscalyear",
    "fiscalperiod": "fiscalperiod",
    "poper": "fiscalperiod",
    "calendaryear": "calendaryear",
    "calendarquarter": "calendarquarter",
    "calendarmonth": "calendarmonth",
    "salesorder": "salesdocument",
    "salesdocument": "salesdocument",
    "vbeln": "salesdocument",
    "salesorderitem": "salesdocumentitem",
    "salesdocumentitem": "salesdocumentitem",
    "posnr": "salesdocumentitem",
    "billingdocument": "billingdocument",
    "invoice": "billingdocument",
    "billingdocumentitem": "billingdocumentitem",
    "accountingdocument": "accountingdocument",
    "belnr": "accountingdocument",
    "accountingdocumentitem": "accountingdocumentitem",
    "docln": "accountingdocumentitem",
    "referencedocument": "referencedocument",
    "awref": "referencedocument",
    "ledger": "ledger",
    "rldnr": "ledger",
    "glaccount": "glaccount",
    "racct": "glaccount",
    "currency": "salesdocumentcurrency",
    "salesdocumentcurrency": "salesdocumentcurrency",
    "transactioncurrency": "salesdocumentcurrency",
    "waerk": "salesdocumentcurrency",
    "companycodecurrency": "companycodecurrency",
    "rhcur": "companycodecurrency",
    "globalcurrency": "globalcurrency",
    "rkcur": "globalcurrency",
    "salesunit": "salesunit",
    "vrkme": "salesunit",
    "baseunit": "baseunitofmeasure",
    "baseunitofmeasure": "baseunitofmeasure",
    "meins": "baseunitofmeasure",
    "rejectionreason": "salesorderrejectionreason",
    "abgru": "salesorderrejectionreason",
    "billingcancelled": "billingcancelledindicator",
    "fksto": "billingcancelledindicator",
    "valuationarea": "valuationarea",
    "bwkey": "valuationarea",
    "costestimatenumber": "costestimatenumber",
    "kalnr": "costestimatenumber",
    "purchaseorder": "purchaseorder",
    "ebeln": "purchaseorder",
    "purchaseorderitem": "purchaseorderitem",
    "ebelp": "purchaseorderitem",
    "supplier": "supplier",
    "vendor": "supplier",
    "lifnr": "supplier",
    "purchasingorg": "purchasingorganization",
    "purchasingorganization": "purchasingorganization",
    "ekorg": "purchasingorganization",
    "purchasinggroup": "purchasinggroup",
    "ekgrp": "purchasinggroup",
    "storagelocation": "storagelocation",
    "lgort": "storagelocation",
    "purchasingdocumentdate": "purchasingdocumentdate",
    "podate": "purchasingdocumentdate",
    "bedat": "purchasingdocumentdate",
    "requesteddeliverydate": "requesteddeliverydate",
    "eindt": "requesteddeliverydate",
    "orderunit": "orderunit",
    "priceunit": "priceunit",
    "peinh": "priceunit",
}

DIMENSION_BLUEPRINT_CATALOG: Dict[str, Dict[str, Any]] = {
    "companycode": {
        "name": "CompanyCode",
        "business_aliases": ["CompanyCode", "Company Code", "FI Company Code"],
        "category": "Organizational Dimension",
        "primary_sap_table": "ACDOCA",
        "primary_sap_field": "ACDOCA.RBUKRS",
        "alternative_mappings": [
            {"table": "VBRK", "field": "VBRK.BUKRS", "note": "Billing header company code"},
            {"table": "EKKO", "field": "EKKO.BUKRS", "note": "Purchase order header company code"},
            {"table": "T001", "field": "T001.BUKRS", "note": "Company code master"},
            {"table": "VBAK", "field": "VBAK.BUKRS_VF", "note": "Company code to be billed (SD header)"},
        ],
        "standard_cds_view": "I_CompanyCode",
        "cds_element_hint": "CompanyCode",
        "associated_measures": ["Revenue", "GrossMargin", "OrderIntake", "SalesVolume", "YoYGrowth", "NetAmount"],
        "business_purpose": "Primary legal-entity organizational filter and grouping dimension.",
        "data_grain": "Company Code",
        "mandatory_or_optional": "Mandatory",
        "trigger_tables": {"ACDOCA", "VBRK", "VBRP", "VBAK", "T001", "EKKO"},
    },
    "salesorg": {
        "name": "SalesOrg",
        "business_aliases": ["SalesOrg", "SalesOrganization", "Sales Organization"],
        "category": "Organizational Dimension",
        "primary_sap_table": "VBAK",
        "primary_sap_field": "VBAK.VKORG",
        "alternative_mappings": [
            {"table": "VBRK", "field": "VBRK.VKORG", "note": "Billing header sales organization"},
            {"table": "ACDOCA", "field": "ACDOCA.VKORG", "note": "Universal Journal SD attribution (where populated)"},
            {"table": "TVKO", "field": "TVKO.VKORG", "note": "Sales organization master"},
        ],
        "standard_cds_view": "I_SalesOrganization",
        "cds_element_hint": "SalesOrganization",
        "associated_measures": ["Revenue", "SalesVolume", "OrderIntake", "GrossMargin", "YoYGrowth"],
        "business_purpose": "SD organizational unit for summary-level reporting and drill-down.",
        "data_grain": "Sales Organization",
        "mandatory_or_optional": "Mandatory",
        "trigger_tables": {"VBAK", "VBAP", "VBRK", "VBRP", "TVKO"},
    },
    "product": {
        "name": "Product",
        "business_aliases": ["Product", "Material", "Product / Material"],
        "category": "Master Data Dimension",
        "primary_sap_table": "MARA",
        "primary_sap_field": "MARA.MATNR",
        "alternative_mappings": [
            {"table": "VBRP", "field": "VBRP.MATNR", "note": "Billed item material"},
            {"table": "VBAP", "field": "VBAP.MATNR", "note": "Sales order item material"},
            {"table": "EKPO", "field": "EKPO.MATNR", "note": "Purchase order item material"},
            {"table": "ACDOCA", "field": "ACDOCA.MATNR", "note": "Journal line item material"},
        ],
        "standard_cds_view": "I_Product",
        "cds_element_hint": "Product",
        "associated_measures": ["Revenue", "SalesVolume", "OrderIntake", "GrossMargin", "YoYGrowth", "OrderQuantity"],
        "business_purpose": "Product breakdown, ranking, and item-level margin/volume analysis.",
        "data_grain": "Product / Material",
        "mandatory_or_optional": "Mandatory",
        "trigger_tables": {"VBAP", "VBRP", "ACDOCA", "MARA", "MAKT", "EKPO"},
    },
    "soldtocustomer": {
        "name": "Customer",
        "business_aliases": ["Customer", "SoldToParty", "Sold-To Customer"],
        "category": "Master Data Dimension",
        "primary_sap_table": "KNA1",
        "primary_sap_field": "KNA1.KUNNR",
        "alternative_mappings": [
            {"table": "VBAK", "field": "VBAK.KUNNR", "note": "Sales order Sold-To party"},
            {"table": "VBRK", "field": "VBRK.KUNAG", "note": "Billing document Sold-To party (distinct KUNAG)"},
            {"table": "ACDOCA", "field": "ACDOCA.KUNNR", "note": "Universal Journal customer"},
            {"table": "BUT000", "field": "BUT000.PARTNER", "note": "S/4HANA Business Partner master"},
        ],
        "standard_cds_view": "I_Customer",
        "cds_element_hint": "Customer",
        "associated_measures": ["Revenue", "SalesVolume", "OrderIntake", "GrossMargin", "YoYGrowth"],
        "business_purpose": "Sold-To Customer analysis (kept separate from Ship-To / Payer).",
        "data_grain": "Sold-To Customer",
        "mandatory_or_optional": "Mandatory",
        "trigger_tables": {"VBAK", "VBRK", "VBRP", "KNA1", "BUT000"},
    },
    "shiptocustomer": {
        "name": "ShipToCustomer",
        "business_aliases": ["ShipToParty", "Ship-To Customer"],
        "category": "Master Data Dimension",
        "primary_sap_table": "VBPA",
        "primary_sap_field": "VBPA.KUNNR",
        "alternative_mappings": [{"table": "LIKP", "field": "LIKP.KUNNR", "note": "Delivery Ship-To party"}],
        "standard_cds_view": "I_Customer",
        "cds_element_hint": "ShipToParty",
        "associated_measures": ["SalesVolume", "Revenue"],
        "business_purpose": "Distinct goods-recipient role (not merged with Sold-To Customer).",
        "data_grain": "Ship-To Party",
        "mandatory_or_optional": "Optional",
        "validation_note": "Verify partner function VBPA.PARVW = 'WE' vs delivery LIKP.KUNNR before enabling.",
    },
    "payer": {
        "name": "Payer",
        "business_aliases": ["Payer", "PayerParty"],
        "category": "Master Data Dimension",
        "primary_sap_table": "VBRK",
        "primary_sap_field": "VBRK.KUNRG",
        "alternative_mappings": [],
        "standard_cds_view": "I_Customer",
        "cds_element_hint": "PayerParty",
        "associated_measures": ["Revenue"],
        "business_purpose": "Financial payer role in billing documents (kept separate from Sold-To).",
        "data_grain": "Payer Customer",
        "mandatory_or_optional": "Optional",
    },
    "period": {
        "name": "Period",
        "business_aliases": ["Period", "FiscalYearPeriod", "Reporting Period"],
        "category": "Time Dimension",
        "time_basis": "Physical SAP Field (multi-source)",
        "primary_sap_table": "ACDOCA",
        "primary_sap_field": "ACDOCA.GJAHR + ACDOCA.POPER",
        "alternative_mappings": [
            {"table": "VBRK", "field": "VBRK.FKDAT", "note": "Billing Date for realized revenue/volume"},
            {"table": "VBAK", "field": "VBAK.ERDAT", "note": "Order Creation Date for OrderIntake"},
            {"table": "ACDOCA", "field": "ACDOCA.BUDAT", "note": "GL Posting Date"},
        ],
        "standard_cds_view": "I_JournalEntryItem",
        "cds_element_hint": "FiscalYearPeriod",
        "associated_measures": ["Revenue", "SalesVolume", "OrderIntake", "GrossMargin", "YoYGrowth"],
        "business_purpose": "Primary reporting period enabling time slicing and YoYGrowth comparison.",
        "data_grain": "Fiscal Period / Date",
        "mandatory_or_optional": "Mandatory",
        "validation_note": "Verify time-axis alignment across billing (VBRK.FKDAT), order intake (VBAK.ERDAT), and GL (ACDOCA.BUDAT / GJAHR+POPER).",
        "trigger_tables": {"ACDOCA", "VBRK", "VBRP", "VBAK", "VBAP"},
    },
    "billingdate": {
        "name": "BillingDate",
        "business_aliases": ["BillingDate", "Invoice Date"],
        "category": "Time Dimension",
        "time_basis": "Physical SAP Field",
        "primary_sap_table": "VBRK",
        "primary_sap_field": "VBRK.FKDAT",
        "alternative_mappings": [],
        "standard_cds_view": "I_BillingDocument",
        "cds_element_hint": "BillingDocumentDate",
        "associated_measures": ["Revenue", "SalesVolume", "GrossMargin", "YoYGrowth"],
        "business_purpose": "Reporting date for invoiced Revenue & SalesVolume and invoice-level drill-down.",
        "data_grain": "Calendar Date",
        "mandatory_or_optional": "Mandatory",
        "supporting_for_tables": {"VBRK", "VBRP"},
    },
    "ordercreationdate": {
        "name": "OrderCreationDate",
        "business_aliases": ["CreationDate", "OrderDate"],
        "category": "Time Dimension",
        "time_basis": "Physical SAP Field",
        "primary_sap_table": "VBAK",
        "primary_sap_field": "VBAK.ERDAT",
        "alternative_mappings": [{"table": "VBAK", "field": "VBAK.AUDAT", "note": "Sales document date"}],
        "standard_cds_view": "I_SalesOrder",
        "cds_element_hint": "CreationDate",
        "associated_measures": ["OrderIntake", "YoYGrowth"],
        "business_purpose": "Reporting date for Sales Order Intake trend & YoY comparison.",
        "data_grain": "Calendar Date",
        "mandatory_or_optional": "Mandatory",
        "supporting_for_tables": {"VBAK", "VBAP"},
    },
    "postingdate": {
        "name": "PostingDate",
        "business_aliases": ["PostingDate", "GL Posting Date"],
        "category": "Time Dimension",
        "time_basis": "Physical SAP Field",
        "primary_sap_table": "ACDOCA",
        "primary_sap_field": "ACDOCA.BUDAT",
        "alternative_mappings": [{"table": "BKPF", "field": "BKPF.BUDAT", "note": "Accounting doc header"}],
        "standard_cds_view": "I_JournalEntryItem",
        "cds_element_hint": "PostingDate",
        "associated_measures": ["Revenue", "GrossMargin"],
        "business_purpose": "Accounting posting date for GL Revenue and COGS in ACDOCA.",
        "data_grain": "Calendar Date",
        "mandatory_or_optional": "Mandatory",
        "supporting_for_tables": {"ACDOCA", "BKPF"},
    },
    "fiscalyear": {
        "name": "FiscalYear",
        "business_aliases": ["FiscalYear", "Year"],
        "category": "Time Dimension",
        "time_basis": "Physical SAP Field",
        "primary_sap_table": "ACDOCA",
        "primary_sap_field": "ACDOCA.GJAHR",
        "alternative_mappings": [],
        "standard_cds_view": "I_JournalEntryItem",
        "cds_element_hint": "FiscalYear",
        "associated_measures": ["Revenue", "GrossMargin", "YoYGrowth"],
        "business_purpose": "Fiscal year key for ACDOCA uniqueness and YoY financial aggregation.",
        "data_grain": "Fiscal Year",
        "mandatory_or_optional": "Mandatory",
        "supporting_for_tables": {"ACDOCA"},
    },
    "fiscalperiod": {
        "name": "FiscalPeriod",
        "business_aliases": ["FiscalPeriod", "PostingPeriod"],
        "category": "Time Dimension",
        "time_basis": "Physical SAP Field",
        "primary_sap_table": "ACDOCA",
        "primary_sap_field": "ACDOCA.POPER",
        "alternative_mappings": [],
        "standard_cds_view": "I_JournalEntryItem",
        "cds_element_hint": "FiscalPeriod",
        "associated_measures": ["Revenue", "GrossMargin", "YoYGrowth"],
        "business_purpose": "Posting period within Fiscal Year for financial reporting.",
        "data_grain": "Fiscal Period",
        "mandatory_or_optional": "Mandatory",
        "supporting_for_tables": {"ACDOCA"},
    },
    "calendaryear": {
        "name": "CalendarYear",
        "business_aliases": ["Calendar Year"],
        "category": "Time Dimension",
        "time_basis": "Derived Calendar Attribute",
        "primary_sap_table": "VBRK / VBAK / ACDOCA",
        "primary_sap_field": "VBRK.FKDAT / VBAK.ERDAT (derived Year)",
        "alternative_mappings": [],
        "standard_cds_view": "I_CalendarDate",
        "cds_element_hint": "CalendarYear",
        "associated_measures": ["Revenue", "SalesVolume", "OrderIntake", "GrossMargin", "YoYGrowth"],
        "business_purpose": "Derived calendar year from physical date fields for YoYGrowth comparison.",
        "data_grain": "Calendar Year",
        "mandatory_or_optional": "Optional",
        "validation_note": "Derived calendar attribute via I_CalendarDate; confirm Calendar Year vs Fiscal Year (ACDOCA.GJAHR).",
    },
    "calendarquarter": {
        "name": "CalendarQuarter",
        "business_aliases": ["Calendar Quarter"],
        "category": "Time Dimension",
        "time_basis": "Derived Calendar Attribute",
        "primary_sap_table": "VBRK / VBAK",
        "primary_sap_field": "VBRK.FKDAT / VBAK.ERDAT (derived Quarter)",
        "alternative_mappings": [],
        "standard_cds_view": "I_CalendarDate",
        "cds_element_hint": "CalendarQuarter",
        "associated_measures": ["Revenue", "SalesVolume", "OrderIntake", "YoYGrowth"],
        "business_purpose": "Derived quarterly time rollup.",
        "data_grain": "Calendar Quarter",
        "mandatory_or_optional": "Optional",
        "validation_note": "Derived from physical date via I_CalendarDate.",
    },
    "calendarmonth": {
        "name": "CalendarMonth",
        "business_aliases": ["Calendar Month"],
        "category": "Time Dimension",
        "time_basis": "Derived Calendar Attribute",
        "primary_sap_table": "VBRK / VBAK",
        "primary_sap_field": "VBRK.FKDAT / VBAK.ERDAT (derived Month)",
        "alternative_mappings": [],
        "standard_cds_view": "I_CalendarDate",
        "cds_element_hint": "CalendarMonth",
        "associated_measures": ["Revenue", "SalesVolume", "OrderIntake", "YoYGrowth"],
        "business_purpose": "Derived monthly time rollup.",
        "data_grain": "Calendar Month",
        "mandatory_or_optional": "Optional",
        "validation_note": "Derived from physical date via I_CalendarDate.",
    },
    "billingdocument": {
        "name": "BillingDocument",
        "business_aliases": ["BillingDocument", "Invoice", "Billing Document"],
        "category": "Transactional Dimension",
        "primary_sap_table": "VBRK",
        "primary_sap_field": "VBRK.VBELN",
        "alternative_mappings": [
            {"table": "VBRP", "field": "VBRP.VBELN", "note": "Billing item foreign key to VBRK"},
            {"table": "ACDOCA", "field": "ACDOCA.AWREF", "note": "Reference doc when ACDOCA.AWTYP = 'VBRK'"},
        ],
        "standard_cds_view": "I_BillingDocument",
        "cds_element_hint": "BillingDocument",
        "associated_measures": ["Revenue", "SalesVolume", "GrossMargin"],
        "business_purpose": "Required for invoice-level drill-down and billing header/item join.",
        "data_grain": "Billing Document Header",
        "mandatory_or_optional": "Mandatory",
        "supporting_for_tables": {"VBRK", "VBRP"},
    },
    "billingdocumentitem": {
        "name": "BillingDocumentItem",
        "business_aliases": ["BillingDocumentItem", "Invoice Line Item"],
        "category": "Technical Dimension",
        "primary_sap_table": "VBRP",
        "primary_sap_field": "VBRP.POSNR",
        "alternative_mappings": [],
        "standard_cds_view": "I_BillingDocumentItem",
        "cds_element_hint": "BillingDocumentItem",
        "associated_measures": ["Revenue", "SalesVolume", "GrossMargin"],
        "business_purpose": "Record uniqueness key at billing item grain and invoice-level drill-down.",
        "data_grain": "Billing Document Item (VBRP.VBELN + VBRP.POSNR)",
        "mandatory_or_optional": "Mandatory",
        "supporting_for_tables": {"VBRP"},
    },
    "salesdocument": {
        "name": "SalesOrder",
        "business_aliases": ["SalesOrder", "SalesDocument", "Sales Order ID"],
        "category": "Transactional Dimension",
        "primary_sap_table": "VBAK",
        "primary_sap_field": "VBAK.VBELN",
        "alternative_mappings": [
            {"table": "VBAP", "field": "VBAP.VBELN", "note": "Sales order item key"},
            {"table": "VBRP", "field": "VBRP.AUBEL", "note": "Reference sales order on billing item"},
        ],
        "standard_cds_view": "I_SalesOrder",
        "cds_element_hint": "SalesOrder",
        "associated_measures": ["OrderIntake", "SalesVolume", "Revenue"],
        "business_purpose": "Sales order document identifier for order-to-invoice traceability and VBAK/VBAP join.",
        "data_grain": "Sales Order Header",
        "mandatory_or_optional": "Mandatory",
        "supporting_for_tables": {"VBAK", "VBAP"},
    },
    "salesdocumentitem": {
        "name": "SalesOrderItem",
        "business_aliases": ["SalesOrderItem", "Sales Document Item"],
        "category": "Technical Dimension",
        "primary_sap_table": "VBAP",
        "primary_sap_field": "VBAP.POSNR",
        "alternative_mappings": [{"table": "VBRP", "field": "VBRP.AUPOS", "note": "Reference order item on billing item"}],
        "standard_cds_view": "I_SalesOrderItem",
        "cds_element_hint": "SalesOrderItem",
        "associated_measures": ["OrderIntake", "SalesVolume"],
        "business_purpose": "Record uniqueness key at sales order item grain and VBAP->VBRP join.",
        "data_grain": "Sales Order Item (VBAP.VBELN + VBAP.POSNR)",
        "mandatory_or_optional": "Mandatory",
        "supporting_for_tables": {"VBAP"},
    },
    "accountingdocumentitem": {
        "name": "AccountingDocumentItem",
        "business_aliases": ["JournalLineItem", "DOCLN"],
        "category": "Technical Dimension",
        "primary_sap_table": "ACDOCA",
        "primary_sap_field": "ACDOCA.DOCLN",
        "alternative_mappings": [],
        "standard_cds_view": "I_JournalEntryItem",
        "cds_element_hint": "LedgerGLLineItem",
        "associated_measures": ["Revenue", "GrossMargin"],
        "business_purpose": "Line-item uniqueness key in ACDOCA preventing aggregation collapse.",
        "data_grain": "ACDOCA Line Item",
        "mandatory_or_optional": "Mandatory",
        "supporting_for_tables": {"ACDOCA"},
    },
    "ledger": {
        "name": "Ledger",
        "business_aliases": ["Ledger", "RLDNR"],
        "category": "Supporting Dimension",
        "primary_sap_table": "ACDOCA",
        "primary_sap_field": "ACDOCA.RLDNR",
        "alternative_mappings": [],
        "standard_cds_view": "I_JournalEntryItem",
        "cds_element_hint": "Ledger",
        "associated_measures": ["Revenue", "GrossMargin"],
        "business_purpose": "Mandatory filter (e.g. '0L') preventing multi-ledger double counting in ACDOCA.",
        "data_grain": "Ledger",
        "mandatory_or_optional": "Mandatory",
        "supporting_for_tables": {"ACDOCA"},
    },
    "glaccount": {
        "name": "GLAccount",
        "business_aliases": ["GLAccount", "G/L Account"],
        "category": "Supporting Dimension",
        "primary_sap_table": "ACDOCA",
        "primary_sap_field": "ACDOCA.RACCT",
        "alternative_mappings": [],
        "standard_cds_view": "I_JournalEntryItem",
        "cds_element_hint": "GLAccount",
        "associated_measures": ["Revenue", "GrossMargin"],
        "business_purpose": "Separates Revenue accounts from COGS accounts in ACDOCA.",
        "data_grain": "G/L Account",
        "mandatory_or_optional": "Mandatory",
        "validation_note": "Confirm exact Revenue & COGS G/L account ranges in Chart of Accounts.",
        "supporting_for_tables": {"ACDOCA"},
    },
    "salesdocumentcurrency": {
        "name": "TransactionCurrency",
        "business_aliases": ["SD Document Currency", "WAERK"],
        "category": "Currency Dimension",
        "primary_sap_table": "VBRK",
        "primary_sap_field": "VBRK.WAERK",
        "alternative_mappings": [
            {"table": "VBAP", "field": "VBAP.WAERK", "note": "Order item document currency"},
            {"table": "VBAK", "field": "VBAK.WAERK", "note": "Order header document currency"},
        ],
        "standard_cds_view": "I_BillingDocument",
        "cds_element_hint": "TransactionCurrency",
        "associated_measures": ["Revenue", "OrderIntake", "GrossMargin"],
        "business_purpose": "Prevents invalid cross-currency summation and drives currency conversion.",
        "data_grain": "Currency Key",
        "mandatory_or_optional": "Mandatory",
        "supporting_for_tables": {"VBAK", "VBAP", "VBRK", "VBRP"},
    },
    "companycodecurrency": {
        "name": "CompanyCodeCurrency",
        "business_aliases": ["Company Code Currency", "RHCUR"],
        "category": "Currency Dimension",
        "primary_sap_table": "ACDOCA",
        "primary_sap_field": "ACDOCA.RHCUR",
        "alternative_mappings": [{"table": "T001", "field": "T001.WAERS", "note": "Company code local currency"}],
        "standard_cds_view": "I_JournalEntryItem",
        "cds_element_hint": "CompanyCodeCurrency",
        "associated_measures": ["Revenue", "GrossMargin"],
        "business_purpose": "Currency key binding for ACDOCA.HSL financial amounts.",
        "data_grain": "Currency Key",
        "mandatory_or_optional": "Mandatory",
        "supporting_for_tables": {"ACDOCA", "T001"},
    },
    "salesunit": {
        "name": "SalesUnit",
        "business_aliases": ["Sales Unit", "VRKME"],
        "category": "Unit of Measure Dimension",
        "primary_sap_table": "VBRP",
        "primary_sap_field": "VBRP.VRKME",
        "alternative_mappings": [{"table": "VBAP", "field": "VBAP.VRKME", "note": "Sales order item unit"}],
        "standard_cds_view": "I_BillingDocumentItem",
        "cds_element_hint": "BillingQuantityUnit",
        "associated_measures": ["SalesVolume"],
        "business_purpose": "Prevents invalid summation across incompatible sales units (e.g. EA vs KG vs CS).",
        "data_grain": "Unit of Measure",
        "mandatory_or_optional": "Mandatory",
        "supporting_for_tables": {"VBAP", "VBRP"},
    },
    "baseunitofmeasure": {
        "name": "BaseUnit",
        "business_aliases": ["Base Unit of Measure", "MEINS"],
        "category": "Unit of Measure Dimension",
        "primary_sap_table": "MARA",
        "primary_sap_field": "MARA.MEINS",
        "alternative_mappings": [{"table": "ACDOCA", "field": "ACDOCA.RUNIT", "note": "Journal line quantity unit"}],
        "standard_cds_view": "I_Product",
        "cds_element_hint": "BaseUnit",
        "associated_measures": ["SalesVolume"],
        "business_purpose": "Common base unit for unit-of-measure harmonization across products.",
        "data_grain": "Unit of Measure",
        "mandatory_or_optional": "Optional",
        "supporting_for_tables": {"MARA", "ACDOCA"},
    },
    "plant": {
        "name": "Plant",
        "business_aliases": ["Plant", "WERKS"],
        "category": "Organizational Dimension",
        "primary_sap_table": "VBAP",
        "primary_sap_field": "VBAP.WERKS",
        "alternative_mappings": [
            {"table": "VBRP", "field": "VBRP.WERKS", "note": "Billing item plant"},
            {"table": "EKPO", "field": "EKPO.WERKS", "note": "Purchase order item plant"},
        ],
        "standard_cds_view": "I_Plant",
        "cds_element_hint": "Plant",
        "associated_measures": ["SalesVolume", "GrossMargin", "OrderQuantity"],
        "business_purpose": "Organizational plant dimension for sales, purchasing, and valuation.",
        "data_grain": "Plant / Valuation Area",
        "mandatory_or_optional": "Optional",
        "supporting_for_tables": {"VBAP", "VBRP", "MATERIAL_LEDGER"},
    },
    "purchaseorder": {
        "name": "PurchaseOrder",
        "business_aliases": ["PurchaseOrder", "PurchasingDocument", "EBELN"],
        "category": "Transactional Dimension",
        "primary_sap_table": "EKKO",
        "primary_sap_field": "EKKO.EBELN",
        "alternative_mappings": [{"table": "EKPO", "field": "EKPO.EBELN", "note": "Purchase order item foreign key"}],
        "standard_cds_view": "I_PurchaseOrderAPI01",
        "cds_element_hint": "PurchaseOrder",
        "associated_measures": ["NetAmount", "OrderQuantity", "NetPriceAmount"],
        "business_purpose": "Primary purchasing document identifier for PO-level analysis and EKKO/EKPO join.",
        "data_grain": "Purchase Order Header",
        "mandatory_or_optional": "Mandatory",
        "supporting_for_tables": {"EKKO", "EKPO"},
    },
    "purchaseorderitem": {
        "name": "PurchaseOrderItem",
        "business_aliases": ["PurchaseOrderItem", "EBELP"],
        "category": "Technical Dimension",
        "primary_sap_table": "EKPO",
        "primary_sap_field": "EKPO.EBELP",
        "alternative_mappings": [{"table": "EKBE", "field": "EKBE.EBELP", "note": "GR/IR history item key"}],
        "standard_cds_view": "I_PurchaseOrderItemAPI01",
        "cds_element_hint": "PurchaseOrderItem",
        "associated_measures": ["NetAmount", "OrderQuantity", "NetPriceAmount"],
        "business_purpose": "Line-item uniqueness key at PO item grain (EKPO.EBELN + EKPO.EBELP).",
        "data_grain": "Purchase Order Item",
        "mandatory_or_optional": "Mandatory",
        "supporting_for_tables": {"EKPO"},
    },
    "supplier": {
        "name": "Supplier",
        "business_aliases": ["Supplier", "Vendor", "LIFNR"],
        "category": "Master Data Dimension",
        "primary_sap_table": "EKKO",
        "primary_sap_field": "EKKO.LIFNR",
        "alternative_mappings": [{"table": "LFA1", "field": "LFA1.LIFNR", "note": "Supplier master general data"}],
        "standard_cds_view": "I_Supplier",
        "cds_element_hint": "Supplier",
        "associated_measures": ["NetAmount", "OrderQuantity", "NetPriceAmount"],
        "business_purpose": "Identifies supplier / vendor for spend, delivery, and performance evaluation.",
        "data_grain": "Supplier",
        "mandatory_or_optional": "Mandatory",
        "trigger_tables": {"EKKO", "LFA1"},
    },
    "purchasingorganization": {
        "name": "PurchasingOrganization",
        "business_aliases": ["PurchasingOrganization", "PurchasingOrg", "EKORG"],
        "category": "Organizational Dimension",
        "primary_sap_table": "EKKO",
        "primary_sap_field": "EKKO.EKORG",
        "alternative_mappings": [],
        "standard_cds_view": "I_PurchasingOrganization",
        "cds_element_hint": "PurchasingOrganization",
        "associated_measures": ["NetAmount", "OrderQuantity"],
        "business_purpose": "Organizational unit responsible for procurement negotiation and purchasing conditions.",
        "data_grain": "Purchasing Organization",
        "mandatory_or_optional": "Optional",
        "trigger_tables": {"EKKO"},
    },
    "purchasinggroup": {
        "name": "PurchasingGroup",
        "business_aliases": ["PurchasingGroup", "EKGRP"],
        "category": "Organizational Dimension",
        "primary_sap_table": "EKKO",
        "primary_sap_field": "EKKO.EKGRP",
        "alternative_mappings": [],
        "standard_cds_view": "I_PurchasingGroup",
        "cds_element_hint": "PurchasingGroup",
        "associated_measures": ["NetAmount", "OrderQuantity"],
        "business_purpose": "Buyer / purchasing group tracking operational procurement execution.",
        "data_grain": "Purchasing Group",
        "mandatory_or_optional": "Optional",
    },
    "storagelocation": {
        "name": "StorageLocation",
        "business_aliases": ["StorageLocation", "LGORT"],
        "category": "Organizational Dimension",
        "primary_sap_table": "EKPO",
        "primary_sap_field": "EKPO.LGORT",
        "alternative_mappings": [{"table": "MATDOC", "field": "MATDOC.LGORT", "note": "Inventory material movement location"}],
        "standard_cds_view": "I_StorageLocation",
        "cds_element_hint": "StorageLocation",
        "associated_measures": ["OrderQuantity"],
        "business_purpose": "Physical inventory storage location within a plant.",
        "data_grain": "Plant + Storage Location",
        "mandatory_or_optional": "Optional",
    },
    "purchasingdocumentdate": {
        "name": "PurchasingDocumentDate",
        "business_aliases": ["PurchasingDocumentDate", "PODate", "BEDAT"],
        "category": "Time Dimension",
        "time_basis": "Physical SAP Date",
        "primary_sap_table": "EKKO",
        "primary_sap_field": "EKKO.BEDAT",
        "alternative_mappings": [],
        "standard_cds_view": "I_PurchaseOrderAPI01",
        "cds_element_hint": "PurchaseOrderDate",
        "associated_measures": ["NetAmount", "OrderQuantity"],
        "business_purpose": "Document date on which the Purchase Order was created/issued.",
        "data_grain": "Day",
        "mandatory_or_optional": "Optional",
    },
    "requesteddeliverydate": {
        "name": "RequestedDeliveryDate",
        "business_aliases": ["RequestedDeliveryDate", "EINDT"],
        "category": "Time Dimension",
        "time_basis": "Physical SAP Date",
        "primary_sap_table": "EKET",
        "primary_sap_field": "EKET.EINDT",
        "alternative_mappings": [],
        "standard_cds_view": "I_PurOrdScheduleLineAPI01",
        "cds_element_hint": "ScheduleLineDeliveryDate",
        "associated_measures": ["OrderQuantity"],
        "business_purpose": "Target delivery date promised at schedule-line grain.",
        "data_grain": "Day",
        "mandatory_or_optional": "Optional",
    },
    "orderunit": {
        "name": "OrderUnit",
        "business_aliases": ["OrderUnit", "MEINS"],
        "category": "Unit of Measure Dimension",
        "primary_sap_table": "EKPO",
        "primary_sap_field": "EKPO.MEINS",
        "alternative_mappings": [{"table": "MARA", "field": "MARA.MEINS", "note": "Base unit of measure"}],
        "standard_cds_view": "I_PurchaseOrderItemAPI01",
        "cds_element_hint": "PurchaseOrderQuantityUnit",
        "associated_measures": ["OrderQuantity"],
        "business_purpose": "Unit of measure for purchasing quantities preventing invalid cross-unit summation.",
        "data_grain": "Unit of Measure",
        "mandatory_or_optional": "Mandatory",
        "supporting_for_tables": {"EKPO"},
    },
    "priceunit": {
        "name": "PriceUnit",
        "business_aliases": ["PriceUnit", "PEINH"],
        "category": "Supporting Dimension",
        "primary_sap_table": "EKPO",
        "primary_sap_field": "EKPO.PEINH",
        "alternative_mappings": [],
        "standard_cds_view": "I_PurchaseOrderItemAPI01",
        "cds_element_hint": "NetPriceQuantity",
        "associated_measures": ["NetPriceAmount"],
        "business_purpose": "Denominator quantity per price unit for accurate NetPrice scaling.",
        "data_grain": "Purchase Order Item",
        "mandatory_or_optional": "Optional",
    },
}

MEASURE_DIMENSION_COMPATIBILITY: Dict[str, Dict[str, Any]] = {
    "revenue": {
        "source_sap_field": "VBRP.NETWR (alt: ACDOCA.HSL)",
        "transactional_grain": "Billing Document Item (VBRP.VBELN, VBRP.POSNR) or GL Line Item (ACDOCA.RLDNR, RBUKRS, GJAHR, BELNR, DOCLN)",
        "compatible_dimensions": ["CompanyCode", "SalesOrg", "Product", "Customer", "Period", "BillingDate", "BillingDocument"],
        "organizational_dimensions": ["VBRK.BUKRS", "VBRK.VKORG", "ACDOCA.RBUKRS", "ACDOCA.VKORG"],
        "reporting_time_dimensions": ["VBRK.FKDAT", "ACDOCA.BUDAT", "ACDOCA.GJAHR + ACDOCA.POPER"],
        "currency_or_unit_dependency": "VBRK.WAERK (for VBRP.NETWR) / ACDOCA.RHCUR (for ACDOCA.HSL)",
        "aggregation_guards": ["VBRK.WAERK", "VBRK.FKSTO", "ACDOCA.RLDNR", "ACDOCA.RACCT", "ACDOCA.RHCUR"],
    },
    "salesvolume": {
        "source_sap_field": "VBRP.FKIMG (alt: VBAP.KWMENG)",
        "transactional_grain": "Billing Document Item (VBRP.VBELN, VBRP.POSNR) or Sales Order Item (VBAP.VBELN, VBAP.POSNR)",
        "compatible_dimensions": ["CompanyCode", "SalesOrg", "Product", "Customer", "Period", "BillingDate", "SalesUnit", "BaseUnit"],
        "organizational_dimensions": ["VBRK.BUKRS", "VBRK.VKORG", "VBAK.VKORG"],
        "reporting_time_dimensions": ["VBRK.FKDAT", "VBAK.ERDAT"],
        "currency_or_unit_dependency": "VBRP.VRKME / VBAP.VRKME (convert to MARA.MEINS for cross-SKU aggregation)",
        "aggregation_guards": ["VBRP.VRKME", "VBAP.VRKME", "MARA.MEINS", "VBRK.FKSTO", "VBAP.ABGRU"],
    },
    "orderintake": {
        "source_sap_field": "VBAP.NETWR (header alt: VBAK.NETWR)",
        "transactional_grain": "Sales Order Item (VBAP.VBELN, VBAP.POSNR)",
        "compatible_dimensions": ["CompanyCode", "SalesOrg", "Product", "Customer", "Period", "OrderCreationDate", "SalesOrder"],
        "organizational_dimensions": ["VBAK.VKORG", "VBAK.BUKRS_VF", "TVKO.BUKRS"],
        "reporting_time_dimensions": ["VBAK.ERDAT", "VBAK.AUDAT"],
        "currency_or_unit_dependency": "VBAP.WAERK / VBAK.WAERK",
        "aggregation_guards": ["VBAP.WAERK", "VBAP.ABGRU (exclude rejected order lines)", "VBAK.VBELN + VBAP.POSNR"],
    },
    "grossmargin": {
        "source_sap_field": "VBRP.NETWR - Cost (VBRP.WAVWR / ACDOCA.HSL / Material Ledger)",
        "transactional_grain": "Billing Document Item / Material Valuation Period",
        "compatible_dimensions": ["CompanyCode", "SalesOrg", "Product", "Customer", "Period", "BillingDate", "GLAccount"],
        "organizational_dimensions": ["VBRK.BUKRS", "VBRK.VKORG", "ACDOCA.RBUKRS"],
        "reporting_time_dimensions": ["VBRK.FKDAT", "ACDOCA.GJAHR + ACDOCA.POPER"],
        "currency_or_unit_dependency": "VBRK.WAERK / ACDOCA.RHCUR (align Revenue and COGS currency before subtraction)",
        "aggregation_guards": ["ACDOCA.RLDNR", "ACDOCA.RACCT", "VBRK.WAERK", "ACDOCA.RHCUR", "VBRK.FKSTO"],
    },
    "yoygrowth": {
        "source_sap_field": "Derived time-comparison on base KPI",
        "transactional_grain": "Aggregated Period x Dimension slice (must share identical time axis & currency)",
        "compatible_dimensions": ["CompanyCode", "SalesOrg", "Product", "Customer", "Period", "CalendarYear", "FiscalYear"],
        "organizational_dimensions": ["ACDOCA.RBUKRS", "VBRK.BUKRS", "VBAK.VKORG"],
        "reporting_time_dimensions": ["ACDOCA.GJAHR + ACDOCA.POPER", "VBRK.FKDAT", "VBAK.ERDAT", "CalendarYear"],
        "currency_or_unit_dependency": "Single aligned currency / UoM across Current and Prior Year slices",
        "aggregation_guards": ["Period / FiscalYear alignment", "Currency normalization"],
    },
}

_SUPPORTING_CATEGORIES = frozenset({
    "Supporting Dimension",
    "Technical Dimension",
    "Currency Dimension",
    "Unit of Measure Dimension",
})


def extract_dimensions(
    *,
    active_tables: List[str],
    extracted_dimensions: List[SemanticFieldCandidate],
    active_measures: Optional[List[str]] = None,
) -> DimensionAnalysis:
    """Build consolidated business & supporting dimension specs (unverified until metadata gate)."""
    table_set_upper = {str(t).upper() for t in active_tables}
    active_measure_set = list(dict.fromkeys(active_measures or []))

    explicit_canonical_keys: Dict[str, SemanticFieldCandidate] = {}
    consolidated_aliases: Dict[str, List[str]] = {}
    unmatched_explicit: List[SemanticFieldCandidate] = []

    for item in extracted_dimensions:
        raw_name = item.name.strip()
        raw_label = (item.concept or raw_name).strip()
        compact = re.sub(r"[^a-z0-9]", "", raw_name.casefold())
        canon_key = DIMENSION_ALIAS_GROUPS.get(compact)
        if canon_key and canon_key in DIMENSION_BLUEPRINT_CATALOG:
            if canon_key not in explicit_canonical_keys or item.origin == "document_explicit":
                explicit_canonical_keys[canon_key] = item
            aliases = consolidated_aliases.setdefault(canon_key, [])
            for a in (raw_name, raw_label, *item.variants):
                if a and a not in aliases:
                    aliases.append(a)
        else:
            unmatched_explicit.append(item)

    selected_specs: List[Tuple[str, str, str]] = []
    seen_keys = set()

    for ckey, raw_item in explicit_canonical_keys.items():
        seen_keys.add(ckey)
        reason = raw_item.validation_note or raw_item.evidence or "Directly requested in requirement."
        origin = "Semantically Inferred" if raw_item.origin == "inferred" else "Explicitly Extracted"
        selected_specs.append((ckey, origin, reason))

    has_explicit_dims = bool(explicit_canonical_keys or unmatched_explicit)
    for ckey, spec in DIMENSION_BLUEPRINT_CATALOG.items():
        if ckey in seen_keys:
            continue
        trig = spec.get("trigger_tables") or set()
        supp = spec.get("supporting_for_tables") or set()
        if not has_explicit_dims and (trig & table_set_upper):
            selected_specs.append(
                (ckey, "Semantically Inferred", f"Core {spec['category'].lower()} for active SAP sources ({', '.join(sorted(trig & table_set_upper))}).")
            )
            seen_keys.add(ckey)
        elif (supp & table_set_upper) and spec.get("mandatory_or_optional") == "Mandatory":
            selected_specs.append(
                (ckey, "Technically Required", spec.get("business_purpose") or f"Required supporting dimension for {', '.join(sorted(supp & table_set_upper))}.")
            )
            seen_keys.add(ckey)

    if any("yoy" in m.lower() or "growth" in m.lower() for m in active_measure_set) and ({"VBRK", "VBAK"} & table_set_upper):
        for cal_key in ("calendaryear", "calendarquarter", "calendarmonth"):
            if cal_key not in seen_keys:
                selected_specs.append((cal_key, "Semantically Inferred", "Derived calendar hierarchy attribute supporting YoYGrowth comparison."))
                seen_keys.add(cal_key)

    business_dims: List[DimensionSpec] = []
    supporting_dims: List[DimensionSpec] = []

    for ckey, origin, origin_reason in selected_specs:
        spec = DIMENSION_BLUEPRINT_CATALOG[ckey]
        raw_item = explicit_canonical_keys.get(ckey)
        use_doc_mapping = bool(
            raw_item
            and raw_item.suggested_sap_field
            and raw_item.origin == "document_explicit"
        )
        eff_table = raw_item.suggested_sap_table if (use_doc_mapping and raw_item and raw_item.suggested_sap_table) else spec["primary_sap_table"]
        eff_field = raw_item.suggested_sap_field if (use_doc_mapping and raw_item and raw_item.suggested_sap_field) else spec["primary_sap_field"]
        eff_alts = list(spec.get("alternative_mappings") or [])
        if use_doc_mapping and spec["primary_sap_field"] and spec["primary_sap_field"] != eff_field:
            eff_alts = [{"table": spec["primary_sap_table"], "field": spec["primary_sap_field"], "note": "Dictionary alternative"}] + eff_alts

        aliases = list(dict.fromkeys((consolidated_aliases.get(ckey) or []) + (spec.get("business_aliases") or [])))
        assoc_measures = [m for m in (spec.get("associated_measures") or []) if not active_measure_set or m in active_measure_set] or active_measure_set

        is_explicit = ckey in explicit_canonical_keys
        is_supporting = (not is_explicit) and (
            spec["category"] in _SUPPORTING_CATEGORIES
            or (origin == "Technically Required" and spec["category"] == "Time Dimension")
            or str(spec.get("time_basis") or "").startswith("Derived")
        )

        dim_spec = DimensionSpec(
            name=spec["name"],
            category=spec["category"],
            time_basis=spec.get("time_basis"),
            primary_sap_table=eff_table,
            primary_sap_field=eff_field,
            alternative_mappings=eff_alts,
            suggested_cds_view=(raw_item.suggested_cds_view if (use_doc_mapping and raw_item and raw_item.suggested_cds_view) else spec.get("standard_cds_view")),
            suggested_cds_element=(raw_item.suggested_cds_field if (use_doc_mapping and raw_item and raw_item.suggested_cds_field) else spec.get("cds_element_hint")),
            business_aliases=aliases,
            associated_measures=assoc_measures,
            business_purpose=spec.get("business_purpose", ""),
            data_grain=(raw_item.data_grain if (raw_item and raw_item.data_grain) else spec.get("data_grain", "")),
            mandatory_or_optional=spec.get("mandatory_or_optional", "Optional"),
            is_supporting=is_supporting,
            requirement_origin=origin,
            validation_breakdown={
                "source": "dictionary_suggestion",
                "metadata_verification": "Requires validation against standalone sap_cds.db / SAP ADT",
            },
            verification_status=MetadataVerificationStatus.REQUIRES_VALIDATION,
            validation_note=spec.get("validation_note") or origin_reason,
            source_requirement_id=raw_item.source_requirement_id if raw_item else None,
            req_number=raw_item.req_number if raw_item else None,
            source_sheet=raw_item.source_sheet if raw_item else None,
            source_row_number=raw_item.source_row_number if raw_item else None,
        )
        if is_supporting:
            supporting_dims.append(dim_spec)
        else:
            business_dims.append(dim_spec)

    for u_item in unmatched_explicit:
        if not u_item.name or validate_semantic_noise(u_item.name, u_item.concept or u_item.name, u_item.evidence):
            continue
        business_dims.append(
            DimensionSpec(
                name=u_item.name,
                category=u_item.classification or "Business Dimension",
                primary_sap_table=u_item.suggested_sap_table,
                primary_sap_field=u_item.suggested_sap_field,
                suggested_cds_view=u_item.suggested_cds_view,
                suggested_cds_element=u_item.suggested_cds_field,
                business_aliases=list(dict.fromkeys(u_item.variants or [u_item.name])),
                associated_measures=active_measure_set,
                business_purpose=u_item.evidence or "Explicitly extracted dimension from requirements.",
                data_grain=u_item.data_grain or "",
                mandatory_or_optional="Optional",
                is_supporting=False,
                requirement_origin="Explicitly Extracted",
                validation_breakdown={
                    "source": u_item.origin,
                    "metadata_verification": "Requires validation against standalone sap_cds.db / SAP ADT",
                },
                verification_status=MetadataVerificationStatus.REQUIRES_VALIDATION,
                validation_note=u_item.validation_note or "No verified SAP TABLE.FIELD mapping found; validate directly against SAP metadata.",
                source_requirement_id=u_item.source_requirement_id,
                req_number=u_item.req_number,
                source_sheet=u_item.source_sheet,
                source_row_number=u_item.source_row_number,
            )
        )

    measure_to_dimension_map: List[Dict[str, Any]] = []
    for m_name in active_measure_set:
        m_compact = re.sub(r"[^a-z0-9]", "", m_name.casefold())
        m_spec = MEASURE_DIMENSION_COMPATIBILITY.get(m_compact)
        if m_spec:
            measure_to_dimension_map.append({"measure": m_name, **m_spec})
        else:
            measure_to_dimension_map.append({
                "measure": m_name,
                "source_sap_field": "Requires validation",
                "transactional_grain": "Requires validation",
                "compatible_dimensions": [d.name for d in business_dims],
                "organizational_dimensions": [d.primary_sap_field for d in business_dims if d.category == "Organizational Dimension" and d.primary_sap_field],
                "reporting_time_dimensions": [d.primary_sap_field for d in (business_dims + supporting_dims) if d.category == "Time Dimension" and d.primary_sap_field],
                "currency_or_unit_dependency": "Requires validation",
                "aggregation_guards": ["Confirm currency/unit keys and document item grain"],
            })

    logger.debug(
        "dimension_extractor produced %d business dimension(s), %d supporting dimension(s) across %d table(s)",
        len(business_dims),
        len(supporting_dims),
        len(active_tables),
    )

    return DimensionAnalysis(
        business_dimensions=business_dims,
        supporting_dimensions=supporting_dims,
        measure_to_dimension_map=measure_to_dimension_map,
    )
