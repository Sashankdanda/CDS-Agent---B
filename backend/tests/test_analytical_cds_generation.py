"""Comprehensive offline unit tests for Slice 3C: Cube & Consumption CDS Generation.

Covers:
- Cube generation: single source, multiple sources, master-data associations, safe joins,
  composite keys, currency/unit refs, additive/non-additive/calculated measures, parameters,
  language-dependent text associations, unsafe to-many join blocking, text join blocking,
  UNION ALL multi-fact Cube generation, unresolved/invalid source guards.
- Consumption generation: Cube dependency, labels, rows/columns axes, post-aggregation KPI
  formulas (ratio_of, curr_to_decfloat_amount, % unit, dd_cds_calculated_unit, DISTINCT_COUNT),
  filters & parameters, currency/unit semantics, language-dependent text note, 2023 vs 2025.
- Formula placement & compatibility: ROW_LEVEL in Cube, POST_AGGREGATION in Consumption,
  division-by-zero protection, no NDIV0 in Cube/transient query, unsupported formula blocking.
- Approval & static validation: missing/invalid/stale/modified approval blocks generation,
  invalid DDL reported, unsupported release blocked, missing source field blocked.
- SAC readiness honesty flags (activation_status == NOT_PERFORMED, sac_connection_tested == False).
"""

from __future__ import annotations

import pytest

from src.models.domain import CDSLayer as DomainCDSLayer
from src.sap.models import (
    CDSAnnotationMetadata,
    CDSAssociationMetadata,
    CDSFieldMetadata,
    CDSViewMetadata,
)
from src.services.analytical_cds_generation import (
    AggregationBehavior,
    AnalyticalAssociationSpec,
    AnalyticalFieldRef,
    AnalyticalJoinSpec,
    AnalyticalMeasureSpec,
    AnalyticalModel,
    AnalyticalModelPlanner,
    AnalyticalParameterSpec,
    AnalyticalRole,
    AnalyticalSourceView,
    CDSGenerationOrchestrator,
    ConsumptionCDSGenerator,
    ConsumptionQuerySpec,
    CubeCDSGenerator,
    FormulaIR,
    GeneratedCDSValidator,
    MeasureCategory,
    PlanApprovalService,
)
from src.services.requirement_intelligence.models import (
    RequiredFieldPayload,
    RequirementAnalysisResult,
)


def _approved_sales_model(
    *,
    release: str = "2023",
    query_type: str = "TRANSIENT_ANALYTICAL_QUERY",
    with_params: bool = False,
    with_filters: bool = False,
    with_row_formula: bool = False,
    with_kpi_formulas: bool = True,
    with_non_additive: bool = False,
) -> tuple[AnalyticalModel, object]:
    params = (
        [
            AnalyticalParameterSpec(
                name="P_DisplayCurrency",
                data_type="vdm_v_display_currency",
                source_mappings={"I_BILLINGDOCUMENTITEM": "$parameters.P_DisplayCurrency"},
            ),
        ]
        if with_params
        else []
    )
    measures = [
        AnalyticalMeasureSpec(
            field_name="NetAmount",
            source_cds_view="I_BILLINGDOCUMENTITEM",
            source_field="NetAmount",
            data_type="CURR",
            currency_reference="TransactionCurrency",
            aggregation_behavior=AggregationBehavior.ADDITIVE,
            aggregation_default="#SUM",
            label="Net Revenue",
        ),
        AnalyticalMeasureSpec(
            field_name="CostAmount",
            source_cds_view="I_BILLINGDOCUMENTITEM",
            source_field="CostAmount",
            data_type="CURR",
            currency_reference="TransactionCurrency",
            aggregation_behavior=AggregationBehavior.ADDITIVE,
            aggregation_default="#SUM",
            label="Cost Amount",
        ),
        AnalyticalMeasureSpec(
            field_name="BillingQuantity",
            source_cds_view="I_BILLINGDOCUMENTITEM",
            source_field="BillingQuantity",
            data_type="QUAN",
            quantity_reference="BillingQuantityUnit",
            aggregation_behavior=AggregationBehavior.ADDITIVE,
            aggregation_default="#SUM",
            label="Billed Quantity",
        ),
    ]
    if with_non_additive:
        measures.append(
            AnalyticalMeasureSpec(
                field_name="UnitPrice",
                source_cds_view="I_BILLINGDOCUMENTITEM",
                source_field="UnitPrice",
                data_type="CURR",
                currency_reference="TransactionCurrency",
                measure_category=MeasureCategory.NON_ADDITIVE,
                aggregation_behavior=AggregationBehavior.NON_ADDITIVE,
                aggregation_default="#NONE",
                label="Unit Price",
            )
        )

    cube_formulas = (
        [
            FormulaIR(
                formula_id="FORMULA_GROSS_PROFIT",
                alias="GrossProfitAmount",
                operation="SUBTRACT",
                numerator="NetAmount",
                denominator="CostAmount",
                calculation_phase="ROW_LEVEL",
                result_semantics="AMOUNT",
                currency_reference="TransactionCurrency",
            )
        ]
        if with_row_formula
        else []
    )
    kpi_formulas = (
        [
            FormulaIR(
                formula_id="FORMULA_GROSS_MARGIN_PCT",
                alias="GrossMarginPct",
                operation="PERCENTAGE",
                numerator="GrossProfitAmount" if with_row_formula else "( NetAmount - CostAmount )",
                denominator="NetAmount",
                calculation_phase="POST_AGGREGATION",
                result_semantics="DIMENSIONLESS",
                numerator_is_currency=True,
                denominator_is_currency=True,
            ),
            FormulaIR(
                formula_id="FORMULA_AVG_SELLING_PRICE",
                alias="AvgSellingPrice",
                operation="RATIO",
                numerator="NetAmount",
                denominator="BillingQuantity",
                calculation_phase="POST_AGGREGATION",
                result_semantics="QUANTITY",
                numerator_is_currency=True,
            ),
            FormulaIR(
                formula_id="FORMULA_DISTINCT_COUNT",
                alias="DistinctCustomers",
                operation="DISTINCT_COUNT",
                numerator="Customer",
                calculation_phase="POST_AGGREGATION",
                result_semantics="COUNT",
            ),
        ]
        if with_kpi_formulas
        else []
    )

    model = AnalyticalModel(
        model_id="mdl-sales-01",
        cube_name="ZI_SALES_PERF_CUBE",
        business_domain="Sales",
        business_objective="Sales Billing Performance Cube",
        sap_release=release,
        cube_grain="BillingDocument + BillingDocumentItem",
        source_views=[
            AnalyticalSourceView(
                cds_view_name="I_BILLINGDOCUMENTITEM",
                alias="Source",
                role="PRIMARY",
                is_parameterized=with_params,
                parameters=["P_DisplayCurrency"] if with_params else [],
            ),
            AnalyticalSourceView(cds_view_name="I_CUSTOMER", role="MASTER_DATA"),
            AnalyticalSourceView(cds_view_name="I_PRODUCT", role="MASTER_DATA"),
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
            AnalyticalFieldRef(
                field_name="BillingDocumentItem",
                source_cds_view="I_BILLINGDOCUMENTITEM",
                source_field="BillingDocumentItem",
                data_type="NUMC",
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
                label="Sold-To Customer",
            ),
            AnalyticalFieldRef(
                field_name="CustomerName",
                source_cds_view="I_CUSTOMER",
                source_field="CustomerName",
                data_type="CHAR",
                label="Customer Name",
            ),
            AnalyticalFieldRef(
                field_name="Material",
                source_cds_view="I_BILLINGDOCUMENTITEM",
                source_field="Material",
                data_type="CHAR",
                foreign_key_association="_Product",
                label="Product",
            ),
        ],
        currency_references=[
            AnalyticalFieldRef(
                field_name="TransactionCurrency",
                source_cds_view="I_BILLINGDOCUMENTITEM",
                source_field="TransactionCurrency",
                data_type="CUKY",
                semantic_role=AnalyticalRole.CURRENCY_CODE,
            )
        ],
        quantity_references=[
            AnalyticalFieldRef(
                field_name="BillingQuantityUnit",
                source_cds_view="I_BILLINGDOCUMENTITEM",
                source_field="BillingQuantityUnit",
                data_type="UNIT",
                semantic_role=AnalyticalRole.UNIT_OF_MEASURE,
            )
        ],
        measures=measures,
        formulas=cube_formulas,
        joins=[
            AnalyticalJoinSpec(
                source_cds_view="I_BILLINGDOCUMENTITEM",
                target_cds_view="I_CUSTOMER",
                alias="_Cust",
                join_type="LEFT OUTER TO ONE",
                on_condition="I_BILLINGDOCUMENTITEM.SoldToParty = _Cust.Customer",
                source_fields=["SoldToParty"],
                target_fields=["Customer"],
                cardinality="0..1",
                verified=True,
                fanout_risk="NONE",
            )
        ],
        associations=[
            AnalyticalAssociationSpec(
                name="_Customer",
                source_cds_view="I_BILLINGDOCUMENTITEM",
                target_cds_view="I_CUSTOMER",
                cardinality="0..1",
                on_condition="$projection.Customer = _Customer.Customer",
                expose=True,
                verified_target=True,
            ),
            AnalyticalAssociationSpec(
                name="_Product",
                source_cds_view="I_BILLINGDOCUMENTITEM",
                target_cds_view="I_PRODUCT",
                cardinality="0..1",
                on_condition="$projection.Material = _Product.Material",
                expose=True,
                verified_target=True,
            ),
        ],
        parameters=params,
        consumption_query=ConsumptionQuerySpec(
            query_name="ZC_SALES_PERF_Q",
            query_type=query_type,  # type: ignore[arg-type]
            expose_dimensions=["Customer", "CustomerName", "Material"],
            expose_measures=["NetAmount", "CostAmount", "BillingQuantity"] + (["UnitPrice"] if with_non_additive else []),
            kpi_formulas=kpi_formulas,
            default_filters=["TransactionCurrency = 'USD'"] if with_filters else [],
            parameters=list(params),
        ),
        authorization_check="#CHECK",
        dcl_required=True,
    )
    plan_hash = PlanApprovalService.compute_model_hash(model, model_version=1)
    approval = PlanApprovalService.approve_plan(
        model,
        approved_by="architect.user",
        expected_hash=plan_hash,
        model_version=1,
    )
    return model, approval


