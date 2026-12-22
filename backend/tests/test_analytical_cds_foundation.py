"""Offline unit tests for Slice 3A: Analytical CDS Generation Foundation.

Covers:
- FormulaRegistry lookup & KPI recommendation
- FormulaIR validation
- FormulaCompiler across all 4 strategies (S/4HANA 2023 & 2025)
- Division-by-zero, percentage, currency & quantity semantics
- Release-specific annotations & unsupported release rejection
- Parameter registry & cross-layer dependency validation
- TemplateRegistry contracts & TemplateSelector
- AnalyticalModel multi-CDS schema & consistency validation
- Regressions for the two fixed standalone bugs (validate-memory kwarg & target_sap_release)
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient
from pydantic import ValidationError

from src.config import Settings
from src.services.analytical_cds_generation import (
    AggregationBehavior,
    AnalyticalAssociationSpec,
    AnalyticalFieldRef,
    AnalyticalJoinSpec,
    AnalyticalMeasureSpec,
    AnalyticalModel,
    AnalyticalRole,
    AnalyticalSourceView,
    AnnotationsRegistry,
    CDSEntityType,
    CDSLayer,
    CompatibilityEngine,
    CompatibilityStatus,
    ConsumptionQuerySpec,
    FormulaCompiler,
    FormulaIR,
    FormulaRegistry,
    MeasureCategory,
    ParameterDependencyPlanner,
    ReleaseContextService,
    TemplateRegistry,
    TemplateSelector,
    get_formula_documentation_audit,
    resolve_aggregation_annotation_name,
    resolve_semantics_currency_required,
)


# ==============================================================================
# FormulaRegistry & FormulaIR Validation
# ==============================================================================


class TestFormulaRegistryAndIR:
    def test_registry_loads_all_40_definitions_and_lookup(self):
        reg = FormulaRegistry()
        assert len(reg.formulas) == 40
        assert reg.get("FORMULA_GROSS_MARGIN_PCT") is not None
        assert reg.get("FORMULA_REVENUE_TO_COST_RATIO") is not None
        assert reg.get("formula_gross_profit") is not None
        assert reg.get("DOES_NOT_EXIST") is None

    def test_registry_filters_by_release_and_layer(self):
        reg = FormulaRegistry()
        cube_2023 = reg.list_for_release(release="2023", layer="CUBE")
        cons_2025 = reg.list_for_release(release="2025", layer="CONSUMPTION")
        assert len(cube_2023) > 0
        assert len(cons_2025) > 0
        assert all(f.applicable_layer == CDSLayer.CUBE for f in cube_2023)
        assert all(f.applicable_layer == CDSLayer.CONSUMPTION for f in cons_2025)
        assert reg.list_for_release(release="2021") == []

    def test_recommend_for_kpi_matches_common_kpis(self):
        reg = FormulaRegistry()
        assert reg.recommend_for_kpi("Gross Margin %", release="2023").formula_id == "FORMULA_GROSS_MARGIN_PCT"
        assert reg.recommend_for_kpi("Revenue to Cost Ratio", release="2023").formula_id == "FORMULA_REVENUE_TO_COST_RATIO"
        assert reg.recommend_for_kpi("Average Selling Price", release="2025").formula_id == "FORMULA_AVG_SELLING_PRICE"
        assert reg.recommend_for_kpi("YoY Growth", release="2025").formula_id == "FORMULA_YOY_GROWTH_PCT"
        assert reg.recommend_for_kpi("Distinct Customer Count", release="2023").formula_id == "FORMULA_DISTINCT_COUNT"
        assert reg.recommend_for_kpi("Gross Margin %", release="2027") is None

    def test_validate_ir_catches_invalid_operands_and_semantics(self):
        ok, errs = FormulaCompiler.validate_ir({
            "formula_id": "F1",
            "alias": "BadRatio",
            "operation": "SAFE_DIVIDE",
            "numerator": "NetAmount",
            "denominator": "",
        })
        assert not ok
        assert any("denominator" in e.lower() for e in errs)

        ok, errs = FormulaCompiler.validate_ir({
            "formula_id": "F2",
            "alias": "BadAmt",
            "operation": "SUBTRACT",
            "numerator": "A",
            "denominator": "B",
            "result_semantics": "AMOUNT",
        })
        assert not ok
        assert any("currency_reference" in e for e in errs)

        ok, errs = FormulaCompiler.validate_ir({
            "formula_id": "F3",
            "alias": "BadPct",
            "operation": "PERCENTAGE",
            "numerator": "A",
            "denominator": "B",
            "result_semantics": "AMOUNT",
            "currency_reference": "Currency",
        })
        assert not ok
        assert any("DIMENSIONLESS/PERCENTAGE" in e for e in errs)

        ok, errs = FormulaCompiler.validate_ir({
            "formula_id": "F4",
            "alias": "BadDistinct",
            "operation": "DISTINCT_COUNT",
            "numerator": "",
        })
        assert not ok
        assert any("DISTINCT_COUNT" in e for e in errs)


# ==============================================================================
# FormulaCompiler Strategies (2023 & 2025)
# ==============================================================================


class TestFormulaCompiler:
    @pytest.mark.parametrize("release", ["2023", "2025"])
    def test_modern_transient_percentage_uses_ratio_of_and_decfloat_wrap(self, release: str):
        ir = FormulaIR(
            formula_id="FORMULA_GROSS_MARGIN_PCT",
            alias="GrossMarginPct",
            operation="PERCENTAGE",
            numerator="GrossProfitAmount",
            denominator="NetAmount",
            calculation_phase="POST_AGGREGATION",
            result_semantics="DIMENSIONLESS",
            numerator_is_currency=True,
            denominator_is_currency=True,
        )
        res = FormulaCompiler.compile(
            ir,
            release=release,
            target_layer="CONSUMPTION",
            entity_type="TRANSIENT_ANALYTICAL_QUERY",
        )
        assert res["compiled"] is True
        assert res["strategy"] == "MODERN_ANALYTICAL_PROJECTION"
        assert "ratio_of(" in res["expression"]
        assert "curr_to_decfloat_amount( GrossProfitAmount )" in res["expression"]
        assert "* 100" in res["expression"]
        assert any("cast( '%' as abap.unit( 3 ) )" in h for h in res["helper_elements"])
        assert "@Aggregation.default: #FORMULA" in res["annotations"]
        assert not any("NDIV0" in a for a in res["annotations"])

    def test_classic_query_uses_ndiv0_and_warns_in_2025(self):
        ir = {
            "formula_id": "FORMULA_RATIO",
            "alias": "SafeRatio",
            "operation": "SAFE_DIVIDE",
            "numerator": "NetAmount",
            "denominator": "BillingQty",
            "calculation_phase": "POST_AGGREGATION",
            "result_semantics": "DIMENSIONLESS",
        }
        res_2023 = FormulaCompiler.compile(
            ir,
            release="2023",
            target_layer="CONSUMPTION",
            entity_type="CLASSIC_ANALYTICAL_QUERY",
        )
        assert res_2023["compiled"] is True
        assert res_2023["strategy"] == "CLASSIC_ANALYTICAL_QUERY"
        assert any("NDIV0(" in a for a in res_2023["annotations"])
        assert res_2023["expression"] == "cast( 0 as abap.decfloat34 ) as SafeRatio"
        assert res_2023["warnings"] == []

        res_2025 = FormulaCompiler.compile(
            ir,
            release="2025",
            target_layer="CONSUMPTION",
            entity_type="CLASSIC_ANALYTICAL_QUERY",
        )
        assert res_2025["compiled"] is True
        assert any("deprecated" in w.lower() for w in res_2025["warnings"])

    def test_cube_and_basic_sql_guard_division_by_zero_without_ndiv0_or_ratio_of(self):
        ir = {
            "formula_id": "FORMULA_SAFE_DIVISION",
            "alias": "UnitValue",
            "operation": "SAFE_DIVIDE",
            "numerator": "NetAmount",
            "denominator": "OrderQty",
            "calculation_phase": "ROW_LEVEL",
            "result_semantics": "DIMENSIONLESS",
        }
        cube_res = FormulaCompiler.compile(
            ir, release="2023", target_layer="CUBE", entity_type="VIEW_ENTITY"
        )
        basic_res = FormulaCompiler.compile(
            ir, release="2025", target_layer="BASIC", entity_type="VIEW_ENTITY"
        )
        assert cube_res["compiled"] is True
        assert cube_res["strategy"] == "CUBE_EXPRESSION"
        assert basic_res["strategy"] == "BASIC_COMPOSITE_SQL"
        for res in (cube_res, basic_res):
            assert "case when OrderQty <> 0 then division(" in res["expression"]
            assert "ndiv0" not in res["expression"].lower()
            assert "ratio_of" not in res["expression"].lower()

    def test_quantity_ratio_emits_calculated_unit_and_blocks_missing_unit_in_classic(self):
        ir = {
            "formula_id": "FORMULA_AVG_SELLING_PRICE",
            "alias": "AvgSellingPrice",
            "operation": "RATIO",
            "numerator": "NetAmount",
            "denominator": "BilledQty",
            "calculation_phase": "POST_AGGREGATION",
            "result_semantics": "QUANTITY",
            "numerator_is_currency": True,
        }
        modern = FormulaCompiler.compile(
            ir, release="2025", target_layer="CONSUMPTION", entity_type="TRANSIENT_ANALYTICAL_QUERY"
        )
        assert modern["compiled"] is True
        assert any("dd_cds_calculated_unit" in h for h in modern["helper_elements"])

        classic = FormulaCompiler.compile(
            ir, release="2023", target_layer="CONSUMPTION", entity_type="CLASSIC_ANALYTICAL_QUERY"
        )
        assert classic["compiled"] is False
        assert any("unit_reference" in e for e in classic["errors"])

    def test_blocks_post_aggregation_formula_in_cube_and_unsupported_release(self):
        ir = {
            "formula_id": "FORMULA_PERCENTAGE",
            "alias": "SharePct",
            "operation": "PERCENTAGE",
            "numerator": "A",
            "denominator": "B",
            "calculation_phase": "POST_AGGREGATION",
        }
        in_cube = FormulaCompiler.compile(ir, release="2023", target_layer="CUBE", entity_type="VIEW_ENTITY")
        assert in_cube["compiled"] is False
        assert any("CONSUMPTION" in e for e in in_cube["errors"])

        bad_rel = FormulaCompiler.compile(
            ir, release="2019", target_layer="CONSUMPTION", entity_type="TRANSIENT_ANALYTICAL_QUERY"
        )
        assert bad_rel["compiled"] is False
        assert any("Unsupported SAP S/4HANA release" in e for e in bad_rel["errors"])

    def test_distinct_count_and_documentation_audit(self):
        res = FormulaCompiler.compile(
            {
                "formula_id": "FORMULA_DISTINCT_COUNT",
                "alias": "DistinctCustomers",
                "operation": "DISTINCT_COUNT",
                "numerator": "Customer",
                "calculation_phase": "POST_AGGREGATION",
                "result_semantics": "COUNT",
            },
            release="2025",
            target_layer="CONSUMPTION",
            entity_type="TRANSIENT_ANALYTICAL_QUERY",
        )
        assert res["compiled"] is True
        assert any("#COUNT_DISTINCT" in a for a in res["annotations"])
        assert res["expression"] == "cast( 1 as abap.int4 ) as DistinctCustomers"
        audit = get_formula_documentation_audit()
        assert len(audit) >= 5
        assert all(item["requires_sap_syntax_verification"] is True for item in audit)

    def test_revenue_to_cost_ratio_distinct_from_gross_margin_pct(self):
        gm_bad = FormulaCompiler.compile(
            FormulaIR(
                formula_id="FORMULA_GROSS_MARGIN_PCT",
                alias="GrossMarginPct",
                operation="PERCENTAGE",
                numerator="NetAmount",
                denominator="CostAmount",
                calculation_phase="POST_AGGREGATION",
                result_semantics="DIMENSIONLESS",
            ),
            release="2025",
            target_layer="CONSUMPTION",
            entity_type="TRANSIENT_ANALYTICAL_QUERY",
        )
        assert gm_bad["compiled"] is False
        assert any("FORMULA_REVENUE_TO_COST_RATIO" in e for e in gm_bad["errors"])

        gm_sub = FormulaCompiler.compile(
            FormulaIR(
                formula_id="FORMULA_GROSS_MARGIN_PCT",
                alias="GrossMarginPct",
                operation="PERCENTAGE",
                numerator="( NetAmount - CostAmount )",
                denominator="NetAmount",
                calculation_phase="POST_AGGREGATION",
                result_semantics="DIMENSIONLESS",
            ),
            release="2025",
            target_layer="CONSUMPTION",
            entity_type="TRANSIENT_ANALYTICAL_QUERY",
        )
        assert gm_sub["compiled"] is True
        assert "( NetAmount - CostAmount )" in gm_sub["expression"]

        r2c_ok = FormulaCompiler.compile(
            FormulaIR(
                formula_id="FORMULA_REVENUE_TO_COST_RATIO",
                alias="RevenueToCostPct",
                operation="PERCENTAGE",
                numerator="NetAmount",
                denominator="CostAmount",
                calculation_phase="POST_AGGREGATION",
                result_semantics="DIMENSIONLESS",
                numerator_is_currency=True,
                denominator_is_currency=True,
            ),
            release="2025",
            target_layer="CONSUMPTION",
            entity_type="TRANSIENT_ANALYTICAL_QUERY",
        )
        assert r2c_ok["compiled"] is True
        assert "ratio_of(" in r2c_ok["expression"]

        r2c_bad = FormulaCompiler.compile(
            FormulaIR(
                formula_id="FORMULA_REVENUE_TO_COST_RATIO",
                alias="RevenueToCostPct",
                operation="PERCENTAGE",
                numerator="GrossProfitAmount",
                denominator="NetAmount",
                calculation_phase="POST_AGGREGATION",
                result_semantics="DIMENSIONLESS",
            ),
            release="2025",
            target_layer="CONSUMPTION",
            entity_type="TRANSIENT_ANALYTICAL_QUERY",
        )
        assert r2c_bad["compiled"] is False
        assert any("FORMULA_REVENUE_TO_COST_RATIO" in e for e in r2c_bad["errors"])


# ==============================================================================
# Annotations, Compatibility & ReleaseContext
# ==============================================================================


class TestAnnotationsAndCompatibility:
    def test_release_specific_aggregation_annotation(self):
        assert resolve_aggregation_annotation_name(CDSEntityType.VIEW_ENTITY, "2023") == "Aggregation.default"
        assert resolve_aggregation_annotation_name(CDSEntityType.PROJECTION_VIEW, "2025") == "Aggregation.default"
        assert resolve_aggregation_annotation_name(CDSEntityType.DDIC_BASED_VIEW, "2023") == "Aggregation.default"
        assert resolve_aggregation_annotation_name(CDSEntityType.DDIC_BASED_VIEW, "750") == "DefaultAggregation"
        assert resolve_semantics_currency_required(CDSEntityType.DDIC_BASED_VIEW) is True
        assert resolve_semantics_currency_required(CDSEntityType.VIEW_ENTITY) is False

    def test_annotations_registry_filters_deprecated_classic_rule_in_2025(self):
        reg = AnnotationsRegistry()
        r2023 = {r.rule_id for r in reg.list_for(layer=CDSLayer.CONSUMPTION, release="2023")}
        r2025 = {r.rule_id for r in reg.list_for(layer=CDSLayer.CONSUMPTION, release="2025")}
        assert "ANN_CLASSIC_QUERY_DEPRECATED_2025" in r2023
        assert "ANN_CLASSIC_QUERY_DEPRECATED_2025" not in r2025
        assert "ANN_TRANSIENT_QUERY_AUTH_NOT_ALLOWED" in r2025

    def test_compatibility_engine_2023_2025_and_unsupported(self):
        q_2023 = CompatibilityEngine.check_query_type_compatibility("CLASSIC_ANALYTICAL_QUERY", "2023")
        q_2025 = CompatibilityEngine.check_query_type_compatibility("CLASSIC_ANALYTICAL_QUERY", "2025")
        q_bad = CompatibilityEngine.check_query_type_compatibility("TRANSIENT_ANALYTICAL_QUERY", "2028")
        assert q_2023["status"] == CompatibilityStatus.CONDITIONAL.value
        assert q_2025["status"] == CompatibilityStatus.DEPRECATED.value
        assert q_bad["status"] == CompatibilityStatus.UNSUPPORTED.value

        obj_bad = CompatibilityEngine.check_object_type_compatibility("CUBE_VIEW", "1909")
        assert obj_bad["compatible"] is False
        ndiv_sql = CompatibilityEngine.check_expression_context("NDIV0", "ABAP_CDS_SELECT_LIST", "2023")
        assert ndiv_sql["status"] == CompatibilityStatus.UNSUPPORTED.value

    def test_release_context_uses_standalone_settings_without_s3d_hardcoding(self):
        cfg = Settings(_env_file=None, SAP_SYSTEM_ID="S3X", SAP_S4HANA_RELEASE="2025", SAP_CLIENT="200")
        ctx = ReleaseContextService.build_context(settings=cfg)
        assert ctx.selected_release == "2025"
        assert ctx.sap_system_id == "S3X"
        assert ctx.compatibility_status == "OFFLINE_TARGET_ONLY"
        assert ctx.supported_analytical_query_types == ["TRANSIENT_ANALYTICAL_QUERY_PROJECTION"]

        bad_ctx = ReleaseContextService.build_context(selected_release="2020", settings=cfg)
        assert bad_ctx.compatibility_status == "UNSUPPORTED_RELEASE"
        assert bad_ctx.live_deployment_allowed is False


# ==============================================================================
# Parameters & Template Metadata Contracts
# ==============================================================================


class TestParametersAndTemplates:
    def test_parameter_selection_and_propagation_validation(self):
        selected = ParameterDependencyPlanner.select_required_parameters(
            currency_conversion_required=True,
            requires_yoy=True,
        )
        names = [p.parameter_name for p in selected]
        assert "P_DisplayCurrency" in names
        assert "P_ExchangeRateType" in names
        assert "P_CurrentYear" in names
        assert "P_PreviousYear" in names

        graph = ParameterDependencyPlanner.build_dependency_graph([
            {
                "object_name": "ZI_SRC_B",
                "cds_layer": "BASIC",
                "parameters": [{"name": "P_KeyDate", "data_type": "abap.dats"}],
                "source_objects": [],
            },
            {
                "object_name": "ZI_BAD_CUBE",
                "cds_layer": "CUBE",
                "parameters": [
                    {"name": "P_DisplayCurrency", "data_type": "displaycurrency"},
                    {"name": "P_DisplayCurrency", "data_type": "displaycurrency"},
                ],
                "source_objects": ["ZI_SRC_B"],
            },
            {
                "object_name": "ZDCL_CUBE",
                "cds_layer": "DCL",
                "source_objects": ["ZI_BAD_CUBE"],
            },
        ])
        errs = graph["errors"]
        assert any("duplicate parameter" in e.lower() for e in errs)
        assert any("vdm_v_display_currency" in e for e in errs)
        assert any("P_KeyDate" in e for e in errs)
        assert not any("ZDCL_CUBE" in e for e in errs)
        assert "P_KeyDate" not in graph["nodes"]["ZI_BAD_CUBE"]["parameters"]
        assert "P_KeyDate" in graph["nodes"]["ZI_SRC_B"]["parameters"]

    def test_parameter_propagation_valid_multi_layer_and_local_binding(self):
        # Valid 3-layer chain: BASIC -> COMPOSITE -> CUBE propagating P_KeyDate cleanly
        valid_graph = ParameterDependencyPlanner.build_dependency_graph([
            {
                "object_name": "ZI_BASE_B",
                "cds_layer": "BASIC",
                "parameters": [{"name": "P_KeyDate", "data_type": "abap.dats"}],
                "source_objects": [],
            },
            {
                "object_name": "ZI_COMP_C",
                "cds_layer": "COMPOSITE",
                "parameters": [{"name": "P_KeyDate", "data_type": "abap.dats"}],
                "parameter_forwarding": {"P_KeyDate": "$parameters.P_KeyDate"},
                "source_objects": ["ZI_BASE_B"],
            },
            {
                "object_name": "ZI_CUBE_C",
                "cds_layer": "CUBE",
                "parameters": [{"name": "P_KeyDate", "data_type": "abap.dats"}],
                "parameter_forwarding": {"P_KeyDate": "$parameters.P_KeyDate"},
                "source_objects": ["ZI_COMP_C"],
            },
        ])
        assert valid_graph["errors"] == []
        assert any(e["from"] == "ZI_COMP_C" and e["parameter"] == "P_KeyDate" for e in valid_graph["edges"])
        assert any(e["from"] == "ZI_CUBE_C" and e["parameter"] == "P_KeyDate" for e in valid_graph["edges"])

        # Local system-field binding stops upward propagation (zero false positives)
        bound_graph = ParameterDependencyPlanner.build_dependency_graph([
            {
                "object_name": "ZI_BASE_B",
                "cds_layer": "BASIC",
                "parameters": [{"name": "P_KeyDate", "data_type": "abap.dats"}],
                "source_objects": [],
            },
            {
                "object_name": "ZI_COMP_C",
                "cds_layer": "COMPOSITE",
                "parameters": [],
                "parameter_forwarding": {"P_KeyDate": "$session.system_date"},
                "source_objects": ["ZI_BASE_B"],
            },
            {
                "object_name": "ZI_CUBE_C",
                "cds_layer": "CUBE",
                "parameters": [],
                "source_objects": ["ZI_COMP_C"],
            },
        ])
        assert bound_graph["errors"] == []

    def test_parameter_propagation_transitive_missing_and_type_mismatch(self):
        graph = ParameterDependencyPlanner.build_dependency_graph([
            {
                "object_name": "ZI_BASE_B",
                "cds_layer": "BASIC",
                "parameters": [{"name": "P_AsOfDate", "data_type": "abap.dats"}],
                "source_objects": [],
            },
            {
                "object_name": "ZI_MID_COMP",
                "cds_layer": "COMPOSITE",
                "parameters": [],
                "source_objects": ["ZI_BASE_B"],
            },
            {
                "object_name": "ZI_TOP_CUBE",
                "cds_layer": "CUBE",
                "parameters": [],
                "source_objects": ["ZI_MID_COMP"],
            },
            {
                "object_name": "ZI_MISMATCH_CUBE",
                "cds_layer": "CUBE",
                "parameters": [{"name": "P_AsOfDate", "data_type": "abap.char(8)"}],
                "source_objects": ["ZI_BASE_B"],
            },
        ])
        errs = graph["errors"]
        assert any("ZI_MID_COMP" in e and "P_AsOfDate" in e for e in errs)
        assert any("ZI_TOP_CUBE" in e and "P_AsOfDate" in e and "ZI_BASE_B" in e for e in errs)
        assert any("Parameter type mismatch for 'P_AsOfDate'" in e and "ZI_MISMATCH_CUBE" in e for e in errs)

    def test_parameter_propagation_handles_circular_dependency_safely(self):
        graph = ParameterDependencyPlanner.build_dependency_graph([
            {
                "object_name": "ZI_CYCLE_A",
                "cds_layer": "COMPOSITE",
                "parameters": [{"name": "P_FiscalYear", "data_type": "gjahr"}],
                "source_objects": ["ZI_CYCLE_B"],
            },
            {
                "object_name": "ZI_CYCLE_B",
                "cds_layer": "COMPOSITE",
                "parameters": [{"name": "P_FiscalYear", "data_type": "gjahr"}],
                "source_objects": ["ZI_CYCLE_A"],
            },
        ])
        assert any("Circular dependency detected" in e for e in graph["errors"])

    def test_template_registry_and_selector_release_filtering(self):
        reg = TemplateRegistry()
        sel = TemplateSelector(reg)
        t_2023 = sel.select_for_object(
            cds_layer="CONSUMPTION",
            object_type="CLASSIC_ANALYTICAL_QUERY",
            release="2023",
        )
        assert any(t.template_id == "CONSUMPTION_CLASSIC_ANALYTICAL_QUERY" for t in t_2023)

        t_2025 = sel.select_for_object(
            cds_layer="CONSUMPTION",
            object_type="CLASSIC_ANALYTICAL_QUERY",
            release="2025",
            has_formulas=True,
        )
        assert all(t.template_id != "CONSUMPTION_CLASSIC_ANALYTICAL_QUERY" for t in t_2025)
        assert any(t.template_id == "CONSUMPTION_TRANSIENT_ANALYTICAL_QUERY" for t in t_2025)
        assert any(t.template_id == "CONSUMPTION_FORMULA_MEASURES" for t in t_2025)
        assert sel.select_for_object(cds_layer="CUBE", release="2099") == []


# ==============================================================================
# AnalyticalModel Representation & Validation
# ==============================================================================


class TestAnalyticalModelValidation:
    @staticmethod
    def _valid_multi_cds_model(release: str = "2023") -> AnalyticalModel:
        return AnalyticalModel(
            model_id="mdl-001",
            cube_name="ZI_SALES_PERF_CUBE",
            business_domain="Sales",
            business_objective="Analyze billing revenue and billed quantity by customer.",
            sap_release=release,
            cube_grain="BillingDocument + BillingDocumentItem",
            source_views=[
                AnalyticalSourceView(cds_view_name="I_BILLINGDOCUMENTITEM", role="PRIMARY"),
                AnalyticalSourceView(cds_view_name="I_CUSTOMER", role="MASTER_DATA"),
            ],
            keys=[
                AnalyticalFieldRef(
                    field_name="BillingDocument",
                    source_cds_view="I_BILLINGDOCUMENTITEM",
                    source_field="BillingDocument",
                    data_type="CHAR",
                    is_key=True,
                    semantic_role=AnalyticalRole.KEY,
                ),
            ],
            dimensions=[
                AnalyticalFieldRef(
                    field_name="Customer",
                    source_cds_view="I_BILLINGDOCUMENTITEM",
                    source_field="SoldToParty",
                    data_type="CHAR",
                    foreign_key_association="_Customer",
                ),
            ],
            currency_references=[
                AnalyticalFieldRef(
                    field_name="TransactionCurrency",
                    source_cds_view="I_BILLINGDOCUMENTITEM",
                    source_field="TransactionCurrency",
                    data_type="CUKY",
                    semantic_role=AnalyticalRole.CURRENCY_CODE,
                ),
            ],
            quantity_references=[
                AnalyticalFieldRef(
                    field_name="BillingQuantityUnit",
                    source_cds_view="I_BILLINGDOCUMENTITEM",
                    source_field="BillingQuantityUnit",
                    data_type="UNIT",
                    semantic_role=AnalyticalRole.UNIT_OF_MEASURE,
                ),
            ],
            measures=[
                AnalyticalMeasureSpec(
                    field_name="NetAmount",
                    source_cds_view="I_BILLINGDOCUMENTITEM",
                    source_field="NetAmount",
                    data_type="CURR",
                    currency_reference="TransactionCurrency",
                    aggregation_default="#SUM",
                ),
                AnalyticalMeasureSpec(
                    field_name="BillingQuantity",
                    source_cds_view="I_BILLINGDOCUMENTITEM",
                    source_field="BillingQuantity",
                    data_type="QUAN",
                    quantity_reference="BillingQuantityUnit",
                    aggregation_default="#SUM",
                ),
            ],
            joins=[
                AnalyticalJoinSpec(
                    source_cds_view="I_BILLINGDOCUMENTITEM",
                    target_cds_view="I_CUSTOMER",
                    alias="_CustJoin",
                    join_type="LEFT OUTER TO ONE",
                    on_condition="Source.SoldToParty = _CustJoin.Customer",
                    cardinality="0..1",
                    verified=True,
                ),
            ],
            associations=[
                AnalyticalAssociationSpec(
                    name="_Customer",
                    source_cds_view="I_BILLINGDOCUMENTITEM",
                    target_cds_view="I_CUSTOMER",
                    cardinality="0..1",
                    on_condition="$projection.Customer = _Customer.Customer",
                ),
            ],
            consumption_query=ConsumptionQuerySpec(
                query_name="ZC_SALES_PERF_Q",
                query_type="TRANSIENT_ANALYTICAL_QUERY",
                expose_dimensions=["Customer"],
                expose_measures=["NetAmount", "BillingQuantity"],
                kpi_formulas=[
                    FormulaIR(
                        formula_id="FORMULA_AVG_SELLING_PRICE",
                        alias="AvgSellingPrice",
                        operation="RATIO",
                        numerator="NetAmount",
                        denominator="BillingQuantity",
                        calculation_phase="POST_AGGREGATION",
                        result_semantics="QUANTITY",
                        numerator_is_currency=True,
                    )
                ],
            ),
        )

    @pytest.mark.parametrize("release", ["2023", "2025"])
    def test_valid_multi_cds_model_passes(self, release: str):
        model = self._valid_multi_cds_model(release=release)
        res = model.validate_model()
        assert res.valid is True
        assert res.errors == []

    def test_rejects_unsupported_release_and_invalid_cube_name(self):
        with pytest.raises(ValidationError):
            self._valid_multi_cds_model(release="2018")
        with pytest.raises(ValidationError):
            AnalyticalModel(cube_name="I_STANDARD_NAME", sap_release="2023")

    def test_catches_semantic_and_structural_errors(self):
        model = self._valid_multi_cds_model(release="2025")
        model.cube_grain = ""
        model.measures.append(
            AnalyticalMeasureSpec(
                field_name="BadMarginRatio",
                source_cds_view="I_UNKNOWN_VIEW",
                source_field="Margin",
                data_type="CURR",
                measure_category=MeasureCategory.RATIO,
                aggregation_behavior=AggregationBehavior.NON_ADDITIVE,
                aggregation_default="#SUM",
            )
        )
        model.formulas.append(
            FormulaIR(
                formula_id="FORMULA_PERCENTAGE",
                alias="WrongLayerPct",
                operation="PERCENTAGE",
                numerator="A",
                denominator="B",
                calculation_phase="POST_AGGREGATION",
            )
        )
        model.associations[0].cardinality = "0..*"
        model.consumption_query.query_type = "CLASSIC_ANALYTICAL_QUERY"

        res = model.validate_model()
        assert res.valid is False
        assert any("cube_grain" in e for e in res.errors)
        assert any("I_UNKNOWN_VIEW" in e for e in res.errors)
        assert any("missing currency_reference" in e for e in res.errors)
        assert any("RATIO" in e for e in res.errors)
        assert any("POST_AGGREGATION" in e for e in res.errors)
        assert any("to-many" in e for e in res.errors)
        assert any("deprecated" in w.lower() for w in res.warnings)


# ==============================================================================
# Regressions for Slice 3A Bug Fixes
# ==============================================================================


class TestSlice3ABugFixRegressions:
    @pytest.mark.asyncio
    async def test_validate_memory_endpoint_uses_ddl_source_and_configured_release(
        self, async_client: AsyncClient
    ):
        ddl = (
            "@AccessControl.authorizationCheck: #NOT_REQUIRED\n"
            "@Analytics.dataExtraction.enabled: true\n"
            "@EndUserText.label: 'Test'\n"
            "define view entity ZI_TEST_WRAP as select from I_CUSTOMER {\n"
            "  key Customer\n"
            "}\n"
        )
        mock_cfg = Settings(_env_file=None, SAP_S4HANA_RELEASE="2025")
        with patch("src.api.routes.requirements.get_settings", return_value=mock_cfg):
            resp = await async_client.post(
                "/api/v1/requirements/validate-memory",
                json={"code": ddl, "verified_context": {"selected_views": ["I_CUSTOMER"], "mappings": []}},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["sap_investigation"]["target_sap_release"] == "2025"
        assert body["sap_writes_performed"] is False

    @pytest.mark.asyncio
    async def test_generate_cds_code_uses_configured_s4hana_release(self):
        from src.services.gemini_service import GeminiService

        svc = GeminiService()
        svc.api_key = "test-key"
        captured_prompts = []

        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {
            "candidates": [{
                "content": {
                    "parts": [{
                        "text": json.dumps({
                            "artifact_name": "ZI_REL_TEST",
                            "code": (
                                "@AccessControl.authorizationCheck: #NOT_REQUIRED\n"
                                "@Analytics.dataExtraction.enabled: true\n"
                                "@EndUserText.label: 'Rel Test'\n"
                                "define view entity ZI_REL_TEST as select from I_CUSTOMER { key Customer }\n"
                            ),
                            "explanation": "ok",
                            "fields_included": ["Customer"],
                        })
                    }]
                }
            }]
        }

        async def fake_post(url, params=None, json=None):
            captured_prompts.append(json["contents"][0]["parts"][0]["text"])
            return mock_resp

        mock_client = AsyncMock()
        mock_client.post = AsyncMock(side_effect=fake_post)
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=None)

        mock_cfg = Settings(_env_file=None, SAP_S4HANA_RELEASE="2025")
        with (
            patch("src.services.gemini_service.get_settings", return_value=mock_cfg),
            patch("src.services.gemini_service.CDSDiscoveryService") as mock_disc_cls,
            patch("src.services.gemini_service.httpx.AsyncClient", return_value=mock_client),
        ):
            disc = mock_disc_cls.return_value
            disc.get_view_details = AsyncMock(return_value={"cds_name": "I_CUSTOMER", "fields": [], "keys": [], "associations": [], "joins": []})
            disc.get_live_source = AsyncMock(return_value="define view entity I_CUSTOMER as select from KNA1 { key kunnr as Customer }")
            await svc.generate_cds_code(
                requirement="Track customer",
                selected_views=["I_CUSTOMER"],
                mappings=[{"business_field": "Customer", "cds_view": "I_CUSTOMER", "actual_field": "Customer"}],
                join_paths=[],
                artifact_name="ZI_REL_TEST",
            )

        assert captured_prompts
        assert '"target_sap_release": "2025"' in captured_prompts[0]
