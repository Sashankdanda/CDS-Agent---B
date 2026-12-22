"""Parameter knowledge registry (16 canonical categories).

Selectively adapted from ``cds-code-agent/backend/app/knowledge/parameters_registry.py``.
All S3D-specific validation strings removed.
"""

from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field

from src.services.analytical_cds_generation.models import (
    CDSEntityType,
    CDSLayer,
    KnowledgeRule,
    SUPPORTED_RELEASES,
    VerificationStatus,
)


class ParameterCatalogEntry(BaseModel):
    """Canonical specification for a CDS analytical parameter."""

    parameter_name: str
    category: str
    business_purpose: str
    data_type: str
    ddic_data_element: Optional[str] = None
    default_value: Optional[str] = None
    required: bool = False
    applicable_layers: List[str] = Field(default_factory=lambda: ["CUBE", "CONSUMPTION"])
    system_field_annotation: Optional[str] = None
    consumption_annotation: Optional[str] = None
    derivation_logic: str = ""
    supported_releases: List[str] = Field(default_factory=lambda: list(SUPPORTED_RELEASES))


PARAMETER_CATALOG: List[ParameterCatalogEntry] = [
    ParameterCatalogEntry(
        parameter_name="P_DisplayCurrency",
        category="DISPLAY_CURRENCY",
        business_purpose="Target reporting currency for currency_conversion",
        data_type="vdm_v_display_currency",
        ddic_data_element="VDM_V_DISPLAY_CURRENCY",
        default_value="'USD'",
        applicable_layers=["CUBE", "CONSUMPTION"],
        consumption_annotation="@Consumption.defaultValue: 'USD'",
    ),
    ParameterCatalogEntry(
        parameter_name="P_ExchangeRateType",
        category="EXCHANGE_RATE_TYPE",
        business_purpose="Exchange rate type for currency_conversion",
        data_type="kurst",
        ddic_data_element="KURST",
        default_value="'M'",
        applicable_layers=["CUBE", "CONSUMPTION"],
        consumption_annotation="@Consumption.defaultValue: 'M'",
    ),
    ParameterCatalogEntry(
        parameter_name="P_ExchangeRateDate",
        category="EXCHANGE_RATE_DATE",
        business_purpose="Key date used for exchange rate lookup",
        data_type="abap.dats",
        default_value="$session.system_date",
        applicable_layers=["CUBE", "CONSUMPTION"],
        system_field_annotation="@Environment.systemField: #SYSTEM_DATE",
    ),
    ParameterCatalogEntry(
        parameter_name="P_KeyDate",
        category="KEY_DATE",
        business_purpose="As-of key date for open items, snapshots, and aging",
        data_type="abap.dats",
        default_value="$session.system_date",
        applicable_layers=["BASIC", "COMPOSITE", "CUBE", "CONSUMPTION"],
        system_field_annotation="@Environment.systemField: #SYSTEM_DATE",
    ),
    ParameterCatalogEntry(
        parameter_name="P_Date",
        category="DATE",
        business_purpose="Single business date parameter",
        data_type="abap.dats",
        applicable_layers=["BASIC", "COMPOSITE", "CUBE", "CONSUMPTION"],
    ),
    ParameterCatalogEntry(
        parameter_name="P_StartDate",
        category="START_DATE",
        business_purpose="Inclusive start date for reporting window",
        data_type="abap.dats",
        applicable_layers=["COMPOSITE", "CUBE", "CONSUMPTION"],
    ),
    ParameterCatalogEntry(
        parameter_name="P_EndDate",
        category="END_DATE",
        business_purpose="Inclusive end date for reporting window",
        data_type="abap.dats",
        applicable_layers=["COMPOSITE", "CUBE", "CONSUMPTION"],
        system_field_annotation="@Environment.systemField: #SYSTEM_DATE",
    ),
    ParameterCatalogEntry(
        parameter_name="P_CurrentYear",
        category="CURRENT_YEAR",
        business_purpose="Current reporting year for YoY/YTD comparisons",
        data_type="abap.numc(4)",
        applicable_layers=["CONSUMPTION"],
        derivation_logic="Compare against FiscalYear/CalendarYear",
    ),
    ParameterCatalogEntry(
        parameter_name="P_PreviousYear",
        category="PREVIOUS_YEAR",
        business_purpose="Prior reporting year for YoY comparisons",
        data_type="abap.numc(4)",
        applicable_layers=["CONSUMPTION"],
        derivation_logic="P_CurrentYear - 1",
    ),
    ParameterCatalogEntry(
        parameter_name="P_FiscalYear",
        category="FISCAL_YEAR",
        business_purpose="Fiscal year filter parameter",
        data_type="gjahr",
        ddic_data_element="GJAHR",
        applicable_layers=["COMPOSITE", "CUBE", "CONSUMPTION"],
    ),
    ParameterCatalogEntry(
        parameter_name="P_FiscalPeriod",
        category="FISCAL_PERIOD",
        business_purpose="Fiscal period filter parameter",
        data_type="poper",
        ddic_data_element="POPER",
        applicable_layers=["COMPOSITE", "CUBE", "CONSUMPTION"],
    ),
    ParameterCatalogEntry(
        parameter_name="P_ReportingMonth",
        category="REPORTING_MONTH",
        business_purpose="Reporting calendar month (MM)",
        data_type="abap.numc(2)",
        applicable_layers=["CONSUMPTION"],
    ),
    ParameterCatalogEntry(
        parameter_name="P_ComparisonPeriod",
        category="COMPARISON_PERIOD",
        business_purpose="Comparison period identifier",
        data_type="abap.numc(6)",
        applicable_layers=["CONSUMPTION"],
    ),
    ParameterCatalogEntry(
        parameter_name="P_BusinessThreshold",
        category="BUSINESS_THRESHOLD",
        business_purpose="Configurable business threshold value",
        data_type="abap.dec(15,2)",
        applicable_layers=["CUBE", "CONSUMPTION"],
    ),
    ParameterCatalogEntry(
        parameter_name="P_AgingBucketDays",
        category="AGING_THRESHOLD",
        business_purpose="Aging bucket boundary in days",
        data_type="abap.int4",
        default_value="30",
        applicable_layers=["CUBE", "CONSUMPTION"],
    ),
    ParameterCatalogEntry(
        parameter_name="P_TargetUnit",
        category="USER_DEFINED",
        business_purpose="Target unit of measure for unit_conversion",
        data_type="meins",
        ddic_data_element="MEINS",
        applicable_layers=["CUBE", "CONSUMPTION"],
    ),
]


