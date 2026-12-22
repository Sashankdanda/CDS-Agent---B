"""Release-aware ABAP CDS annotation knowledge registry.

Selectively adapted from ``cds-code-agent/backend/app/knowledge/annotations_registry.py``.
All S3D-specific notes removed so rules apply cleanly to any configured SAP S/4HANA
2023/2025 system.
"""

from __future__ import annotations

from typing import List, Optional

from src.services.analytical_cds_generation.models import (
    CDSEntityType,
    CDSLayer,
    KnowledgeRule,
    VerificationStatus,
)


def resolve_aggregation_annotation_name(
    entity_type: CDSEntityType = CDSEntityType.VIEW_ENTITY,
    sap_release: str = "",
) -> str:
    """Return release-compatible field aggregation annotation name.

    CDS View Entities (``define view entity``) and S/4HANA 2020+ (S4CORE >= 105 /
    SAP_BASIS >= 755) standardize ``@Aggregation.default``; ``@DefaultAggregation``
    is the legacy DDIC-based view form.
    """
    if entity_type in (CDSEntityType.VIEW_ENTITY, CDSEntityType.PROJECTION_VIEW):
        return "Aggregation.default"
    rel_u = (sap_release or "").upper()
    if any(
        tok in rel_u
        for tok in ("755", "756", "757", "758", "816", "105", "106", "107", "108", "109", "2020", "2021", "2022", "2023", "2025")
    ):
        return "Aggregation.default"
    return "DefaultAggregation"


def resolve_semantics_currency_required(entity_type: CDSEntityType = CDSEntityType.VIEW_ENTITY) -> bool:
    """Classic DDIC views require ``@Semantics.currencyCode: true`` on CUKY; View Entities require ``@Semantics.amount.currencyCode`` on CURR."""
    return entity_type == CDSEntityType.DDIC_BASED_VIEW