# ==============================================================================
# End-to-End Orchestrator: S/4HANA 2023 & 2025
# ==============================================================================


class TestCubeAndConsumptionGeneration:
    @pytest.mark.parametrize("release", ["2023", "2025"])
    def test_end_to_end_multi_cds_generation_passes_static_validation(self, release: str):
        model, approval = _approved_sales_model(
            release=release,
            with_params=True,
            with_filters=True,
            with_row_formula=True,
            with_kpi_formulas=True,
            with_non_additive=True,
        )
        res = CDSGenerationOrchestrator().generate(model, approval, model_version=1)

        assert res.generation_status in ("GENERATED", "GENERATED_WITH_WARNINGS")
        assert res.validation_status == "STATIC_VALIDATION_PASSED"
        assert res.validation.valid is True
        assert res.validation.replaces_sap_activation is False
        assert res.validation.sap_adt_syntax_check_performed is False
        assert res.activation_status == "NOT_PERFORMED"
        assert res.sac_connection_tested is False
        assert res.sac_readiness.design_ready is True
        assert res.sac_readiness.activation_performed is False
        assert res.sac_readiness.sac_connection_tested is False

        # Cube assertions
        cube = res.cube_ddl_source
        assert "@VDM.viewType: #COMPOSITE" in cube
        assert "@Analytics.dataCategory: #CUBE" in cube
        assert "@AccessControl.authorizationCheck: #CHECK" in cube
        assert "define view entity ZI_SALES_PERF_CUBE" in cube
        assert "P_DisplayCurrency : vdm_v_display_currency" in cube
        assert "I_BILLINGDOCUMENTITEM( P_DisplayCurrency : $parameters.P_DisplayCurrency )" in cube
        assert "left outer to one join I_CUSTOMER as _Cust" in cube
        assert "Source.SoldToParty = _Cust.Customer" in cube
        assert "association [0..1] to I_PRODUCT as _Product" in cube
        assert "@Aggregation.default: #SUM" in cube
        assert "@Aggregation.default: #NONE" in cube  # UnitPrice
        assert "( Source.NetAmount - Source.CostAmount ) as GrossProfitAmount" in cube  # Qualified ROW_LEVEL formula
        assert "@Analytics.query" not in cube
        assert "NDIV0" not in cube
        assert "ratio_of" not in cube
        assert "@Datasphere" not in cube

        # Consumption assertions
        cons = res.consumption_ddl_source
        assert "@AccessControl.authorizationCheck: #NOT_ALLOWED" in cons
        assert "@VDM.viewType: #CONSUMPTION" in cons
        assert "define transient view entity ZC_SALES_PERF_Q" in cons
        assert "provider contract analytical_query" in cons
        assert "as projection on ZI_SALES_PERF_CUBE( P_DisplayCurrency : $parameters.P_DisplayCurrency )" in cons
        assert "@EndUserText.label: 'Sold-To Customer'" in cons
        assert "@AnalyticsDetails.query.axis: #ROWS" in cons
        assert "@AnalyticsDetails.query.axis: #COLUMNS" in cons
        assert "ratio_of(" in cons
        assert "curr_to_decfloat_amount( GrossProfitAmount )" in cons
        assert "cast( '%' as abap.unit( 3 ) ) as PercentUnit" in cons
        assert "virtual CalcPriceUnit : dd_cds_calculated_unit" in cons
        assert "#COUNT_DISTINCT" in cons
        assert "where TransactionCurrency = 'USD'" in cons
        assert "NDIV0" not in cons
        assert "@AbapCatalog.sqlViewName" not in cons

        # Formula placement audit: ROW_LEVEL in CUBE, POST_AGGREGATION in CONSUMPTION
        by_alias = {fp.alias: fp for fp in res.formula_placement_report}
        assert by_alias["GrossProfitAmount"].target_layer == "CUBE"
        assert by_alias["GrossMarginPct"].target_layer == "CONSUMPTION"
        assert by_alias["AvgSellingPrice"].target_layer == "CONSUMPTION"
        assert by_alias["DistinctCustomers"].target_layer == "CONSUMPTION"

        # Parameter propagation report
        assert len(res.parameter_propagation_report) == 1
        assert res.parameter_propagation_report[0].valid is True

    def test_classic_analytical_query_2023_vs_2025_deprecation_warning(self):
        # Classic query without QUANTITY ratio lacking unit_reference
        model_2023, appr_2023 = _approved_sales_model(
            release="2023",
            query_type="CLASSIC_ANALYTICAL_QUERY",
            with_kpi_formulas=False,
        )
        model_2023.consumption_query.kpi_formulas.append(
            FormulaIR(
                formula_id="FORMULA_GROSS_MARGIN_PCT",
                alias="GrossMarginPct",
                operation="PERCENTAGE",
                numerator="( NetAmount - CostAmount )",
                denominator="NetAmount",
                calculation_phase="POST_AGGREGATION",
                result_semantics="DIMENSIONLESS",
            )
        )
        appr_2023 = PlanApprovalService.approve_plan(
            model_2023,
            approved_by="arch",
            expected_hash=PlanApprovalService.compute_model_hash(model_2023, model_version=1),
        )
        res_2023 = CDSGenerationOrchestrator().generate(model_2023, appr_2023)
        assert res_2023.validation.valid is True
        assert "@AbapCatalog.sqlViewName: 'ZC_SALES_PERF_Q'" in res_2023.consumption_ddl_source
        assert "@Analytics.query: true" in res_2023.consumption_ddl_source
        assert "NDIV0( ( ( NetAmount - CostAmount ) ) / ( NetAmount ) ) * 100" in res_2023.consumption_ddl_source

        # Same classic query in 2025 emits deprecation warning
        model_2025 = model_2023.model_copy(deep=True)
        model_2025.sap_release = "2025"
        appr_2025 = PlanApprovalService.approve_plan(
            model_2025,
            approved_by="arch",
            expected_hash=PlanApprovalService.compute_model_hash(model_2025, model_version=1),
        )
        res_2025 = CDSGenerationOrchestrator().generate(model_2025, appr_2025)
        assert res_2025.validation.valid is True
        assert any("deprecated" in w.lower() for w in res_2025.warnings)

    def test_single_source_from_planner_to_generation(self):
        billing = CDSViewMetadata(
            view_name="I_BILLINGDOCUMENTITEM",
            layer=DomainCDSLayer.BASIC,
            fields=[
                CDSFieldMetadata(name="BillingDocument", abap_type="CHAR", is_key=True),
                CDSFieldMetadata(name="BillingDocumentItem", abap_type="NUMC", is_key=True),
                CDSFieldMetadata(name="Customer", abap_type="CHAR"),
                CDSFieldMetadata(name="TransactionCurrency", abap_type="CUKY", annotations={"Semantics.currencyCode": True}),
                CDSFieldMetadata(name="NetAmount", abap_type="CURR", annotations={"Semantics.amount.currencyCode": "TransactionCurrency"}),
            ],
        )
        req = RequirementAnalysisResult(
            status="completed",
            s4hana_release="2025",
            domain="Sales",
            required_fields=[
                RequiredFieldPayload(name="Customer", semantic_type="DIMENSION"),
                RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE"),
            ],
        )
        plan = AnalyticalModelPlanner().plan(req, [billing], sap_release="2025")
        assert plan.analytical_model is not None and plan.plan_hash is not None
        approval = PlanApprovalService.approve_plan(
            plan.analytical_model,
            approved_by="arch",
            expected_hash=plan.plan_hash,
            model_version=1,
        )
        gen = CDSGenerationOrchestrator().generate(plan.analytical_model, approval, model_version=1)
        assert gen.validation.valid is True
        assert "as select from I_BILLINGDOCUMENTITEM as Source" in gen.cube_ddl_source
        assert f"as projection on {gen.cube_cds_name}" in gen.consumption_ddl_source


