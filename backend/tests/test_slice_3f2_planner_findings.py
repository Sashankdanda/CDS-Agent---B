"""Offline regression tests for Slice 3F.2: Analytical Model Planner Findings & Formula Resolution.

Covers:
1. Genuine self-association handling (visible + warned, NOT blocked as multi-view cycle).
2. Genuine multi-view circular dependency detection (remains blocked even alongside self-assoc).
3. To-many self-association used as FK still blocked by unsafe_to_many check.
4. Gross Margin operand resolution (Revenue + Cost, GrossProfit + Revenue, missing Cost,
   and refusing to assume GrossAmount is Revenue without evidence).
5. Revenue-to-Cost Ratio remaining distinct from Gross Margin (and never auto-compiled without
   explicit operand confirmation).
6. YoY Growth with missing prior-period operands and required parameters.
7. Average Order Value never matched to ordinary FORMULA_AVERAGE.
8. Unsupported calculated KPI handling (MonitorOpenClearedItems stays unmapped & honest).
9. Optional vs required missing association dependencies (never flattened into joins).
10. Preservation of valid formula & parameter propagation and honest local vs live ADT evidence_summary.

Strictly offline — zero live SAP calls and zero touches to ``backend/data/sap_cds.db``.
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
    AnalyticalModelPlanner,
    AssociationDependencyResolver,
    FieldMatchType,
    FormulaIR,
    FormulaRegistry,
    MultiCDSAdapter,
)
from src.services.requirement_intelligence.models import (
    MetadataVerificationStatus,
    RequiredFieldPayload,
    RequirementAnalysisResult,
    SemanticBlueprint,
    SemanticFieldCandidate,
)


def _billing_view(
    *,
    with_cost: bool = True,
    with_gross_only: bool = False,
    with_self_assoc: bool = False,
    self_assoc_card: str = "[0..1]",
    self_assoc_fk: bool = False,
    extra_assocs: list[CDSAssociationMetadata] | None = None,
    evidence_source: str = "LOCAL_SQLITE_DDL_SOURCE",
    params: list[dict[str, str]] | None = None,
) -> CDSViewMetadata:
    fields = [
        CDSFieldMetadata(name="BillingDocument", abap_type="CHAR", is_key=True),
        CDSFieldMetadata(name="BillingDocumentItem", abap_type="NUMC", is_key=True),
        CDSFieldMetadata(
            name="SoldToParty",
            alias="Customer",
            abap_type="CHAR",
            annotations=(
                {"ObjectModel.foreignKey.association": "_Customer"}
                if extra_assocs and any(a.name == "_Customer" for a in extra_assocs)
                else {}
            ),
        ),
        CDSFieldMetadata(name="BillingDocumentDate", alias="BillingDate", abap_type="DATS"),
        CDSFieldMetadata(
            name="TransactionCurrency",
            abap_type="CUKY",
            annotations={"Semantics.currencyCode": True},
        ),
    ]
    if self_assoc_fk:
        fields.append(
            CDSFieldMetadata(
                name="CancelledBillingDocumentItem",
                abap_type="NUMC",
                annotations={"ObjectModel.foreignKey.association": "_SelfItem"},
            )
        )
    if with_gross_only:
        fields.append(
            CDSFieldMetadata(
                name="GrossAmount",
                abap_type="CURR",
                annotations={"Semantics.amount.currencyCode": "TransactionCurrency"},
            )
        )
    else:
        fields.append(
            CDSFieldMetadata(
                name="NetAmount",
                abap_type="CURR",
                annotations={"Semantics.amount.currencyCode": "TransactionCurrency"},
            )
        )
    if with_cost:
        fields.append(
            CDSFieldMetadata(
                name="CostAmount",
                abap_type="CURR",
                annotations={"Semantics.amount.currencyCode": "TransactionCurrency"},
            )
        )

    assocs: list[CDSAssociationMetadata] = []
    if with_self_assoc:
        assocs.append(
            CDSAssociationMetadata(
                name="_SelfItem",
                target_entity="I_BILLINGDOCUMENTITEM",
                cardinality=self_assoc_card,
                on_condition="$projection.BillingDocument = _SelfItem.BillingDocument and $projection.BillingDocumentItem = _SelfItem.BillingDocumentItem",
            )
        )
    if extra_assocs:
        assocs.extend(extra_assocs)

    return CDSViewMetadata(
        view_name="I_BILLINGDOCUMENTITEM",
        description="Billing Document Item",
        layer=DomainCDSLayer.BASIC,
        source_tables=["VBRP"],
        parameters=params or [],
        fields=fields,
        associations=assocs,
        annotations=[CDSAnnotationMetadata(name="VDM.viewType", value="#BASIC")],
        evidence_source=evidence_source,
    )


def _req(
    fields: list[RequiredFieldPayload],
    calc_measures: list[SemanticFieldCandidate] | None = None,
    release: str = "2023",
) -> RequirementAnalysisResult:
    return RequirementAnalysisResult(
        status="completed",
        s4hana_release=release,
        domain="Sales",
        entities=["BillingDocument"],
        required_fields=fields,
        semantic_blueprint=SemanticBlueprint(calculated_measures=calc_measures or []),
    )


class TestSelfAndCircularAssociations:
    def test_genuine_self_association_is_retained_and_warned_not_blocked_as_cycle(self) -> None:
        req = _req([
            RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE"),
            RequiredFieldPayload(name="Customer", semantic_type="DIMENSION"),
        ])
        res = AnalyticalModelPlanner().plan(
            req,
            [_billing_view(with_self_assoc=True, self_assoc_card="[0..1]")],
            sap_release="2023",
        )

        assert res.association_closure.cycles == []
        assert not any("Circular association dependency" in b for b in res.blocking_reasons)
        assert len(res.association_closure.self_associations) == 1
        assert res.association_closure.self_associations[0]["association"] == "_SelfItem"
        self_resolved = [
            r for r in res.association_closure.resolved_associations if r.is_self_association
        ]
        assert len(self_resolved) == 1
        assert self_resolved[0].dependency_role == "SELF_ASSOCIATION"
        assert self_resolved[0].target_resolved is True
        assert any("Self-association '_SelfItem'" in w for w in res.association_closure.warnings)
        # Never flattened into an analytical self-join
        assert res.analytical_model is not None
        assert res.analytical_model.joins == []

    def test_to_many_self_association_used_as_fk_remains_blocked(self) -> None:
        req = _req([
            RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE"),
            RequiredFieldPayload(name="CancelledBillingDocumentItem", semantic_type="DIMENSION"),
        ])
        res = AnalyticalModelPlanner().plan(
            req,
            [_billing_view(with_self_assoc=True, self_assoc_card="[0..*]", self_assoc_fk=True)],
            sap_release="2023",
        )

        assert res.association_closure.cycles == []
        assert len(res.association_closure.unsafe_to_many) == 1
        assert any("to-many cardinality" in b for b in res.blocking_reasons)
        assert res.status == "REQUIRES_VALIDATION"

    def test_genuine_multi_view_cycle_still_detected_even_with_self_association(self) -> None:
        view_a = CDSViewMetadata(
            view_name="I_NODE_A",
            layer=DomainCDSLayer.BASIC,
            fields=[CDSFieldMetadata(name="KeyA", abap_type="CHAR", is_key=True)],
            associations=[
                CDSAssociationMetadata(
                    name="_SelfA",
                    target_entity="I_NODE_A",
                    cardinality="[0..1]",
                    on_condition="$projection.KeyA = _SelfA.KeyA",
                ),
                CDSAssociationMetadata(
                    name="_ToB",
                    target_entity="I_NODE_B",
                    cardinality="[0..1]",
                    on_condition="$projection.KeyA = _ToB.KeyB",
                ),
            ],
        )
        view_b = CDSViewMetadata(
            view_name="I_NODE_B",
            layer=DomainCDSLayer.BASIC,
            fields=[CDSFieldMetadata(name="KeyB", abap_type="CHAR", is_key=True)],
            associations=[
                CDSAssociationMetadata(
                    name="_ToA",
                    target_entity="I_NODE_A",
                    cardinality="[0..1]",
                    on_condition="$projection.KeyB = _ToA.KeyA",
                ),
            ],
        )
        bundle = MultiCDSAdapter.adapt(
            _req([RequiredFieldPayload(name="KeyA", semantic_type="DIMENSION")]),
            [view_a, view_b],
        )
        report = AssociationDependencyResolver.analyze(bundle.source_views)
        assert len(report.self_associations) == 1
        assert any(cyc == ["I_NODE_A", "I_NODE_B", "I_NODE_A"] for cyc in report.cycles)
        assert any("Circular association dependency detected: I_NODE_A -> I_NODE_B -> I_NODE_A" in b for b in report.blocking_errors)


class TestFormulaOperandResolution:
    def test_gross_margin_resolves_from_unambiguous_revenue_and_cost(self) -> None:
        req = _req(
            [
                RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE"),
                RequiredFieldPayload(name="CostAmount", semantic_type="MEASURE"),
                RequiredFieldPayload(name="Customer", semantic_type="DIMENSION"),
            ],
            calc_measures=[SemanticFieldCandidate(name="GrossMarginPct", semantic_type="MEASURE")],
        )
        res = AnalyticalModelPlanner().plan(req, [_billing_view(with_cost=True)], sap_release="2025")

        assert res.analytical_model is not None
        assert res.blocking_reasons == []
        kpi = next(f for f in res.analytical_model.consumption_query.kpi_formulas if f.alias == "GrossMarginPct")
        assert kpi.formula_id == "FORMULA_GROSS_MARGIN_PCT"
        assert kpi.numerator == "( NetAmount - CostAmount )"
        assert kpi.denominator == "NetAmount"
        assert kpi.numerator_is_currency is True
        assert kpi.denominator_is_currency is True

    def test_gross_margin_resolves_after_auto_derived_gross_profit(self) -> None:
        req = _req(
            [
                RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE"),
                RequiredFieldPayload(name="CostAmount", semantic_type="MEASURE"),
            ],
            calc_measures=[
                SemanticFieldCandidate(name="GrossMarginPct", semantic_type="MEASURE"),
                SemanticFieldCandidate(name="GrossProfitAmount", semantic_type="MEASURE"),
            ],
        )
        res = AnalyticalModelPlanner().plan(req, [_billing_view(with_cost=True)], sap_release="2025")

        assert res.analytical_model is not None
        assert res.blocking_reasons == []
        gp = next(f for f in res.analytical_model.formulas if f.alias == "GrossProfitAmount")
        assert gp.formula_id == "FORMULA_GROSS_PROFIT"
        assert gp.numerator == "NetAmount" and gp.denominator == "CostAmount"
        gm = next(f for f in res.analytical_model.consumption_query.kpi_formulas if f.alias == "GrossMarginPct")
        assert gm.numerator == "GrossProfitAmount"
        assert gm.denominator == "NetAmount"

    def test_gross_amount_not_assumed_as_revenue_without_evidence(self) -> None:
        req = _req(
            [
                RequiredFieldPayload(name="GrossAmount", semantic_type="MEASURE"),
                RequiredFieldPayload(name="CostAmount", semantic_type="MEASURE"),
                RequiredFieldPayload(name="Revenue", semantic_type="MEASURE"),
            ],
            calc_measures=[SemanticFieldCandidate(name="GrossMargin", semantic_type="MEASURE")],
        )
        res = AnalyticalModelPlanner().plan(
            req,
            [_billing_view(with_cost=True, with_gross_only=True)],
            sap_release="2023",
        )

        # Adapter must NOT map Revenue -> GrossAmount
        rev_map = next(m for m in res.adapter_bundle.field_mappings if m.requested_field == "Revenue")
        assert rev_map.match_type == FieldMatchType.UNRESOLVED

        # Planner must NOT compile GrossMargin using GrossAmount
        gm_chk = next(fc for fc in res.formula_checks if fc.alias == "GrossMargin")
        assert gm_chk.compatible is False
        assert any("Revenue" in mo for mo in gm_chk.missing_operands)
        assert gm_chk.candidate_operands.get("Revenue") == []
        assert res.status == "REQUIRES_VALIDATION"

    def test_gross_margin_missing_cost_reports_exact_candidates_and_missing_operand(self) -> None:
        req = _req(
            [RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE")],
            calc_measures=[SemanticFieldCandidate(name="GrossMargin", semantic_type="MEASURE")],
        )
        res = AnalyticalModelPlanner().plan(req, [_billing_view(with_cost=False)], sap_release="2023")

        gm_chk = next(fc for fc in res.formula_checks if fc.alias == "GrossMargin")
        assert gm_chk.compatible is False
        assert gm_chk.formula_id == "FORMULA_GROSS_MARGIN_PCT"
        assert gm_chk.candidate_operands["Revenue"] == ["I_BILLINGDOCUMENTITEM.NetAmount"]
        assert gm_chk.candidate_operands["Cost"] == []
        assert any("Cost" in m for m in gm_chk.missing_operands)
        assert res.status == "REQUIRES_VALIDATION"

    def test_revenue_to_cost_ratio_distinct_from_gross_margin(self) -> None:
        req = _req(
            [
                RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE"),
                RequiredFieldPayload(name="CostAmount", semantic_type="MEASURE"),
            ],
            calc_measures=[SemanticFieldCandidate(name="RevenueToCostRatio", semantic_type="MEASURE")],
        )
        res = AnalyticalModelPlanner().plan(req, [_billing_view(with_cost=True)], sap_release="2025")

        r2c = next(fc for fc in res.formula_checks if fc.alias == "RevenueToCostRatio")
        assert r2c.compatible is False
        assert r2c.formula_id == "FORMULA_REVENUE_TO_COST_RATIO"
        assert r2c.candidate_operands["Revenue"] == ["I_BILLINGDOCUMENTITEM.NetAmount"]
        assert r2c.candidate_operands["Cost"] == ["I_BILLINGDOCUMENTITEM.CostAmount"]
        assert res.analytical_model is not None
        assert res.analytical_model.consumption_query.kpi_formulas == []

    def test_yoy_growth_with_missing_prior_period_operands_and_params(self) -> None:
        req = _req(
            [
                RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE"),
                RequiredFieldPayload(name="BillingDate", semantic_type="DIMENSION"),
            ],
            calc_measures=[SemanticFieldCandidate(name="YoYGrowth", semantic_type="MEASURE")],
        )
        res = AnalyticalModelPlanner().plan(req, [_billing_view(with_cost=False)], sap_release="2023")

        yoy = next(fc for fc in res.formula_checks if fc.alias == "YoYGrowth")
        assert yoy.compatible is False
        assert yoy.formula_id == "FORMULA_YOY_GROWTH_PCT"
        assert set(yoy.missing_parameters) == {"P_CurrentYear", "P_PreviousYear"}
        assert any("PriorYearKPI" in m for m in yoy.missing_operands)
        assert any("CurrentPeriodKPI" in m for m in yoy.missing_operands)
        assert yoy.candidate_operands["BaseKPI"] == ["I_BILLINGDOCUMENTITEM.NetAmount"]
        assert yoy.candidate_operands["TimePeriod"] == ["I_BILLINGDOCUMENTITEM.BillingDate"]
        assert res.status == "REQUIRES_VALIDATION"

    def test_average_order_value_not_conflated_with_ordinary_average(self) -> None:
        reg = FormulaRegistry()
        assert reg.recommend_for_kpi("AverageOrderValue", release="2023") is None
        assert reg.recommend_for_kpi("Avg Order Value", release="2025") is None
        assert reg.recommend_for_kpi("AOV", release="2025") is None

        req = _req(
            [RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE")],
            calc_measures=[SemanticFieldCandidate(name="AverageOrderValue", semantic_type="MEASURE")],
        )
        res = AnalyticalModelPlanner().plan(req, [_billing_view(with_cost=False)], sap_release="2023")

        aov = next(fc for fc in res.formula_checks if fc.alias == "AverageOrderValue")
        assert aov.compatible is False
        assert aov.formula_id == "UNMAPPED_AOV"
        assert aov.candidate_operands["Revenue"] == ["I_BILLINGDOCUMENTITEM.NetAmount"]
        assert aov.candidate_operands["DistinctOrderCount"] == []
        assert any("DistinctOrderCount" in m for m in aov.missing_operands)
        assert any("FORMULA_AVERAGE" in e for e in aov.errors)
        assert res.status == "REQUIRES_VALIDATION"

    def test_unsupported_kpi_monitor_open_cleared_items_remains_unmapped(self) -> None:
        req = _req(
            [RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE")],
            calc_measures=[SemanticFieldCandidate(name="MonitorOpenClearedItems", semantic_type="MEASURE")],
        )
        res = AnalyticalModelPlanner().plan(req, [_billing_view(with_cost=False)], sap_release="2023")

        chk = next(fc for fc in res.formula_checks if fc.alias == "MonitorOpenClearedItems")
        assert chk.compatible is False
        assert chk.formula_id == "UNMAPPED"
        assert any("FORMULA_SNAPSHOT" in e for e in chk.errors)
        assert any("ClearingDate" in m for m in chk.missing_operands)
        assert res.status == "REQUIRES_VALIDATION"


class TestOptionalVsRequiredAssociationsAndEvidence:
    def test_optional_missing_assoc_warns_while_required_fk_or_req_target_blocks(self) -> None:
        opt_assoc = CDSAssociationMetadata(
            name="_OptionalPlant",
            target_entity="I_PLANT",
            cardinality="[0..1]",
            on_condition="$projection.Plant = _OptionalPlant.Plant",
        )
        fk_assoc = CDSAssociationMetadata(
            name="_Customer",
            target_entity="I_CUSTOMER",
            cardinality="[0..1]",
            on_condition="$projection.Customer = _Customer.Customer",
        )
        req_hint_assoc = CDSAssociationMetadata(
            name="_CompanyCode",
            target_entity="I_COMPANYCODE",
            cardinality="[0..1]",
            on_condition="$projection.CompanyCode = _CompanyCode.CompanyCode",
        )

        req = _req([
            RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE"),
            RequiredFieldPayload(name="Customer", semantic_type="DIMENSION"),
            RequiredFieldPayload(
                name="CompanyCodeName",
                semantic_type="DIMENSION",
                verified_cds_view="I_COMPANYCODE",
            ),
        ])
        res = AnalyticalModelPlanner().plan(
            req,
            [_billing_view(extra_assocs=[opt_assoc, fk_assoc, req_hint_assoc])],
            sap_release="2023",
        )

        opt_targets = {m["target_view"] for m in res.association_closure.optional_missing_targets}
        req_targets = {m["target_view"] for m in res.association_closure.required_missing_targets}

        assert opt_targets == {"I_PLANT"}
        assert req_targets == {"I_CUSTOMER", "I_COMPANYCODE"}
        assert any("[OPTIONAL]" in w and "I_PLANT" in w for w in res.association_closure.warnings)
        assert not any("I_PLANT" in b for b in res.association_closure.blocking_errors)
        assert any("[REQUIRED]" in b and "I_CUSTOMER" in b for b in res.association_closure.blocking_errors)
        assert any("[REQUIRED]" in b and "I_COMPANYCODE" in b for b in res.association_closure.blocking_errors)

    def test_valid_parameter_propagation_and_honest_evidence_summary(self) -> None:
        # Local DDL metadata must NEVER claim live ADT verification
        req = _req([
            RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE"),
            RequiredFieldPayload(name="CostAmount", semantic_type="MEASURE"),
        ])
        local_res = AnalyticalModelPlanner().plan(
            req,
            [
                _billing_view(
                    with_cost=True,
                    evidence_source="LOCAL_SQLITE_DDL_SOURCE",
                    params=[{"name": "P_DisplayCurrency", "data_type": "vdm_v_display_currency"}],
                )
            ],
            sap_release="2025",
            extra_formulas=[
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
            ],
        )
        assert local_res.parameter_errors == []
        assert local_res.analytical_model is not None
        assert local_res.analytical_model.source_views[0].parameter_types == {
            "P_DisplayCurrency": "vdm_v_display_currency"
        }
        assert local_res.evidence_summary["all_live_adt_verified"] is False
        assert local_res.evidence_summary["uses_local_metadata"] is True
        assert local_res.evidence_summary["source_views"][0]["verification_status"] == MetadataVerificationStatus.VERIFIED_IN_CATALOG.value

        # Live ADT evidence source reports live_adt_verified=True honestly
        adt_res = AnalyticalModelPlanner().plan(
            req,
            [_billing_view(with_cost=True, evidence_source="SAP_ADT_DDL_SOURCE")],
            sap_release="2025",
        )
        assert adt_res.evidence_summary["all_live_adt_verified"] is True
        assert adt_res.evidence_summary["uses_local_metadata"] is False
        assert adt_res.evidence_summary["source_views"][0]["verification_status"] == MetadataVerificationStatus.VERIFIED_IN_ADT.value