def get_annotation_rules() -> List[KnowledgeRule]:
    """Return structured annotation rules covering Common, Basic, Text, Dimension, Composite, Cube, and Consumption."""
    return [
        KnowledgeRule(
            rule_id="ANN_HEADER_ENDUSERTEXT_LABEL",
            registry="annotations",
            description="@EndUserText.label provides the business-readable short description (<=60 chars recommended).",
            applicable_layers=[CDSLayer.COMMON, CDSLayer.BASIC, CDSLayer.COMPOSITE, CDSLayer.CUBE, CDSLayer.DIMENSION, CDSLayer.TEXT],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.DDIC_BASED_VIEW],
            required_conditions=["Always recommended on Cube header and custom calculated fields"],
            syntax_template="@EndUserText.label: '<Label>'",
            validation_logic="Must be a non-empty single-quoted literal <= 60 characters.",
            correct_examples=["@EndUserText.label: 'Sales Billing Cube'"],
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "MANDATORY", "scope": "HEADER"},
        ),
        KnowledgeRule(
            rule_id="ANN_HEADER_VDM_VIEWTYPE",
            registry="annotations",
            description="@VDM.viewType classifies the VDM layer. Analytical Cubes belong to #COMPOSITE.",
            applicable_layers=[CDSLayer.BASIC, CDSLayer.COMPOSITE, CDSLayer.CUBE, CDSLayer.DIMENSION, CDSLayer.CONSUMPTION],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.DDIC_BASED_VIEW, CDSEntityType.PROJECTION_VIEW],
            allowed_values=["#BASIC", "#COMPOSITE", "#CONSUMPTION"],
            syntax_template="@VDM.viewType: #COMPOSITE",
            validation_logic="Cube views must use #COMPOSITE; never #BASIC or #CONSUMPTION.",
            conflicts=["@VDM.viewType: #CONSUMPTION inside Cube"],
            correct_examples=["@VDM.viewType: #COMPOSITE"],
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "MANDATORY", "scope": "HEADER"},
        ),
        KnowledgeRule(
            rule_id="ANN_HEADER_ANALYTICS_CUBE",
            registry="annotations",
            description="@Analytics.dataCategory: #CUBE designates the CDS view as an analytical star-schema cube.",
            applicable_layers=[CDSLayer.CUBE],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.DDIC_BASED_VIEW],
            allowed_values=["#CUBE"],
            dependencies=["ANN_HEADER_VDM_VIEWTYPE"],
            syntax_template="@Analytics.dataCategory: #CUBE",
            validation_logic="Mandatory for analytical Cube; requires at least one measure or key.",
            correct_examples=["@Analytics.dataCategory: #CUBE"],
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "MANDATORY", "scope": "HEADER"},
        ),
        KnowledgeRule(
            rule_id="ANN_HEADER_ANALYTICS_INTERNAL_NAME",
            registry="annotations",
            description="@Analytics.internalName: #LOCAL enables concise field/element exposure without legacy DDIC name truncation.",
            applicable_layers=[CDSLayer.CUBE, CDSLayer.DIMENSION],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.DDIC_BASED_VIEW],
            allowed_values=["#LOCAL"],
            syntax_template="@Analytics.internalName: #LOCAL",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "CONDITIONAL", "scope": "HEADER"},
        ),
        KnowledgeRule(
            rule_id="ANN_HEADER_OBJECTMODEL_MODELING_PATTERN_CUBE",
            registry="annotations",
            description="@ObjectModel.modelingPattern: #ANALYTICAL_CUBE marks the Cube under S/4HANA ObjectModel governance.",
            applicable_layers=[CDSLayer.CUBE],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY],
            allowed_values=["#ANALYTICAL_CUBE"],
            dependencies=["ANN_HEADER_OBJECTMODEL_CAPABILITIES_CUBE"],
            syntax_template="@ObjectModel.modelingPattern: #ANALYTICAL_CUBE",
            validation_logic="Verify target SAP release support during ADT checkrun.",
            verification_status=VerificationStatus.PROPOSED,
            metadata={"classification": "CONDITIONAL", "scope": "HEADER"},
        ),
        KnowledgeRule(
            rule_id="ANN_HEADER_OBJECTMODEL_CAPABILITIES_CUBE",
            registry="annotations",
            description="@ObjectModel.supportedCapabilities: [#ANALYTICAL_PROVIDER] declares analytical query consumption support.",
            applicable_layers=[CDSLayer.CUBE],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY],
            allowed_values=["[#ANALYTICAL_PROVIDER]"],
            syntax_template="@ObjectModel.supportedCapabilities: [#ANALYTICAL_PROVIDER]",
            validation_logic="Verify target SAP release support during ADT checkrun.",
            verification_status=VerificationStatus.PROPOSED,
            metadata={"classification": "CONDITIONAL", "scope": "HEADER"},
        ),
        KnowledgeRule(
            rule_id="ANN_HEADER_ACCESS_CONTROL",
            registry="annotations",
            description="@AccessControl.authorizationCheck controls DCL enforcement. #CHECK requires a matching DCL role for row-level security.",
            applicable_layers=[CDSLayer.COMMON, CDSLayer.BASIC, CDSLayer.COMPOSITE, CDSLayer.CUBE, CDSLayer.DIMENSION, CDSLayer.TEXT],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.DDIC_BASED_VIEW],
            allowed_values=["#CHECK", "#NOT_REQUIRED", "#PRIVILEGED_ONLY"],
            syntax_template="@AccessControl.authorizationCheck: #CHECK",
            validation_logic="Never silently switch #CHECK to #NOT_REQUIRED to bypass warnings.",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "MANDATORY", "scope": "HEADER"},
        ),
        KnowledgeRule(
            rule_id="ANN_HEADER_IGNORE_PROPAGATED",
            registry="annotations",
            description="@Metadata.ignorePropagatedAnnotations: true requires explicit restatement of all semantic and aggregation annotations.",
            applicable_layers=[CDSLayer.COMMON, CDSLayer.BASIC, CDSLayer.COMPOSITE, CDSLayer.CUBE],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.DDIC_BASED_VIEW],
            allowed_values=["true", "false"],
            syntax_template="@Metadata.ignorePropagatedAnnotations: true",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "MANDATORY", "scope": "HEADER"},
        ),
        KnowledgeRule(
            rule_id="ANN_HEADER_USAGETYPE",
            registry="annotations",
            description="@ObjectModel.usageType documents query service quality, size category, and data class.",
            applicable_layers=[CDSLayer.COMMON, CDSLayer.BASIC, CDSLayer.COMPOSITE, CDSLayer.CUBE, CDSLayer.DIMENSION],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.DDIC_BASED_VIEW],
            syntax_template="@ObjectModel.usageType: { serviceQuality: #C, sizeCategory: #XL, dataClass: #TRANSACTIONAL }",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "OPTIONAL", "scope": "HEADER"},
        ),
        KnowledgeRule(
            rule_id="ANN_HEADER_VIEW_ENHANCEMENT",
            registry="annotations",
            description="@AbapCatalog.viewEnhancementCategory controls customer extension compatibility.",
            applicable_layers=[CDSLayer.COMMON, CDSLayer.CUBE, CDSLayer.COMPOSITE],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.DDIC_BASED_VIEW],
            allowed_values=["[#NONE]", "[#PROJECTION_LIST]", "[#GROUP_BY]", "[#UNION]"],
            syntax_template="@AbapCatalog.viewEnhancementCategory: [#NONE]",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "CONDITIONAL", "scope": "HEADER"},
        ),
        KnowledgeRule(
            rule_id="ANN_FIELD_AGGREGATION_DEFAULT",
            registry="annotations",
            description="@Aggregation.default sets analytical aggregation behavior on Cube measures (replaces legacy @DefaultAggregation).",
            applicable_layers=[CDSLayer.CUBE],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.DDIC_BASED_VIEW],
            allowed_values=["#SUM", "#MIN", "#MAX", "#NONE", "#FORMULA"],
            data_type_restrictions=["CURR", "QUAN", "DEC", "DECFLOAT16", "DECFLOAT34", "INT4", "INT8", "FLTP"],
            syntax_template="@Aggregation.default: #SUM",
            validation_logic="Never assign #SUM to dimensions, identifiers, keys, dates, currency/unit codes, percentages, ratios, prices, or exchange rates.",
            known_errors=["ERR_SUM_ON_NON_ADDITIVE"],
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "MANDATORY", "scope": "FIELD", "legacy_alias": "DefaultAggregation"},
        ),
        KnowledgeRule(
            rule_id="ANN_FIELD_SEMANTICS_AMOUNT_CURR",
            registry="annotations",
            description="@Semantics.amount.currencyCode binds a monetary measure to its projected currency key field.",
            applicable_layers=[CDSLayer.BASIC, CDSLayer.COMPOSITE, CDSLayer.CUBE],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.DDIC_BASED_VIEW],
            data_type_restrictions=["CURR"],
            syntax_template="@Semantics.amount.currencyCode: '<CurrencyFieldAlias>'",
            known_errors=["ERR_MISSING_CURRENCY_REF"],
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "MANDATORY", "scope": "FIELD"},
        ),
        KnowledgeRule(
            rule_id="ANN_FIELD_SEMANTICS_QUAN_UNIT",
            registry="annotations",
            description="@Semantics.quantity.unitOfMeasure binds a quantity measure to its projected unit field.",
            applicable_layers=[CDSLayer.BASIC, CDSLayer.COMPOSITE, CDSLayer.CUBE],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.DDIC_BASED_VIEW],
            data_type_restrictions=["QUAN"],
            syntax_template="@Semantics.quantity.unitOfMeasure: '<UnitFieldAlias>'",
            known_errors=["ERR_MISSING_UNIT_REF"],
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "MANDATORY", "scope": "FIELD"},
        ),
        KnowledgeRule(
            rule_id="ANN_FIELD_SEMANTICS_CURRENCY_CODE",
            registry="annotations",
            description="@Semantics.currencyCode: true marks a CUKY key field in classic DDIC views; superseded by @Semantics.amount.currencyCode on CURR fields in strict View Entities.",
            applicable_layers=[CDSLayer.BASIC, CDSLayer.COMPOSITE, CDSLayer.CUBE],
            applicable_entity_types=[CDSEntityType.DDIC_BASED_VIEW, CDSEntityType.VIEW_ENTITY],
            allowed_values=["true"],
            syntax_template="@Semantics.currencyCode: true",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "CONDITIONAL", "scope": "FIELD"},
        ),
        KnowledgeRule(
            rule_id="ANN_FIELD_SEMANTICS_UNIT_CODE",
            registry="annotations",
            description="@Semantics.unitOfMeasure: true marks a UNIT field in classic DDIC views; superseded by @Semantics.quantity.unitOfMeasure on QUAN fields in strict View Entities.",
            applicable_layers=[CDSLayer.BASIC, CDSLayer.COMPOSITE, CDSLayer.CUBE],
            applicable_entity_types=[CDSEntityType.DDIC_BASED_VIEW, CDSEntityType.VIEW_ENTITY],
            allowed_values=["true"],
            syntax_template="@Semantics.unitOfMeasure: true",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "CONDITIONAL", "scope": "FIELD"},
        ),
        KnowledgeRule(
            rule_id="ANN_FIELD_FOREIGN_KEY_ASSOC",
            registry="annotations",
            description="@ObjectModel.foreignKey.association links a dimension field to an exposed Dimension association.",
            applicable_layers=[CDSLayer.CUBE, CDSLayer.DIMENSION, CDSLayer.COMPOSITE],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.DDIC_BASED_VIEW],
            syntax_template="@ObjectModel.foreignKey.association: '_Association'",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "CONDITIONAL", "scope": "FIELD"},
        ),
        KnowledgeRule(
            rule_id="ANN_FIELD_TEXT_ASSOC",
            registry="annotations",
            description="@ObjectModel.text.association links a dimension/key field to an exposed Text View association.",
            applicable_layers=[CDSLayer.DIMENSION, CDSLayer.CUBE],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.DDIC_BASED_VIEW],
            syntax_template="@ObjectModel.text.association: '_Text'",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "OPTIONAL", "scope": "FIELD"},
        ),
        KnowledgeRule(
            rule_id="ANN_DIMENSION_CATEGORY",
            registry="annotations",
            description="Dimension View uses @Analytics.dataCategory: #DIMENSION and @ObjectModel.representativeKey.",
            applicable_layers=[CDSLayer.DIMENSION],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.DDIC_BASED_VIEW],
            syntax_template="@Analytics.dataCategory: #DIMENSION",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "REFERENCE", "scope": "HEADER"},
        ),
        KnowledgeRule(
            rule_id="ANN_TEXT_CATEGORY",
            registry="annotations",
            description="Text View uses @ObjectModel.dataCategory: #TEXT, @Semantics.text: true, and @Semantics.language: true.",
            applicable_layers=[CDSLayer.TEXT],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.DDIC_BASED_VIEW],
            syntax_template="@ObjectModel.dataCategory: #TEXT",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "REFERENCE", "scope": "HEADER"},
        ),
        KnowledgeRule(
            rule_id="ANN_FUTURE_CONSUMPTION_BOUNDARY",
            registry="annotations",
            description="Consumption query annotations (@AnalyticsDetails.query.*, @AnalyticsDetails.exceptionAggregationSteps, @Aggregation.default: #FORMULA) belong ONLY in Consumption views.",
            applicable_layers=[CDSLayer.CONSUMPTION],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.PROJECTION_VIEW],
            conflicts=["Cube layer (@Analytics.dataCategory: #CUBE)"],
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "GOVERNANCE", "scope": "HEADER"},
        ),
        KnowledgeRule(
            rule_id="ANN_TRANSIENT_QUERY_AUTH_NOT_ALLOWED",
            registry="annotations",
            description="Transient analytical queries (provider contract analytical_query) MUST declare @AccessControl.authorizationCheck: #NOT_ALLOWED.",
            applicable_layers=[CDSLayer.CONSUMPTION],
            applicable_entity_types=[CDSEntityType.PROJECTION_VIEW, CDSEntityType.VIEW_ENTITY],
            allowed_values=["#NOT_ALLOWED"],
            syntax_template="@AccessControl.authorizationCheck: #NOT_ALLOWED",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "MANDATORY", "scope": "HEADER"},
        ),
        KnowledgeRule(
            rule_id="ANN_TRANSIENT_QUERY_OBJECTMODEL",
            registry="annotations",
            description="Transient analytical projection views declare @ObjectModel.modelingPattern: #ANALYTICAL_QUERY and @ObjectModel.supportedCapabilities: [#ANALYTICAL_QUERY].",
            applicable_layers=[CDSLayer.CONSUMPTION],
            applicable_entity_types=[CDSEntityType.PROJECTION_VIEW],
            allowed_values=["#ANALYTICAL_QUERY"],
            conflicts=["@Analytics.query: true", "@AbapCatalog.sqlViewName"],
            syntax_template="@ObjectModel.modelingPattern: #ANALYTICAL_QUERY\n@ObjectModel.supportedCapabilities: [#ANALYTICAL_QUERY]",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "MANDATORY", "scope": "HEADER"},
        ),
        KnowledgeRule(
            rule_id="ANN_CLASSIC_QUERY_DEPRECATED_2025",
            registry="annotations",
            description="Classic DDIC analytical query (@Analytics.query: true) is supported for backward compatibility in 2023 and deprecated for new dev in 2025.",
            applicable_layers=[CDSLayer.CONSUMPTION],
            applicable_entity_types=[CDSEntityType.DDIC_BASED_VIEW],
            supported_releases=["2023"],
            syntax_template="@Analytics.query: true",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "CONDITIONAL", "scope": "HEADER", "deprecated_in": ["2025"]},
        ),
        KnowledgeRule(
            rule_id="ANN_FIELD_AGGREGATION_FORMULA_PAIR",
            registry="annotations",
            description="Analytical query formula elements pair @Aggregation.default: #FORMULA with inline ratio_of/arithmetic (transient) or @AnalyticsDetails.query.formula (classic 2023).",
            applicable_layers=[CDSLayer.CONSUMPTION],
            applicable_entity_types=[CDSEntityType.PROJECTION_VIEW, CDSEntityType.DDIC_BASED_VIEW],
            syntax_template="@Aggregation.default: #FORMULA",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "MANDATORY", "scope": "FIELD"},
        ),
        KnowledgeRule(
            rule_id="ANN_FIELD_EXCEPTION_AGGREGATION_DISTINCT",
            registry="annotations",
            description="@AnalyticsDetails.exceptionAggregationSteps supports #COUNT_DISTINCT over projected dimension elements paired with cast( 1 as abap.int4 ).",
            applicable_layers=[CDSLayer.CONSUMPTION],
            applicable_entity_types=[CDSEntityType.PROJECTION_VIEW, CDSEntityType.DDIC_BASED_VIEW],
            allowed_values=["#SUM", "#AVG", "#MIN", "#MAX", "#COUNT", "#COUNT_DISTINCT", "#FIRST", "#LAST"],
            syntax_template="@AnalyticsDetails.exceptionAggregationSteps: [{ exceptionAggregationBehavior: #COUNT_DISTINCT, exceptionAggregationElements: ['Customer'] }]\ncast( 1 as abap.int4 ) as DistinctCustomerCount",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "CONDITIONAL", "scope": "FIELD"},
        ),
        KnowledgeRule(
            rule_id="ANN_PARAM_CONSUMPTION_DEFAULT_VALUE",
            registry="annotations",
            description="@Consumption.defaultValue provides a default parameter value on Cube and Consumption parameters.",
            applicable_layers=[CDSLayer.CUBE, CDSLayer.CONSUMPTION],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.DDIC_BASED_VIEW, CDSEntityType.PROJECTION_VIEW],
            syntax_template="@Consumption.defaultValue: 'M'",
            verification_status=VerificationStatus.REFERENCE_VERIFIED,
            metadata={"classification": "OPTIONAL", "scope": "PARAMETER"},
        ),
        KnowledgeRule(
            rule_id="ANN_PARAM_ENVIRONMENT_SYSTEM_FIELD",
            registry="annotations",
            description="@Environment.systemField binds a parameter to an ABAP system field such as #SYSTEM_DATE or #SYSTEM_LANGUAGE.",
            applicable_layers=[CDSLayer.CUBE, CDSLayer.CONSUMPTION],
            applicable_entity_types=[CDSEntityType.VIEW_ENTITY, CDSEntityType.DDIC_BASED_VIEW, CDSEntityType.PROJECTION_VIEW],
            allowed_values=["#SYSTEM_DATE", "#SYSTEM_LANGUAGE", "#USER"],
            syntax_template="@Environment.systemField: #SYSTEM_DATE",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
            metadata={"classification": "OPTIONAL", "scope": "PARAMETER"},
        ),
    ]


class AnnotationsRegistry:
    """Lookup helper over structured ABAP CDS annotation rules."""

    def __init__(self) -> None:
        self.rules: List[KnowledgeRule] = get_annotation_rules()
        self.by_id = {r.rule_id: r for r in self.rules}

    def get(self, rule_id: str) -> Optional[KnowledgeRule]:
        return self.by_id.get(rule_id)

    def list_for(
        self,
        *,
        layer: Optional[CDSLayer] = None,
        entity_type: Optional[CDSEntityType] = None,
        release: str = "2023",
    ) -> List[KnowledgeRule]:
        out: List[KnowledgeRule] = []
        rel = str(release or "").strip()
        for r in self.rules:
            if rel and r.supported_releases and rel not in r.supported_releases:
                continue
            if layer and r.applicable_layers and layer not in r.applicable_layers:
                continue
            if entity_type and r.applicable_entity_types and entity_type not in r.applicable_entity_types:
                continue
            out.append(r)
        return out

    @staticmethod
    def resolve_aggregation_annotation(
        entity_type: CDSEntityType = CDSEntityType.VIEW_ENTITY,
        sap_release: str = "2023",
    ) -> str:
        return resolve_aggregation_annotation_name(entity_type=entity_type, sap_release=sap_release)