# ==============================================================================
# Safety Guards: UNION, Text Associations, To-Many Joins, Approval Gate
# ==============================================================================


class TestGenerationGuardsAndApproval:
    def test_union_cube_and_consumption_generation(self):
        model = AnalyticalModel(
            model_id="mdl-union-01",
            cube_name="ZI_STOCK_UNION_CUBE",
            business_domain="Inventory",
            sap_release="2025",
            cube_grain="UNION grain (Material)",
            source_views=[
                AnalyticalSourceView(cds_view_name="I_STOCK_BY_SLOC", role="UNION_BRANCH"),
                AnalyticalSourceView(cds_view_name="I_STOCK_VALUATION", role="UNION_BRANCH"),
            ],
            keys=[
                AnalyticalFieldRef(
                    field_name="Material",
                    source_cds_view="I_STOCK_BY_SLOC",
                    source_field="Material",
                    data_type="CHAR",
                    is_key=True,
                    semantic_role=AnalyticalRole.KEY,
                ),
            ],
            currency_references=[
                AnalyticalFieldRef(
                    field_name="Currency",
                    source_cds_view="I_STOCK_VALUATION",
                    source_field="Currency",
                    data_type="CUKY",
                    semantic_role=AnalyticalRole.CURRENCY_CODE,
                ),
            ],
            quantity_references=[
                AnalyticalFieldRef(
                    field_name="BaseUnit",
                    source_cds_view="I_STOCK_BY_SLOC",
                    source_field="BaseUnit",
                    data_type="UNIT",
                    semantic_role=AnalyticalRole.UNIT_OF_MEASURE,
                ),
            ],
            measures=[
                AnalyticalMeasureSpec(
                    field_name="StockQty",
                    source_cds_view="I_STOCK_BY_SLOC",
                    source_field="StockQty",
                    data_type="QUAN",
                    quantity_reference="BaseUnit",
                    aggregation_behavior=AggregationBehavior.SEMI_ADDITIVE,
                    aggregation_default="#NONE",
                    measure_category=MeasureCategory.SEMI_ADDITIVE,
                ),
                AnalyticalMeasureSpec(
                    field_name="StockValue",
                    source_cds_view="I_STOCK_VALUATION",
                    source_field="StockValue",
                    data_type="CURR",
                    currency_reference="Currency",
                    aggregation_behavior=AggregationBehavior.SEMI_ADDITIVE,
                    aggregation_default="#NONE",
                    measure_category=MeasureCategory.SEMI_ADDITIVE,
                ),
            ],
        )
        appr = PlanApprovalService.approve_plan(
            model,
            approved_by="arch",
            expected_hash=PlanApprovalService.compute_model_hash(model, model_version=1),
        )
        res = CDSGenerationOrchestrator().generate(model, appr)
        assert res.validation.valid is True
        assert "union all" in res.cube_ddl_source
        assert "cast( 0 as abap.quan( 13, 3 ) )" in res.cube_ddl_source
        assert "cast( 0 as abap.curr( 15, 2 ) )" in res.cube_ddl_source
        assert "@Aggregation.default: #NONE" in res.cube_ddl_source

    def test_blocks_missing_invalid_stale_and_modified_approval(self):
        model, approval = _approved_sales_model()
        orch = CDSGenerationOrchestrator()

        # Missing approval
        r_missing = orch.generate(model, None)
        assert r_missing.generation_status == "BLOCKED"

        # Invalidated approval
        inv = approval.model_copy(update={"status": "INVALIDATED"})
        r_inv = orch.generate(model, inv)
        assert r_inv.generation_status == "BLOCKED"

        # Modified model after approval (stale hash)
        modified = model.model_copy(deep=True)
        modified.sap_release = "2025"
        r_stale = orch.generate(modified, approval)
        assert r_stale.generation_status == "BLOCKED"
        assert "hash" in r_stale.errors[0].lower()

        # Version mismatch
        r_ver = orch.generate(model, approval, model_version=2)
        assert r_ver.generation_status == "BLOCKED"

    def test_cube_generator_blocks_to_many_join_and_text_join(self):
        model, _ = _approved_sales_model()
        model.joins.append(
            AnalyticalJoinSpec(
                source_cds_view="I_BILLINGDOCUMENTITEM",
                target_cds_view="I_CUSTOMER",
                alias="_UnsafeMany",
                join_type="LEFT OUTER",
                on_condition="Source.Customer = _UnsafeMany.Customer",
                cardinality="0..*",
            )
        )
        res_many = CubeCDSGenerator().generate(model)
        assert res_many.success is False
        assert any("to-many" in e.lower() for e in res_many.errors)

        model2, _ = _approved_sales_model()
        model2.source_views.append(AnalyticalSourceView(cds_view_name="I_CUSTOMERTEXT", role="TEXT"))
        model2.joins.append(
            AnalyticalJoinSpec(
                source_cds_view="I_BILLINGDOCUMENTITEM",
                target_cds_view="I_CUSTOMERTEXT",
                alias="_TxtJoin",
                join_type="LEFT OUTER",
                on_condition="Source.Customer = _TxtJoin.Customer",
                cardinality="0..1",
            )
        )
        res_txt = CubeCDSGenerator().generate(model2)
        assert res_txt.success is False
        assert any("text view" in e.lower() for e in res_txt.errors)

    def test_language_dependent_text_association_preserved_not_flattened(self):
        model, _ = _approved_sales_model(with_kpi_formulas=False)
        model.source_views.append(AnalyticalSourceView(cds_view_name="I_CUSTOMERTEXT", role="TEXT"))
        model.associations.append(
            AnalyticalAssociationSpec(
                name="_Text",
                source_cds_view="I_CUSTOMER",
                target_cds_view="I_CUSTOMERTEXT",
                cardinality="0..*",
                on_condition="$projection.Customer = _Text.Customer",
                expose=True,
            )
        )
        appr = PlanApprovalService.approve_plan(
            model,
            approved_by="arch",
            expected_hash=PlanApprovalService.compute_model_hash(model, model_version=1),
        )
        res = CDSGenerationOrchestrator().generate(model, appr)
        assert res.validation.valid is True
        assert "association [0..*] to I_CUSTOMERTEXT as _Text" in res.cube_ddl_source
        assert "join I_CUSTOMERTEXT" not in res.cube_ddl_source
        assert any("language" in w.lower() for w in res.warnings)

    def test_consumption_blocks_missing_cube_field_and_validator_flags_corrupt_ddl(self):
        model, approval = _approved_sales_model(with_kpi_formulas=False)
        cube_res = CubeCDSGenerator().generate(model)
        assert cube_res.success is True

        # Missing Cube field requested by Consumption
        bad_model = model.model_copy(deep=True)
        bad_model.consumption_query.expose_dimensions.append("MissingDimensionXYZ")
        cons_bad = ConsumptionCDSGenerator().generate(bad_model, cube_res)
        assert cons_bad.success is False
        assert any("MissingDimensionXYZ" in e for e in cons_bad.errors)

        # Corrupt generated DDL caught by GeneratedCDSValidator
        good_cons = ConsumptionCDSGenerator().generate(model, cube_res)
        corrupt_cube = cube_res.model_copy(
            update={
                "artifact": cube_res.artifact.model_copy(
                    update={"ddl_source": cube_res.artifact.ddl_source + "\n@Analytics.query: true\nNDIV0(1/0)"}
                )
            }
        )
        corrupt_cons = good_cons.model_copy(
            update={
                "artifact": good_cons.artifact.model_copy(
                    update={"ddl_source": good_cons.artifact.ddl_source.replace("ZI_SALES_PERF_CUBE", "ZI_WRONG_CUBE")}
                )
            }
        )
        report = GeneratedCDSValidator.validate(model, corrupt_cube, corrupt_cons)
        assert report.valid is False
        assert report.status == "STATIC_VALIDATION_FAILED"
        assert any("@Analytics.query" in e for e in report.errors)
        assert any("NDIV0" in e for e in report.errors)
        assert any("ZI_SALES_PERF_CUBE" in e for e in report.errors)

    def test_unsupported_formula_and_row_level_formula_in_consumption(self):
        model, _ = _approved_sales_model(with_kpi_formulas=False)
        # Missing denominator blocks Consumption formula compilation
        model.consumption_query.kpi_formulas = [
            FormulaIR(
                formula_id="BAD_RATIO",
                alias="BrokenRatio",
                operation="SAFE_DIVIDE",
                numerator="NetAmount",
                denominator="",
                calculation_phase="POST_AGGREGATION",
            )
        ]
        appr = PlanApprovalService.approve_plan(
            model,
            approved_by="arch",
            expected_hash=PlanApprovalService.compute_model_hash(model, model_version=1),
        )
        res = CDSGenerationOrchestrator().generate(model, appr)
        assert res.generation_status == "FAILED"
        assert any("denominator" in e.lower() for e in res.errors)

    def test_cube_division_by_zero_protection_in_row_level_formula(self):
        model, _ = _approved_sales_model(with_kpi_formulas=False)
        model.formulas = [
            FormulaIR(
                formula_id="FORMULA_SAFE_DIVISION",
                alias="SafeUnitAmount",
                operation="SAFE_DIVIDE",
                numerator="NetAmount",
                denominator="BillingQuantity",
                calculation_phase="ROW_LEVEL",
                result_semantics="DIMENSIONLESS",
            )
        ]
        appr = PlanApprovalService.approve_plan(
            model,
            approved_by="arch",
            expected_hash=PlanApprovalService.compute_model_hash(model, model_version=1),
        )
        res = CDSGenerationOrchestrator().generate(model, appr)
        assert res.validation.valid is True
        assert "case when Source.BillingQuantity <> 0 then division( Source.NetAmount, Source.BillingQuantity, 4 )" in res.cube_ddl_source
        assert "NDIV0" not in res.cube_ddl_source