def get_parameter_rules() -> List[KnowledgeRule]:
    """Return structured governance rules for analytical CDS parameters."""
    return [
        KnowledgeRule(
            rule_id="PARAM_DISPLAY_CURRENCY",
            registry="parameters",
            description="Reporting display currency parameter used when Cube currency conversion is explicitly required.",
            applicable_layers=[CDSLayer.CUBE, CDSLayer.CONSUMPTION],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.DDIC_BASED_VIEW],
            required_conditions=["currency_conversion_required == True"],
            syntax_template="P_DisplayCurrency : vdm_v_display_currency",
            validation_logic="Use DDIC element vdm_v_display_currency (avoid unverified displaycurrency element).",
            known_errors=["ERR_WRONG_DATA_TYPE_DISPLAYCURRENCY"],
            correct_examples=["P_DisplayCurrency : vdm_v_display_currency"],
            verification_status=VerificationStatus.REFERENCE_VERIFIED,
            metadata={"default_name": "P_DisplayCurrency", "ddic_type": "vdm_v_display_currency", "fallback_abap_type": "abap.cuky"},
        ),
        KnowledgeRule(
            rule_id="PARAM_EXCHANGE_RATE_TYPE",
            registry="parameters",
            description="Exchange rate type parameter (e.g. 'M') used with currency conversion.",
            applicable_layers=[CDSLayer.CUBE, CDSLayer.CONSUMPTION],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.DDIC_BASED_VIEW],
            required_conditions=["currency_conversion_required == True"],
            syntax_template="P_ExchangeRateType : kurst",
            correct_examples=["P_ExchangeRateType : kurst"],
            verification_status=VerificationStatus.REFERENCE_VERIFIED,
            metadata={"default_name": "P_ExchangeRateType", "ddic_type": "kurst", "default_value": "'M'"},
        ),
        KnowledgeRule(
            rule_id="PARAM_REPORTING_PERIOD_DEFERRAL",
            registry="parameters",
            description="Reporting-period parameters belong in Consumption unless reusable Cube logic explicitly requires them.",
            applicable_layers=[CDSLayer.CONSUMPTION],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.PROJECTION_VIEW],
            syntax_template="P_CurrentYear : abap.numc(4)",
            verification_status=VerificationStatus.REFERENCE_VERIFIED,
        ),
        KnowledgeRule(
            rule_id="PARAM_SOURCE_FORWARDING",
            registry="parameters",
            description="Every mandatory parameter of an upstream Basic/Composite/Cube view must be declared or forwarded.",
            applicable_layers=[CDSLayer.CUBE, CDSLayer.COMPOSITE, CDSLayer.CONSUMPTION],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.DDIC_BASED_VIEW, CDSEntityType.PROJECTION_VIEW],
            syntax_template="as select from <SourceView>( P_Param : $parameters.P_Param )",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
        ),
    ]
