"""Release-aware CDS & DCL template metadata contracts and selector.

Selectively adapted from ``cds-code-agent/backend/app/knowledge/template_registry.py``.
These are metadata **contracts** (mandatory/forbidden annotations, validation rules,
skeleton references) — NOT executable Jinja2 renderers. Actual Cube/Consumption
rendering is implemented in ``analytical_cds_generation.generation`` (Slice 3C).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from src.services.analytical_cds_generation.models import CDSEntityType, SUPPORTED_RELEASES


class TemplateSpec(BaseModel):
    """Metadata contract describing a CDS or DCL template family."""

    template_id: str
    template_name: str
    template_description: str
    applicable_cds_layer: str
    applicable_cds_definition_type: str = CDSEntityType.VIEW_ENTITY.value
    supported_sap_releases: List[str] = Field(default_factory=lambda: list(SUPPORTED_RELEASES))
    selection_conditions: List[str] = Field(default_factory=list)
    required_source_types: List[str] = Field(default_factory=list)
    required_fields: List[str] = Field(default_factory=list)
    optional_fields: List[str] = Field(default_factory=list)
    mandatory_annotations: List[str] = Field(default_factory=list)
    forbidden_annotations: List[str] = Field(default_factory=list)
    parameter_definitions: List[str] = Field(default_factory=list)
    parameter_forwarding_rules: List[str] = Field(default_factory=list)
    formula_patterns: List[str] = Field(default_factory=list)
    aggregation_behavior: str = "NONE"
    exception_aggregation_behavior: str = "NONE"
    authorization_rules: List[str] = Field(default_factory=lambda: ["@AccessControl.authorizationCheck: #CHECK"])
    code_skeleton: str
    generation_instructions: List[str] = Field(default_factory=list)
    pre_generation_validation_rules: List[str] = Field(default_factory=list)
    post_generation_validation_rules: List[str] = Field(default_factory=list)
    sac_compatibility_requirements: List[str] = Field(default_factory=list)
    activation_evidence: str = "NOT_YET_SAP_ACTIVATED_OFFLINE_ONLY"


_BASIC_SKELETON = (
    "@AbapCatalog.viewEnhancementCategory: [#NONE]\n"
    "@AccessControl.authorizationCheck: #CHECK\n"
    "@EndUserText.label: '<LABEL>'\n"
    "@VDM.viewType: #BASIC\n"
    "define view entity <OBJECT_NAME>\n"
    "  <PARAMETERS>\n"
    "  as select from <SOURCE_TABLE>\n"
    "{\n  <KEYS_AND_FIELDS>\n}"
)

_TEXT_SKELETON = (
    "@AccessControl.authorizationCheck: #NOT_REQUIRED\n"
    "@EndUserText.label: '<LABEL>'\n"
    "@ObjectModel.dataCategory: #TEXT\n"
    "@ObjectModel.representativeKey: '<REP_KEY>'\n"
    "@VDM.viewType: #BASIC\n"
    "define view entity <OBJECT_NAME>\n"
    "  as select from <TEXT_TABLE>\n"
    "{\n  @Semantics.language: true\n  key <LANG_FIELD> as Language,\n  key <KEY_FIELD>,\n  @Semantics.text: true\n  <TEXT_FIELD>\n}"
)

_DIM_SKELETON = (
    "@AccessControl.authorizationCheck: #CHECK\n"
    "@Analytics.dataCategory: #DIMENSION\n"
    "@EndUserText.label: '<LABEL>'\n"
    "@ObjectModel.representativeKey: '<REP_KEY>'\n"
    "@VDM.viewType: #BASIC\n"
    "define view entity <OBJECT_NAME>\n"
    "  as select from <SOURCE>\n"
    "  <ASSOCIATIONS>\n"
    "{\n  <KEYS_AND_ATTRIBUTES>\n}"
)

_COMPOSITE_SKELETON = (
    "@AbapCatalog.viewEnhancementCategory: [#NONE]\n"
    "@AccessControl.authorizationCheck: #CHECK\n"
    "@EndUserText.label: '<LABEL>'\n"
    "@VDM.viewType: #COMPOSITE\n"
    "define view entity <OBJECT_NAME>\n"
    "  <PARAMETERS>\n"
    "  as select from <PRIMARY_SOURCE> as Source\n"
    "  <JOINS_AND_ASSOCIATIONS>\n"
    "{\n  <PROJECTED_ELEMENTS>\n}"
)

_COMPOSITE_UNION_SKELETON = (
    "@AbapCatalog.viewEnhancementCategory: [#NONE]\n"
    "@AccessControl.authorizationCheck: #CHECK\n"
    "@EndUserText.label: '<LABEL>'\n"
    "@VDM.viewType: #COMPOSITE\n"
    "define view entity <OBJECT_NAME>\n"
    "  <PARAMETERS>\n"
    "  as select from <SOURCE_A> as BranchA\n"
    "{\n  <BRANCH_A_COLUMNS>\n}\n"
    "union all\n"
    "select from <SOURCE_B> as BranchB\n"
    "{\n  <ALIGNED_BRANCH_B_COLUMNS>\n}"
)

_CUBE_SKELETON = (
    "@EndUserText.label: '<LABEL>'\n"
    "@VDM.viewType: #COMPOSITE\n"
    "@Analytics.dataCategory: #CUBE\n"
    "@Analytics.internalName: #LOCAL\n"
    "@AccessControl.authorizationCheck: #CHECK\n"
    "@Metadata.ignorePropagatedAnnotations: true\n"
    "@AbapCatalog.viewEnhancementCategory: [#NONE]\n"
    "define view entity <OBJECT_NAME>\n"
    "  <PARAMETERS>\n"
    "  as select from <SOURCE_VIEW> as Source\n"
    "  <JOINS_AND_ASSOCIATIONS>\n"
    "{\n  <KEYS_DIMENSIONS_MEASURES>\n}"
)

_TRANSIENT_QUERY_SKELETON = (
    "@AccessControl.authorizationCheck: #NOT_ALLOWED\n"
    "@EndUserText.label: '<LABEL>'\n"
    "@VDM.viewType: #CONSUMPTION\n"
    "@ObjectModel.modelingPattern: #ANALYTICAL_QUERY\n"
    "@ObjectModel.supportedCapabilities: [#ANALYTICAL_QUERY]\n"
    "define transient view entity <OBJECT_NAME>\n"
    "  provider contract analytical_query\n"
    "  <PARAMETERS>\n"
    "  as projection on <CUBE_NAME>\n"
    "{\n  <ROWS_COLUMNS_FORMULAS>\n}"
)

_CLASSIC_QUERY_SKELETON = (
    "@AbapCatalog.sqlViewName: '<SQL_VIEW_NAME>'\n"
    "@AccessControl.authorizationCheck: #CHECK\n"
    "@EndUserText.label: '<LABEL>'\n"
    "@VDM.viewType: #CONSUMPTION\n"
    "@Analytics.query: true\n"
    "define view <OBJECT_NAME>\n"
    "  as select from <CUBE_NAME>\n"
    "{\n  <ROWS_COLUMNS_FORMULAS>\n}"
)

_DCL_SKELETON = (
    "@EndUserText.label: 'Access Control for <TARGET_CDS>'\n"
    "@MappingRole: true\n"
    "define role <DCL_NAME> {\n"
    "  grant select on <TARGET_CDS>\n"
    "    where <AUTH_CONDITION>;\n"
    "}"
)


def _spec(
    tid: str,
    name: str,
    desc: str,
    layer: str,
    skeleton: str,
    *,
    def_type: str = "VIEW_ENTITY",
    releases: Optional[List[str]] = None,
    mandatory_anns: Optional[List[str]] = None,
    forbidden_anns: Optional[List[str]] = None,
    agg: str = "NONE",
    exc_agg: str = "NONE",
    formulas: Optional[List[str]] = None,
    param_defs: Optional[List[str]] = None,
    auth_rules: Optional[List[str]] = None,
) -> TemplateSpec:
    return TemplateSpec(
        template_id=tid,
        template_name=name,
        template_description=desc,
        applicable_cds_layer=layer,
        applicable_cds_definition_type=def_type,
        supported_sap_releases=releases or list(SUPPORTED_RELEASES),
        mandatory_annotations=mandatory_anns or [],
        forbidden_annotations=forbidden_anns or ["@Datasphere.*"],
        parameter_definitions=param_defs or [],
        formula_patterns=formulas or [],
        aggregation_behavior=agg,
        exception_aggregation_behavior=exc_agg,
        authorization_rules=auth_rules or ["@AccessControl.authorizationCheck: #CHECK"],
        code_skeleton=skeleton,
        sac_compatibility_requirements=(
            ["Direct S/4HANA Live InA consumption (requires ADT syntax verification)"]
            if layer in ("CUBE", "CONSUMPTION")
            else []
        ),
    )


def build_default_templates() -> List[TemplateSpec]:
    """Return the core release-aware CDS & DCL template metadata contracts."""
    return [
        # Basic & Master-Data / Text
        _spec("BASIC_TRANSACTIONAL", "Basic Transactional View", "Basic CDS View Entity.", "BASIC", _BASIC_SKELETON, mandatory_anns=["@VDM.viewType: #BASIC", "@AccessControl.authorizationCheck", "@EndUserText.label"], forbidden_anns=["@Analytics.dataCategory: #CUBE", "@Analytics.query: true", "@Datasphere.*"]),
        _spec("TEXT_LANGUAGE_DEPENDENT", "Language-Dependent Text View", "Text CDS view with @Semantics.language and @Semantics.text.", "TEXT", _TEXT_SKELETON, mandatory_anns=["@ObjectModel.dataCategory: #TEXT", "@Semantics.language: true", "@Semantics.text: true"], auth_rules=["@AccessControl.authorizationCheck: #NOT_REQUIRED"]),
        _spec("DIMENSION_STANDARD", "Standard Dimension View", "Analytical Dimension CDS View Entity.", "DIMENSION", _DIM_SKELETON, mandatory_anns=["@Analytics.dataCategory: #DIMENSION", "@ObjectModel.representativeKey"]),
        # Composite & Multi-CDS Integration
        _spec("COMPOSITE_JOIN", "Composite Multi-Source Join View", "Composite view joining multiple Basic/Interface CDS views.", "COMPOSITE", _COMPOSITE_SKELETON, mandatory_anns=["@VDM.viewType: #COMPOSITE"]),
        _spec("COMPOSITE_UNION", "Composite Union View", "Composite view using UNION ALL across compatible streams.", "COMPOSITE", _COMPOSITE_UNION_SKELETON, mandatory_anns=["@VDM.viewType: #COMPOSITE"]),
        _spec("COMPOSITE_PRE_AGGREGATION", "Composite Pre-Aggregation View", "Composite view aligning granularity via GROUP BY before Cube consumption.", "COMPOSITE", _COMPOSITE_SKELETON, mandatory_anns=["@VDM.viewType: #COMPOSITE"], agg="GROUP_BY"),
        # Analytical Cube
        _spec("CUBE_STANDARD", "Standard Analytical Cube", "Analytical Cube View Entity (@VDM.viewType:#COMPOSITE, @Analytics.dataCategory:#CUBE).", "CUBE", _CUBE_SKELETON, mandatory_anns=["@VDM.viewType: #COMPOSITE", "@Analytics.dataCategory: #CUBE", "@Aggregation.default"], forbidden_anns=["@Analytics.query", "@AnalyticsDetails.query.formula", "@Datasphere.*"], agg="ADDITIVE"),
        _spec("CUBE_PARAMETERIZED", "Parameterized Analytical Cube", "Analytical Cube with input parameters and forwarding.", "CUBE", _CUBE_SKELETON, mandatory_anns=["@VDM.viewType: #COMPOSITE", "@Analytics.dataCategory: #CUBE"], forbidden_anns=["@Analytics.query", "@Datasphere.*"], agg="ADDITIVE"),
        _spec("CUBE_CURRENCY_CONVERSION", "Currency-Conversion Analytical Cube", "Cube performing currency_conversion() with P_DisplayCurrency and P_ExchangeRateType.", "CUBE", _CUBE_SKELETON, mandatory_anns=["@VDM.viewType: #COMPOSITE", "@Analytics.dataCategory: #CUBE", "@Semantics.amount.currencyCode"], forbidden_anns=["@Analytics.query", "@Datasphere.*"], param_defs=["P_DisplayCurrency : vdm_v_display_currency", "P_ExchangeRateType : kurst"], agg="ADDITIVE"),
        _spec("CUBE_QUANTITY_CONVERSION", "Quantity-Conversion Analytical Cube", "Cube performing unit_conversion() across compatible UoMs.", "CUBE", _CUBE_SKELETON, mandatory_anns=["@VDM.viewType: #COMPOSITE", "@Analytics.dataCategory: #CUBE", "@Semantics.quantity.unitOfMeasure"], forbidden_anns=["@Analytics.query", "@Datasphere.*"], param_defs=["P_TargetUnit : meins"], agg="ADDITIVE"),
        _spec("CUBE_MULTI_SOURCE", "Multi-Source Analytical Cube", "Analytical Cube built over a multi-CDS Composite layer.", "CUBE", _CUBE_SKELETON, mandatory_anns=["@VDM.viewType: #COMPOSITE", "@Analytics.dataCategory: #CUBE"], forbidden_anns=["@Analytics.query", "@Datasphere.*"], agg="ADDITIVE"),
        # Consumption Analytical Queries
        _spec("CONSUMPTION_TRANSIENT_ANALYTICAL_QUERY", "Transient Analytical Projection Query", "Modern S/4HANA 2023/2025 transient view entity with provider contract analytical_query.", "CONSUMPTION", _TRANSIENT_QUERY_SKELETON, def_type="PROJECTION_VIEW", releases=["2023", "2025"], mandatory_anns=["@AccessControl.authorizationCheck: #NOT_ALLOWED", "provider contract analytical_query"], forbidden_anns=["@Analytics.query: true", "@AbapCatalog.sqlViewName", "@Analytics.dataCategory: #CUBE", "@AnalyticsDetails.query.formula", "@Datasphere.*"], auth_rules=["@AccessControl.authorizationCheck: #NOT_ALLOWED"]),
        _spec("CONSUMPTION_PARAMETERIZED_QUERY", "Parameterized Analytical Query", "Transient analytical query forwarding Cube parameters.", "CONSUMPTION", _TRANSIENT_QUERY_SKELETON, def_type="PROJECTION_VIEW", releases=["2023", "2025"], mandatory_anns=["@AccessControl.authorizationCheck: #NOT_ALLOWED", "provider contract analytical_query"], forbidden_anns=["@Analytics.query: true", "@AbapCatalog.sqlViewName", "@AnalyticsDetails.query.formula", "@Datasphere.*"], auth_rules=["@AccessControl.authorizationCheck: #NOT_ALLOWED"]),
        _spec("CONSUMPTION_FORMULA_MEASURES", "Analytical Query With Formulas", "Transient query computing inline ratios/margins via @Aggregation.default: #FORMULA + ratio_of.", "CONSUMPTION", _TRANSIENT_QUERY_SKELETON, def_type="PROJECTION_VIEW", releases=["2023", "2025"], mandatory_anns=["@AccessControl.authorizationCheck: #NOT_ALLOWED", "@Aggregation.default: #FORMULA", "provider contract analytical_query"], forbidden_anns=["@Analytics.query: true", "@AnalyticsDetails.query.formula", "@AbapCatalog.sqlViewName", "@Datasphere.*"], formulas=["ratio_of( portion => <num>, total => <den> )"], auth_rules=["@AccessControl.authorizationCheck: #NOT_ALLOWED"]),
        _spec("CONSUMPTION_DISTINCT_COUNT", "Analytical Query With Distinct Count", "Transient query counting distinct keys via exceptionAggregationSteps #COUNT_DISTINCT.", "CONSUMPTION", _TRANSIENT_QUERY_SKELETON, def_type="PROJECTION_VIEW", releases=["2023", "2025"], mandatory_anns=["@AccessControl.authorizationCheck: #NOT_ALLOWED", "@Aggregation.default: #FORMULA", "@AnalyticsDetails.exceptionAggregationSteps"], forbidden_anns=["@Analytics.query: true", "@AnalyticsDetails.query.formula", "@Datasphere.*"], exc_agg="COUNT_DISTINCT", auth_rules=["@AccessControl.authorizationCheck: #NOT_ALLOWED"]),
        _spec("CONSUMPTION_CLASSIC_ANALYTICAL_QUERY", "Classic DDIC Analytical Query (Legacy 2023)", "Legacy @Analytics.query: true DDIC view (deprecated for new dev in 2025).", "CONSUMPTION", _CLASSIC_QUERY_SKELETON, def_type="DDIC_BASED_VIEW", releases=["2023"], mandatory_anns=["@AbapCatalog.sqlViewName", "@VDM.viewType: #CONSUMPTION", "@Analytics.query: true"], forbidden_anns=["provider contract analytical_query", "define transient view entity", "@Datasphere.*"]),
        # DCL
        _spec("DCL_CUBE_AUTHORIZATION", "Cube Analytical DCL Role", "CDS Access Control protecting an Analytical Cube.", "DCL", _DCL_SKELETON, def_type="ACCESS_CONTROL", mandatory_anns=["@MappingRole: true"], forbidden_anns=["@VDM.*", "@Analytics.*", "@Aggregation.*"]),
    ]


class TemplateRegistry:
    """Standalone release-aware registry of CDS & DCL template contracts."""

    def __init__(self) -> None:
        self.templates: List[TemplateSpec] = build_default_templates()
        self.by_id: Dict[str, TemplateSpec] = {t.template_id: t for t in self.templates}

    def get(self, template_id: str) -> Optional[TemplateSpec]:
        return self.by_id.get((template_id or "").strip().upper())

    def list_by_layer(self, layer: str, release: str = "2023") -> List[TemplateSpec]:
        rel = str(release or "").strip()
        if rel not in SUPPORTED_RELEASES:
            return []
        lu = (layer or "").strip().upper()
        return [
            t
            for t in self.templates
            if t.applicable_cds_layer.upper() == lu and rel in t.supported_sap_releases
        ]

    @staticmethod
    def is_contract_ready(spec: TemplateSpec) -> Tuple[bool, List[str]]:
        missing: List[str] = []
        if not spec.code_skeleton.strip():
            missing.append("code_skeleton")
        if not spec.mandatory_annotations:
            missing.append("mandatory_annotations")
        return len(missing) == 0, missing

    def summary(self) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for t in self.templates:
            counts[t.applicable_cds_layer] = counts.get(t.applicable_cds_layer, 0) + 1
        return counts


class TemplateSelector:
    """Selects compatible template metadata contracts by layer, release, and capability flags."""

    def __init__(self, registry: Optional[TemplateRegistry] = None) -> None:
        self.registry = registry or TemplateRegistry()

    def select_for_object(
        self,
        *,
        cds_layer: str,
        object_type: str = "",
        release: str = "2023",
        has_parameters: bool = False,
        currency_conversion: bool = False,
        quantity_conversion: bool = False,
        has_formulas: bool = False,
        has_distinct_count: bool = False,
        has_union: bool = False,
        has_joins: bool = False,
        multi_source: bool = False,
    ) -> List[TemplateSpec]:
        rel = str(release or "").strip()
        if rel not in SUPPORTED_RELEASES:
            return []
        layer = (cds_layer or "").strip().upper()
        ot = (object_type or "").strip().upper()
        selected_ids: List[str] = []

        if layer == "BASIC":
            selected_ids.append("BASIC_TRANSACTIONAL")
        elif layer == "TEXT":
            selected_ids.append("TEXT_LANGUAGE_DEPENDENT")
        elif layer == "DIMENSION":
            selected_ids.append("DIMENSION_STANDARD")
        elif layer in ("COMPOSITE", "UNION", "PRE_AGGREGATION"):
            if has_union or layer == "UNION":
                selected_ids.append("COMPOSITE_UNION")
            elif layer == "PRE_AGGREGATION":
                selected_ids.append("COMPOSITE_PRE_AGGREGATION")
            else:
                selected_ids.append("COMPOSITE_JOIN")
        elif layer == "CUBE":
            selected_ids.append("CUBE_MULTI_SOURCE" if multi_source else "CUBE_STANDARD")
            if has_parameters:
                selected_ids.append("CUBE_PARAMETERIZED")
            if currency_conversion:
                selected_ids.append("CUBE_CURRENCY_CONVERSION")
            if quantity_conversion:
                selected_ids.append("CUBE_QUANTITY_CONVERSION")
        elif layer == "CONSUMPTION":
            if ot == "CLASSIC_ANALYTICAL_QUERY" and rel == "2023":
                selected_ids.append("CONSUMPTION_CLASSIC_ANALYTICAL_QUERY")
            else:
                selected_ids.append("CONSUMPTION_TRANSIENT_ANALYTICAL_QUERY")
            if has_parameters:
                selected_ids.append("CONSUMPTION_PARAMETERIZED_QUERY")
            if has_formulas:
                selected_ids.append("CONSUMPTION_FORMULA_MEASURES")
            if has_distinct_count:
                selected_ids.append("CONSUMPTION_DISTINCT_COUNT")
        elif layer == "DCL":
            selected_ids.append("DCL_CUBE_AUTHORIZATION")

        out = [self.registry.get(tid) for tid in selected_ids]
        return [t for t in out if t is not None and rel in t.supported_sap_releases]