# ==============================================================================
# Slice 3C Corrective Regressions: Formula Integrity, Params, UNION, SQL Name,
# Approval Hash Coverage & Mislabeled Language-Dependent Text Join Defense
# ==============================================================================


class TestSlice3CCorrectiveRegressions:
    def test_gross_margin_rejects_revenue_over_cost_and_missing_gross_profit(self):
        # 1. Revenue / Cost must be rejected for FORMULA_GROSS_MARGIN_PCT
        m_bad, _ = _approved_sales_model(with_kpi_formulas=False)
        m_bad.consumption_query.kpi_formulas = [
            FormulaIR(
                formula_id="FORMULA_GROSS_MARGIN_PCT",
                alias="GrossMarginPct",
                operation="PERCENTAGE",
                numerator="NetAmount",
                denominator="CostAmount",
                calculation_phase="POST_AGGREGATION",
                result_semantics="DIMENSIONLESS",
            )
        ]
        a_bad = PlanApprovalService.approve_plan(
            m_bad, approved_by="arch", expected_hash=PlanApprovalService.compute_model_hash(m_bad)
        )
        r_bad = CDSGenerationOrchestrator().generate(m_bad, a_bad)
        assert r_bad.generation_status == "FAILED"
        assert any("FORMULA_REVENUE_TO_COST_RATIO" in e for e in r_bad.errors)

        # 2. GrossProfitAmount / NetAmount rejected when GrossProfitAmount does not exist in Cube
        m_miss, _ = _approved_sales_model(with_row_formula=False, with_kpi_formulas=False)
        m_miss.consumption_query.kpi_formulas = [
            FormulaIR(
                formula_id="FORMULA_GROSS_MARGIN_PCT",
                alias="GrossMarginPct",
                operation="PERCENTAGE",
                numerator="GrossProfitAmount",
                denominator="NetAmount",
                calculation_phase="POST_AGGREGATION",
                result_semantics="DIMENSIONLESS",
            )
        ]
        a_miss = PlanApprovalService.approve_plan(
            m_miss, approved_by="arch", expected_hash=PlanApprovalService.compute_model_hash(m_miss)
        )
        r_miss = CDSGenerationOrchestrator().generate(m_miss, a_miss)
        assert r_miss.generation_status == "FAILED"
        assert any("GrossProfitAmount" in e for e in r_miss.errors)

    def test_revenue_to_cost_ratio_compiles_separately_and_rejects_gross_profit(self):
        m_ok, _ = _approved_sales_model(with_row_formula=True, with_kpi_formulas=False)
        m_ok.consumption_query.kpi_formulas = [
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
            )
        ]
        a_ok = PlanApprovalService.approve_plan(
            m_ok, approved_by="arch", expected_hash=PlanApprovalService.compute_model_hash(m_ok)
        )
        r_ok = CDSGenerationOrchestrator().generate(m_ok, a_ok)
        assert r_ok.validation.valid is True
        assert "ratio_of( portion => curr_to_decfloat_amount( NetAmount ), total => curr_to_decfloat_amount( CostAmount ) ) * 100 as RevenueToCostPct" in r_ok.consumption_ddl_source

        # Confusing GrossProfitAmount / NetAmount as Revenue-to-Cost Ratio must fail
        m_swap = m_ok.model_copy(deep=True)
        m_swap.consumption_query.kpi_formulas = [
            FormulaIR(
                formula_id="FORMULA_REVENUE_TO_COST_RATIO",
                alias="RevenueToCostPct",
                operation="PERCENTAGE",
                numerator="GrossProfitAmount",
                denominator="NetAmount",
                calculation_phase="POST_AGGREGATION",
                result_semantics="DIMENSIONLESS",
            )
        ]
        a_swap = PlanApprovalService.approve_plan(
            m_swap, approved_by="arch", expected_hash=PlanApprovalService.compute_model_hash(m_swap)
        )
        r_swap = CDSGenerationOrchestrator().generate(m_swap, a_swap)
        assert r_swap.generation_status == "FAILED"
        assert any("FORMULA_REVENUE_TO_COST_RATIO" in e for e in r_swap.errors)

    def test_unregistered_formula_and_wrong_contract_rejected_by_both_generators(self):
        # Unregistered formula in Cube
        m_cube, _ = _approved_sales_model(with_kpi_formulas=False)
        m_cube.formulas = [
            FormulaIR(
                formula_id="CUSTOM_UNREGISTERED_KPI",
                alias="CustomKpi",
                operation="SUBTRACT",
                numerator="NetAmount",
                denominator="CostAmount",
                calculation_phase="ROW_LEVEL",
                result_semantics="AMOUNT",
                currency_reference="TransactionCurrency",
            )
        ]
        cube_fail = CubeCDSGenerator().generate(m_cube)
        assert cube_fail.success is False
        assert any("Unregistered formula_id" in e for e in cube_fail.errors)

        # Unregistered formula in Consumption
        m_cons, _ = _approved_sales_model(with_kpi_formulas=False)
        cube_ok = CubeCDSGenerator().generate(m_cons)
        m_cons.consumption_query.kpi_formulas = [
            FormulaIR(
                formula_id="CUSTOM_UNREGISTERED_RATIO",
                alias="CustomRatio",
                operation="PERCENTAGE",
                numerator="NetAmount",
                denominator="CostAmount",
                calculation_phase="POST_AGGREGATION",
                result_semantics="DIMENSIONLESS",
            )
        ]
        cons_fail = ConsumptionCDSGenerator().generate(m_cons, cube_ok)
        assert cons_fail.success is False
        assert any("Unregistered formula_id" in e for e in cons_fail.errors)

        # Registered formula with wrong operation in Consumption
        m_op = m_cons.model_copy(deep=True)
        m_op.consumption_query.kpi_formulas = [
            FormulaIR(
                formula_id="FORMULA_GROSS_MARGIN_PCT",
                alias="GrossMarginPct",
                operation="RATIO",
                numerator="( NetAmount - CostAmount )",
                denominator="NetAmount",
                calculation_phase="POST_AGGREGATION",
                result_semantics="DIMENSIONLESS",
            )
        ]
        op_fail = ConsumptionCDSGenerator().generate(m_op, cube_ok)
        assert op_fail.success is False
        assert any("incompatible operation" in e for e in op_fail.errors)

        # ROW_LEVEL formula placed in Consumption is blocked (not silently skipped)
        m_phase = m_cons.model_copy(deep=True)
        m_phase.consumption_query.kpi_formulas = [
            FormulaIR(
                formula_id="FORMULA_GROSS_PROFIT",
                alias="GrossProfitAmount",
                operation="SUBTRACT",
                numerator="NetAmount",
                denominator="CostAmount",
                calculation_phase="ROW_LEVEL",
                result_semantics="AMOUNT",
                currency_reference="TransactionCurrency",
            )
        ]
        phase_fail = ConsumptionCDSGenerator().generate(m_phase, cube_ok)
        assert phase_fail.success is False
        assert any("ROW_LEVEL" in e for e in phase_fail.errors)

    def test_parameter_type_mismatch_blocked_and_missing_source_type_warns(self):
        # Missing source parameter_types -> REQUIRES_VALIDATION warning
        m_warn, a_warn = _approved_sales_model(with_params=True, with_row_formula=True)
        r_warn = CDSGenerationOrchestrator().generate(m_warn, a_warn)
        assert r_warn.generation_status == "GENERATED_WITH_WARNINGS"
        assert any("REQUIRES_VALIDATION" in w and "parameter_types" in w for w in r_warn.warnings)

        # Explicit source parameter type mismatch -> BLOCKED
        m_mismatch = m_warn.model_copy(deep=True)
        m_mismatch.source_views[0].parameter_types = {"P_DisplayCurrency": "abap.cuky"}
        a_mismatch = PlanApprovalService.approve_plan(
            m_mismatch, approved_by="arch", expected_hash=PlanApprovalService.compute_model_hash(m_mismatch)
        )
        r_mismatch = CDSGenerationOrchestrator().generate(m_mismatch, a_mismatch)
        assert r_mismatch.generation_status == "BLOCKED"
        assert any("Parameter type mismatch" in e for e in r_mismatch.errors)

    def test_union_cube_binds_branch_params_and_blocks_row_level_formula(self):
        base = AnalyticalModel(
            model_id="mdl-union-params",
            cube_name="ZI_UNION_PARAM_CUBE",
            business_domain="Inventory",
            sap_release="2025",
            cube_grain="UNION grain (Material)",
            source_views=[
                AnalyticalSourceView(
                    cds_view_name="I_STOCK_A",
                    role="UNION_BRANCH",
                    is_parameterized=True,
                    parameters=["P_KeyDate"],
                    parameter_types={"P_KeyDate": "abap.dats"},
                ),
                AnalyticalSourceView(
                    cds_view_name="I_STOCK_B",
                    role="UNION_BRANCH",
                    is_parameterized=True,
                    parameters=["P_KeyDate"],
                    parameter_types={"P_KeyDate": "abap.dats"},
                ),
            ],
            keys=[
                AnalyticalFieldRef(
                    field_name="Material",
                    source_cds_view="I_STOCK_A",
                    source_field="Material",
                    data_type="CHAR",
                    is_key=True,
                    semantic_role=AnalyticalRole.KEY,
                )
            ],
            quantity_references=[
                AnalyticalFieldRef(
                    field_name="BaseUnit",
                    source_cds_view="I_STOCK_A",
                    source_field="BaseUnit",
                    data_type="UNIT",
                    semantic_role=AnalyticalRole.UNIT_OF_MEASURE,
                )
            ],
            measures=[
                AnalyticalMeasureSpec(
                    field_name="QtyA",
                    source_cds_view="I_STOCK_A",
                    source_field="QtyA",
                    data_type="QUAN",
                    quantity_reference="BaseUnit",
                    aggregation_default="#NONE",
                    aggregation_behavior=AggregationBehavior.SEMI_ADDITIVE,
                    measure_category=MeasureCategory.SEMI_ADDITIVE,
                ),
                AnalyticalMeasureSpec(
                    field_name="QtyB",
                    source_cds_view="I_STOCK_B",
                    source_field="QtyB",
                    data_type="QUAN",
                    quantity_reference="BaseUnit",
                    aggregation_default="#NONE",
                    aggregation_behavior=AggregationBehavior.SEMI_ADDITIVE,
                    measure_category=MeasureCategory.SEMI_ADDITIVE,
                ),
            ],
            parameters=[AnalyticalParameterSpec(name="P_KeyDate", data_type="abap.dats")],
        )
        appr = PlanApprovalService.approve_plan(
            base, approved_by="arch", expected_hash=PlanApprovalService.compute_model_hash(base)
        )
        res = CDSGenerationOrchestrator().generate(base, appr)
        assert res.validation.valid is True
        assert "I_STOCK_A( P_KeyDate : $parameters.P_KeyDate ) as Branch1" in res.cube_ddl_source
        assert "I_STOCK_B( P_KeyDate : $parameters.P_KeyDate ) as Branch2" in res.cube_ddl_source
        assert res.cube.artifact.parameters_forwarded == {"P_KeyDate": "$parameters.P_KeyDate"}

        # ROW_LEVEL formula on UNION ALL Cube must be explicitly blocked (not silently dropped)
        with_formula = base.model_copy(deep=True)
        with_formula.formulas = [
            FormulaIR(
                formula_id="FORMULA_TARGET_GAP",
                alias="QtyGap",
                operation="SUBTRACT",
                numerator="QtyA",
                denominator="QtyB",
                calculation_phase="ROW_LEVEL",
                result_semantics="AMOUNT",
                currency_reference="BaseUnit",
            )
        ]
        appr_f = PlanApprovalService.approve_plan(
            with_formula, approved_by="arch", expected_hash=PlanApprovalService.compute_model_hash(with_formula)
        )
        res_f = CDSGenerationOrchestrator().generate(with_formula, appr_f)
        assert res_f.generation_status == "FAILED"
        assert any("UNION ALL" in e and "ROW_LEVEL" in e for e in res_f.errors)

    def test_multi_source_expression_qualification_and_unresolved_operand_rejected(self):
        model, _ = _approved_sales_model(with_kpi_formulas=False)
        model.formulas = [
            FormulaIR(
                formula_id="FORMULA_GROSS_PROFIT",
                alias="GrossProfitAmount",
                operation="SUBTRACT",
                numerator="NetAmount",
                denominator="CostAmount",
                calculation_phase="ROW_LEVEL",
                result_semantics="AMOUNT",
                currency_reference="TransactionCurrency",
            )
        ]
        ok_res = CubeCDSGenerator().generate(model)
        assert ok_res.success is True
        assert "( Source.NetAmount - Source.CostAmount ) as GrossProfitAmount" in ok_res.artifact.ddl_source

        # Multi-source qualifier map resolves primary fields to Source.* and joined fields to _Cust.*
        from src.services.analytical_cds_generation.generation.cube_generator import (
            _build_field_qualifier_map,
            _source_alias_map,
        )

        primary_sv, alias_map = _source_alias_map(model)
        qmap = _build_field_qualifier_map(model, primary_sv, alias_map)
        assert qmap["NetAmount"] == "Source.NetAmount"
        assert qmap["CustomerName"] == "_Cust.CustomerName"

        # Unresolved operand fails cleanly
        bad_model = model.model_copy(deep=True)
        bad_model.formulas[0].denominator = "UnknownCostXYZ"
        bad_res = CubeCDSGenerator().generate(bad_model)
        assert bad_res.success is False
        assert any("UnknownCostXYZ" in e for e in bad_res.errors)

    def test_classic_sql_view_name_collision_resolution_and_readonly_catalog_check(self, tmp_path):
        import sqlite3

        model, appr = _approved_sales_model(
            release="2023",
            query_type="CLASSIC_ANALYTICAL_QUERY",
            with_row_formula=True,
            with_kpi_formulas=False,
        )
        # 1. Collision resolved deterministically via caller-provided existing_sql_view_names
        res_set = CDSGenerationOrchestrator().generate(
            model,
            appr,
            existing_sql_view_names={"ZC_SALES_PERF_Q"},
        )
        assert res_set.validation.valid is True
        assert "@AbapCatalog.sqlViewName: 'ZC_SALES_PERF_Q'" not in res_set.consumption_ddl_source
        assert any("collided" in w.lower() for w in res_set.warnings)

        # Deterministic repeat run produces the exact same resolved SQL view name
        res_set2 = CDSGenerationOrchestrator().generate(
            model,
            appr,
            existing_sql_view_names={"ZC_SALES_PERF_Q"},
        )
        assert res_set.consumption_ddl_source == res_set2.consumption_ddl_source

        # 2. Collision resolved via read-only SQLite catalog check (mode=ro)
        db_file = tmp_path / "mock_cds.db"
        conn = sqlite3.connect(str(db_file))
        conn.execute("CREATE TABLE cds_views (cds_name TEXT PRIMARY KEY, sql_view_name TEXT)")
        conn.execute("INSERT INTO cds_views VALUES ('I_EXISTING', 'ZC_SALES_PERF_Q')")
        conn.commit()
        conn.close()

        res_db = CDSGenerationOrchestrator().generate(
            model,
            appr,
            check_catalog_sql_names=True,
            catalog_db_path=db_file,
        )
        assert res_db.validation.valid is True
        assert "@AbapCatalog.sqlViewName: 'ZC_SALES_PERF_Q'" not in res_db.consumption_ddl_source
        assert res_db.consumption_ddl_source == res_set.consumption_ddl_source

    def test_approval_hash_covers_all_material_metadata_fields(self):
        base, _ = _approved_sales_model(with_params=True, with_row_formula=True)
        h0 = PlanApprovalService.compute_model_hash(base)

        def _mutated(**kwargs):
            return base.model_copy(deep=True)

        m_obj = _mutated()
        m_obj.business_objective = "Changed objective"
        assert PlanApprovalService.compute_model_hash(m_obj) != h0

        m_req = _mutated()
        m_req.source_requirement_ids = ["REQ-999"]
        assert PlanApprovalService.compute_model_hash(m_req) != h0

        m_lbl = _mutated()
        m_lbl.dimensions[0].label = "Updated Customer Label"
        assert PlanApprovalService.compute_model_hash(m_lbl) != h0

        m_mlbl = _mutated()
        m_mlbl.measures[0].label = "Updated Revenue Label"
        assert PlanApprovalService.compute_model_hash(m_mlbl) != h0

        m_fan = _mutated()
        m_fan.joins[0].fanout_risk = "HIGH"
        assert PlanApprovalService.compute_model_hash(m_fan) != h0

        m_sac = _mutated()
        m_sac.consumption_query.sac_live_ina_ready = False
        assert PlanApprovalService.compute_model_hash(m_sac) != h0

        m_pt = _mutated()
        m_pt.source_views[0].parameter_types = {"P_DisplayCurrency": "vdm_v_display_currency"}
        assert PlanApprovalService.compute_model_hash(m_pt) != h0

    def test_mislabeled_language_dependent_text_view_join_blocked(self):
        model, _ = _approved_sales_model(with_kpi_formulas=False)
        # Mislabeled as MASTER_DATA, but referenced via text_association and language filter
        model.source_views.append(AnalyticalSourceView(cds_view_name="I_CUSTOMERTEXT", role="MASTER_DATA"))
        model.dimensions[0].text_association = "_CustomerText"
        model.associations.append(
            AnalyticalAssociationSpec(
                name="_CustomerText",
                source_cds_view="I_CUSTOMER",
                target_cds_view="I_CUSTOMERTEXT",
                cardinality="0..*",
                on_condition="$projection.Customer = _CustomerText.Customer and _CustomerText.Language = $session.system_language",
                expose=True,
            )
        )
        model.joins.append(
            AnalyticalJoinSpec(
                source_cds_view="I_BILLINGDOCUMENTITEM",
                target_cds_view="I_CUSTOMERTEXT",
                alias="_CustTxtJoin",
                join_type="LEFT OUTER",
                on_condition="Source.SoldToParty = _CustTxtJoin.Customer",
                cardinality="0..1",
            )
        )
        res = CubeCDSGenerator().generate(model)
        assert res.success is False
        assert any("language-dependent text view" in e.lower() for e in res.errors)
        # Ensure the model-level to-many FK/text safety error is also preserved (never masked)
        assert any("to-many association" in e.lower() for e in res.errors)

    def test_mislabeled_text_view_blocked_even_when_model_valid(self):
        # Model passes validate_model() (0..1 association), yet text_association + language filter
        # still prove it is a language-dependent text view and must block flat joining.
        model, _ = _approved_sales_model(with_kpi_formulas=False)
        model.source_views.append(AnalyticalSourceView(cds_view_name="I_CUSTOMERTEXT", role="MASTER_DATA"))
        model.dimensions[0].text_association = "_CustomerText"
        model.associations.append(
            AnalyticalAssociationSpec(
                name="_CustomerText",
                source_cds_view="I_CUSTOMER",
                target_cds_view="I_CUSTOMERTEXT",
                cardinality="0..1",
                on_condition="$projection.Customer = _CustomerText.Customer and _CustomerText.Language = $session.system_language",
                expose=True,
            )
        )
        model.joins.append(
            AnalyticalJoinSpec(
                source_cds_view="I_BILLINGDOCUMENTITEM",
                target_cds_view="I_CUSTOMERTEXT",
                alias="_CustTxtJoin",
                join_type="LEFT OUTER",
                on_condition="Source.SoldToParty = _CustTxtJoin.Customer",
                cardinality="0..1",
            )
        )
        assert model.validate_model().valid is True
        res = CubeCDSGenerator().generate(model)
        assert res.success is False
        assert any("language-dependent text view" in e.lower() for e in res.errors)

    def test_early_return_validation_reports_are_honest_not_run(self):
        from unittest.mock import patch

        from src.services.analytical_cds_generation.generation.models import (
            CDSValidationReport,
            make_not_run_validation_report,
        )

        # Bare defaults must never report valid=True or 18 checks executed
        default_report = CDSValidationReport()
        assert default_report.valid is False
        assert default_report.status == "NOT_RUN"
        assert default_report.checks_performed == 0
        assert default_report.cube_valid is False
        assert default_report.consumption_valid is False
        assert default_report.replaces_sap_activation is False
        assert default_report.sap_adt_syntax_check_performed is False

        factory_report = make_not_run_validation_report(errors=["blocked"])
        assert factory_report.valid is False
        assert factory_report.status == "NOT_RUN"
        assert factory_report.checks_performed == 0
        assert factory_report.errors == ["blocked"]

        model, approval = _approved_sales_model(with_params=True, with_row_formula=True)
        orch = CDSGenerationOrchestrator()

        # 1. Missing approval
        r_missing = orch.generate(model, None)
        assert r_missing.generation_status == "BLOCKED"
        assert r_missing.validation.status == "NOT_RUN"
        assert r_missing.validation.valid is False
        assert r_missing.validation.checks_performed == 0

        # 2. Invalidated approval
        r_inv = orch.generate(model, approval.model_copy(update={"status": "INVALIDATED"}))
        assert r_inv.generation_status == "BLOCKED"
        assert r_inv.validation.status == "NOT_RUN"
        assert r_inv.validation.valid is False

        # 3. Stale hash
        stale = model.model_copy(deep=True)
        stale.business_objective = "Modified after sign-off"
        r_stale = orch.generate(stale, approval)
        assert r_stale.generation_status == "BLOCKED"
        assert r_stale.validation.status == "NOT_RUN"
        assert r_stale.validation.valid is False

        # 4. Unsupported release (bypassing pydantic field validator via patch)
        with patch(
            "src.services.analytical_cds_generation.generation.cds_generation_orchestrator."
            "CompatibilityEngine.is_supported_release",
            return_value=False,
        ):
            r_rel = orch.generate(model, approval)
        assert r_rel.generation_status == "BLOCKED"
        assert r_rel.validation.status == "NOT_RUN"
        assert r_rel.validation.valid is False

        # 5. Parameter propagation failure
        bad_param = model.model_copy(deep=True)
        bad_param.source_views[0].parameter_types = {"P_DisplayCurrency": "abap.cuky"}
        bad_param_appr = PlanApprovalService.approve_plan(
            bad_param, approved_by="arch", expected_hash=PlanApprovalService.compute_model_hash(bad_param)
        )
        r_param = orch.generate(bad_param, bad_param_appr)
        assert r_param.generation_status == "BLOCKED"
        assert r_param.validation.status == "NOT_RUN"
        assert r_param.validation.valid is False
        assert r_param.validation.errors

        # 6. Cube generation failure
        bad_cube = model.model_copy(deep=True)
        bad_cube.joins.append(
            AnalyticalJoinSpec(
                source_cds_view="I_BILLINGDOCUMENTITEM",
                target_cds_view="I_CUSTOMER",
                alias="_UnsafeMany",
                join_type="LEFT OUTER",
                on_condition="Source.SoldToParty = _UnsafeMany.Customer",
                cardinality="0..*",
            )
        )
        bad_cube_appr = PlanApprovalService.approve_plan(
            bad_cube, approved_by="arch", expected_hash=PlanApprovalService.compute_model_hash(bad_cube)
        )
        r_cube = orch.generate(bad_cube, bad_cube_appr)
        assert r_cube.generation_status == "FAILED"
        assert r_cube.validation.status == "NOT_RUN"
        assert r_cube.validation.valid is False
        assert r_cube.validation.checks_performed == 0

        # 7. Consumption generation failure
        bad_cons = model.model_copy(deep=True)
        bad_cons.consumption_query.expose_dimensions.append("NoSuchCubeField")
        bad_cons_appr = PlanApprovalService.approve_plan(
            bad_cons, approved_by="arch", expected_hash=PlanApprovalService.compute_model_hash(bad_cons)
        )
        r_cons = orch.generate(bad_cons, bad_cons_appr)
        assert r_cons.generation_status == "FAILED"
        assert r_cons.validation.status == "NOT_RUN"
        assert r_cons.validation.valid is False
        assert r_cons.validation.checks_performed == 0


# ==============================================================================
# Slice 3C Polish: Parameter Types, Auto FormulaIR Mapping, Operand Validation,
# Exports Cleanup & Full Offline End-to-End Integration Test
# ==============================================================================


class TestSlice3CPolishAndEndToEnd:
    @staticmethod
    def _param_billing_view(
        *,
        view_name: str = "I_BILLINGDOCUMENTITEM",
        params: list[dict[str, str]] | None = None,
        with_cost: bool = True,
    ) -> CDSViewMetadata:
        fields = [
            CDSFieldMetadata(name="BillingDocument", abap_type="CHAR", is_key=True),
            CDSFieldMetadata(name="BillingDocumentItem", abap_type="NUMC", is_key=True),
            CDSFieldMetadata(name="Customer", abap_type="CHAR"),
            CDSFieldMetadata(
                name="TransactionCurrency",
                abap_type="CUKY",
                annotations={"Semantics.currencyCode": True},
            ),
            CDSFieldMetadata(
                name="BillingQuantityUnit",
                abap_type="UNIT",
                annotations={"Semantics.unitOfMeasure": True},
            ),
            CDSFieldMetadata(
                name="NetAmount",
                abap_type="CURR",
                annotations={"Semantics.amount.currencyCode": "TransactionCurrency"},
            ),
            CDSFieldMetadata(
                name="BillingQuantity",
                abap_type="QUAN",
                annotations={"Semantics.quantity.unitOfMeasure": "BillingQuantityUnit"},
            ),
        ]
        if with_cost:
            fields.append(
                CDSFieldMetadata(
                    name="CostAmount",
                    abap_type="CURR",
                    annotations={"Semantics.amount.currencyCode": "TransactionCurrency"},
                )
            )
        return CDSViewMetadata(
            view_name=view_name,
            layer=DomainCDSLayer.BASIC,
            parameters=params or [],
            fields=fields,
        )

    def test_planner_populates_parameter_types_and_blocks_mismatch(self):
        # 1. Canonical casing, case-insensitive deduplication, missing type conservativeness
        v1 = self._param_billing_view(
            view_name="I_FACT_ONE",
            params=[
                {"name": "P_DisplayCurrency", "data_type": "vdm_v_display_currency"},
                {"name": "p_displaycurrency", "data_type": "abap.cuky"},  # duplicate case-insensitively
                {"name": "P_KeyDate", "data_type": ""},  # missing type (must NOT invent)
            ],
        )
        req = RequirementAnalysisResult(
            status="completed",
            s4hana_release="2025",
            domain="Sales",
            required_fields=[
                RequiredFieldPayload(name="Customer", semantic_type="DIMENSION"),
                RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE"),
                RequiredFieldPayload(name="CostAmount", semantic_type="MEASURE"),
            ],
        )
        plan = AnalyticalModelPlanner().plan(req, [v1], sap_release="2025")
        sv = plan.analytical_model.source_views[0]
        assert sv.parameters == ["P_DisplayCurrency", "P_KeyDate"]
        assert sv.parameter_types == {"P_DisplayCurrency": "vdm_v_display_currency"}
        assert "P_KeyDate" not in sv.parameter_types
        assert any("P_KeyDate" in w and "REQUIRES_VALIDATION" in w for w in plan.warnings)

        # 2. Valid parameter propagation Planner -> Generator
        v_valid = self._param_billing_view(
            params=[{"name": "P_DisplayCurrency", "data_type": "vdm_v_display_currency"}]
        )
        plan_ok = AnalyticalModelPlanner().plan(req, [v_valid], sap_release="2025")
        assert plan_ok.parameter_errors == []
        assert plan_ok.analytical_model.source_views[0].parameter_types == {
            "P_DisplayCurrency": "vdm_v_display_currency"
        }
        appr_ok = PlanApprovalService.approve_plan(
            plan_ok.analytical_model,
            approved_by="arch",
            expected_hash=plan_ok.plan_hash or "",
        )
        gen_ok = CDSGenerationOrchestrator().generate(plan_ok.analytical_model, appr_ok)
        assert gen_ok.validation.valid is True
        assert not any("without an explicit source data type" in w for w in gen_ok.warnings)
        assert "P_DisplayCurrency : vdm_v_display_currency" in gen_ok.cube_ddl_source
        assert "P_DisplayCurrency : $parameters.P_DisplayCurrency" in gen_ok.consumption_ddl_source

        # 3. Multiple source views with differing parameter types -> blocked in both Planner & Generator
        v_a = self._param_billing_view(
            view_name="I_SRC_A",
            params=[{"name": "P_DisplayCurrency", "data_type": "vdm_v_display_currency"}],
        )
        v_b = self._param_billing_view(
            view_name="I_SRC_B",
            params=[{"name": "P_DisplayCurrency", "data_type": "abap.cuky"}],
        )
        plan_mm = AnalyticalModelPlanner().plan(req, [v_a, v_b], sap_release="2025")
        assert any("Parameter type mismatch" in e for e in plan_mm.parameter_errors)
        appr_mm = PlanApprovalService.approve_plan(
            plan_mm.analytical_model,
            approved_by="arch",
            expected_hash=plan_mm.plan_hash or "",
        )
        gen_mm = CDSGenerationOrchestrator().generate(plan_mm.analytical_model, appr_mm)
        assert gen_mm.generation_status == "BLOCKED"
        assert any("Parameter type mismatch" in e for e in gen_mm.errors)

    def test_calculated_candidates_to_formula_ir_contracts(self):
        from src.services.requirement_intelligence.models import (
            SemanticBlueprint,
            SemanticFieldCandidate,
        )

        # Valid auto-derived GrossProfit (SUBTRACT/ROW_LEVEL/AMOUNT), GrossMarginPct
        # (GrossProfit/NetAmount -> PERCENTAGE/POST_AGGREGATION/DIMENSIONLESS), and
        # RevenueToCostPct (distinct NetAmount/CostAmount -> PERCENTAGE/DIMENSIONLESS).
        req = RequirementAnalysisResult(
            status="completed",
            s4hana_release="2025",
            domain="Sales",
            required_fields=[
                RequiredFieldPayload(name="Customer", semantic_type="DIMENSION"),
                RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE"),
                RequiredFieldPayload(name="CostAmount", semantic_type="MEASURE"),
            ],
            semantic_blueprint=SemanticBlueprint(
                calculated_measures=[
                    # Intentionally place GrossMarginPct before GrossProfit to test dependency/phase ordering
                    SemanticFieldCandidate(
                        name="GrossMarginPct",
                        semantic_type="MEASURE",
                        numerator="GrossProfitAmount",
                        denominator="NetAmount",
                    ),
                    SemanticFieldCandidate(
                        name="GrossProfitAmount",
                        semantic_type="MEASURE",
                        numerator="NetAmount",
                        denominator="CostAmount",
                    ),
                    SemanticFieldCandidate(
                        name="RevenueToCostPct",
                        semantic_type="MEASURE",
                        numerator="NetAmount",
                        denominator="CostAmount",
                    ),
                ]
            ),
        )
        plan = AnalyticalModelPlanner().plan(req, [self._param_billing_view()], sap_release="2025")
        assert plan.analytical_model is not None
        assert plan.blocking_reasons == []
        gp = next(f for f in plan.analytical_model.formulas if f.alias == "GrossProfitAmount")
        assert gp.formula_id == "FORMULA_GROSS_PROFIT"
        assert gp.operation == "SUBTRACT"
        assert gp.calculation_phase == "ROW_LEVEL"
        assert gp.result_semantics == "AMOUNT"
        assert gp.currency_reference == "TransactionCurrency"
        assert gp.numerator_is_currency is True and gp.denominator_is_currency is True

        gm = next(f for f in plan.analytical_model.consumption_query.kpi_formulas if f.alias == "GrossMarginPct")
        assert gm.formula_id == "FORMULA_GROSS_MARGIN_PCT"
        assert gm.operation == "PERCENTAGE"
        assert gm.result_semantics == "DIMENSIONLESS"
        assert gm.numerator == "GrossProfitAmount" and gm.denominator == "NetAmount"
        assert gm.numerator_is_currency is True and gm.denominator_is_currency is True

        r2c = next(f for f in plan.analytical_model.consumption_query.kpi_formulas if f.alias == "RevenueToCostPct")
        assert r2c.formula_id == "FORMULA_REVENUE_TO_COST_RATIO"
        assert r2c.operation == "PERCENTAGE"
        assert r2c.result_semantics == "DIMENSIONLESS"

        # Invalid operand combo & ambiguous/unsupported candidates are NOT silently compiled
        req_bad = req.model_copy(deep=True)
        req_bad.semantic_blueprint.calculated_measures = [
            SemanticFieldCandidate(
                name="GrossMarginPct",
                semantic_type="MEASURE",
                numerator="NetAmount",
                denominator="CostAmount",
            ),
            SemanticFieldCandidate(
                name="UnknownCustomMetric",
                semantic_type="MEASURE",
                numerator="NetAmount",
                denominator="CostAmount",
            ),
            SemanticFieldCandidate(
                name="RevenueToCostRatio",
                semantic_type="MEASURE",
            ),
        ]
        plan_bad = AnalyticalModelPlanner().plan(req_bad, [self._param_billing_view()], sap_release="2025")
        assert plan_bad.status == "REQUIRES_VALIDATION"
        assert len(plan_bad.analytical_model.consumption_query.kpi_formulas) == 0
        assert any("FORMULA_REVENUE_TO_COST_RATIO" in e for e in plan_bad.blocking_reasons)
        assert any("UnknownCustomMetric" in e for e in plan_bad.blocking_reasons)
        assert any("RevenueToCostRatio" in e for e in plan_bad.blocking_reasons)

    def test_planner_validates_formula_operands_dependencies_and_cycles(self):
        req = RequirementAnalysisResult(
            status="completed",
            s4hana_release="2025",
            domain="Sales",
            required_fields=[
                RequiredFieldPayload(name="Customer", semantic_type="DIMENSION"),
                RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE"),
                RequiredFieldPayload(name="CostAmount", semantic_type="MEASURE"),
                RequiredFieldPayload(name="UnresolvedFieldXYZ", semantic_type="MEASURE"),
            ],
        )
        # 1. Missing source operand & unresolved candidate field rejected during planning
        plan_miss = AnalyticalModelPlanner().plan(
            req,
            [self._param_billing_view()],
            sap_release="2025",
            extra_formulas=[
                FormulaIR(
                    formula_id="FORMULA_GROSS_PROFIT",
                    alias="BadProfit",
                    operation="SUBTRACT",
                    numerator="NetAmount",
                    denominator="UnresolvedFieldXYZ",
                    calculation_phase="ROW_LEVEL",
                    result_semantics="AMOUNT",
                    currency_reference="TransactionCurrency",
                ),
                FormulaIR(
                    formula_id="FORMULA_GROSS_PROFIT",
                    alias="BadQualProfit",
                    operation="SUBTRACT",
                    numerator="Source.NetAmount",
                    denominator="Source.NoSuchField",
                    calculation_phase="ROW_LEVEL",
                    result_semantics="AMOUNT",
                    currency_reference="TransactionCurrency",
                ),
            ],
        )
        assert any("UnresolvedFieldXYZ" in e for e in plan_miss.blocking_reasons)
        assert any("Source.NoSuchField" in e for e in plan_miss.blocking_reasons)

        # 2. Valid qualified reference + formula referencing previously derived measure
        plan_chain = AnalyticalModelPlanner().plan(
            req,
            [self._param_billing_view()],
            sap_release="2025",
            extra_formulas=[
                FormulaIR(
                    formula_id="FORMULA_GROSS_PROFIT",
                    alias="GrossProfitAmount",
                    operation="SUBTRACT",
                    numerator="Source.NetAmount",
                    denominator="Source.CostAmount",
                    calculation_phase="ROW_LEVEL",
                    result_semantics="AMOUNT",
                    currency_reference="TransactionCurrency",
                ),
                FormulaIR(
                    formula_id="FORMULA_GROSS_MARGIN_PCT",
                    alias="GrossMarginPct",
                    operation="PERCENTAGE",
                    numerator="GrossProfitAmount",
                    denominator="NetAmount",
                    calculation_phase="POST_AGGREGATION",
                    result_semantics="DIMENSIONLESS",
                    numerator_is_currency=True,
                    denominator_is_currency=True,
                ),
            ],
        )
        by_alias = {fc.alias: fc for fc in plan_chain.formula_checks}
        assert by_alias["GrossProfitAmount"].compatible is True
        assert by_alias["GrossMarginPct"].compatible is True

        # 3. Circular derived-measure dependency blocked
        plan_cyc = AnalyticalModelPlanner().plan(
            req,
            [self._param_billing_view()],
            sap_release="2025",
            extra_formulas=[
                FormulaIR(
                    formula_id="FORMULA_VARIANCE",
                    alias="CycleA",
                    operation="SUBTRACT",
                    numerator="CycleB",
                    denominator="NetAmount",
                    calculation_phase="ROW_LEVEL",
                    result_semantics="AMOUNT",
                    currency_reference="TransactionCurrency",
                ),
                FormulaIR(
                    formula_id="FORMULA_VARIANCE",
                    alias="CycleB",
                    operation="SUBTRACT",
                    numerator="CycleA",
                    denominator="CostAmount",
                    calculation_phase="ROW_LEVEL",
                    result_semantics="AMOUNT",
                    currency_reference="TransactionCurrency",
                ),
            ],
        )
        assert any("Circular formula dependency" in e for e in plan_cyc.blocking_reasons)

    def test_exports_and_registry_count_cleanup(self):
        import src.services.analytical_cds_generation as pkg
        import src.services.analytical_cds_generation.generation as gen_pkg
        from src.services.analytical_cds_generation.formulas import FormulaRegistry

        assert len(FormulaRegistry().formulas) == 40
        assert hasattr(gen_pkg, "make_not_run_validation_report")
        assert hasattr(pkg, "make_not_run_validation_report")
        assert pkg.make_not_run_validation_report is gen_pkg.make_not_run_validation_report

    def test_full_offline_pipeline_requirement_to_generation(self, tmp_path):
        from src.services.requirement_intelligence.config import RequirementIntelligenceConfig
        from src.services.requirement_intelligence.models import RequirementInput
        from src.services.requirement_intelligence.requirement_analyzer import RequirementAnalyzer

        # 1. Real RequirementAnalyzer (pointed at nonexistent temp DB so sap_cds.db is never touched)
        ri_cfg = RequirementIntelligenceConfig(
            cds_db_path=tmp_path / "absent_sap_cds.db",
            s4hana_release="2025",
            s4core_release="109",
            sap_connector_enabled=False,
            sap_connector_type="stub",
            sap_live_read_only=True,
            llm_configured=False,
        )
        req_result = RequirementAnalyzer(config=ri_cfg).analyze(
            RequirementInput(
                requirement=(
                    "Sales Billing analytics.\n"
                    "Required fields: BillingDocument, Customer, NetAmount, BillingQuantity, CostAmount."
                ),
                business_domains=["Sales"],
            )
        )
        extracted_names = {rf.name for rf in req_result.required_fields}
        assert {"BillingDocument", "Customer", "NetAmount", "BillingQuantity", "CostAmount"}.issubset(
            extracted_names
        )

        # 2. Synthetic discovered CDS metadata with typed parameter
        billing_meta = self._param_billing_view(
            params=[{"name": "P_DisplayCurrency", "data_type": "vdm_v_display_currency"}]
        )
        formulas = [
            FormulaIR(
                formula_id="FORMULA_GROSS_PROFIT",
                alias="GrossProfitAmount",
                operation="SUBTRACT",
                numerator="NetAmount",
                denominator="CostAmount",
                calculation_phase="ROW_LEVEL",
                result_semantics="AMOUNT",
                currency_reference="TransactionCurrency",
            ),
            FormulaIR(
                formula_id="FORMULA_GROSS_MARGIN_PCT",
                alias="GrossMarginPct",
                operation="PERCENTAGE",
                numerator="GrossProfitAmount",
                denominator="NetAmount",
                calculation_phase="POST_AGGREGATION",
                result_semantics="DIMENSIONLESS",
                numerator_is_currency=True,
                denominator_is_currency=True,
            ),
        ]

        # 3. Real AnalyticalModelPlanner -> exact AnalyticalModel
        plan = AnalyticalModelPlanner().plan(
            req_result,
            [billing_meta],
            sap_release="2025",
            desired_cube_name="ZI_E2E_SALES_CUBE",
            desired_query_name="ZC_E2E_SALES_Q",
            extra_formulas=formulas,
        )
        assert plan.analytical_model is not None
        assert plan.plan_hash is not None
        assert plan.parameter_errors == []
        assert plan.analytical_model.source_views[0].parameter_types == {
            "P_DisplayCurrency": "vdm_v_display_currency"
        }

        # 4. Real PlanApprovalService -> approve exact planned model
        approval = PlanApprovalService.approve_plan(
            plan.analytical_model,
            approved_by="integration.architect",
            expected_hash=plan.plan_hash,
            model_version=1,
        )
        assert PlanApprovalService.verify_approval(approval, plan.analytical_model, model_version=1) is True

        # 5. Real CDSGenerationOrchestrator -> Cube + Consumption + GeneratedCDSValidator
        gen = CDSGenerationOrchestrator().generate(plan.analytical_model, approval, model_version=1)
        assert gen.approved_model_hash == approval.plan_hash
        assert gen.generation_status in ("GENERATED", "GENERATED_WITH_WARNINGS")
        assert gen.validation.valid is True
        assert gen.validation.status == "STATIC_VALIDATION_PASSED"
        assert gen.validation.checks_performed == 18
        assert gen.validation.replaces_sap_activation is False
        assert gen.validation.sap_adt_syntax_check_performed is False
        assert gen.activation_status == "NOT_PERFORMED"
        assert gen.sac_connection_tested is False
        assert gen.cube_cds_name == "ZI_E2E_SALES_CUBE"
        assert gen.consumption_cds_name == "ZC_E2E_SALES_Q"
        assert "( Source.NetAmount - Source.CostAmount ) as GrossProfitAmount" in gen.cube_ddl_source
        assert "P_DisplayCurrency : vdm_v_display_currency" in gen.cube_ddl_source
        assert "ratio_of( portion => curr_to_decfloat_amount( GrossProfitAmount ), total => curr_to_decfloat_amount( NetAmount ) ) * 100 as GrossMarginPct" in gen.consumption_ddl_source
        assert "as projection on ZI_E2E_SALES_CUBE( P_DisplayCurrency : $parameters.P_DisplayCurrency )" in gen.consumption_ddl_source
