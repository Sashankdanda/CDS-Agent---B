"""Comprehensive offline unit tests for Slice 3B: Analytical Model Planner & Multi-CDS Adapter.

Covers all 20 required test areas and all 8 multi-CDS scenarios strictly offline
using in-memory ``CDSViewMetadata`` and ``RequirementAnalysisResult`` fixtures.
Zero live SAP ADT calls and zero reads/writes against ``sap_cds.db``.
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
    AnalyticalFieldClassifier,
    AnalyticalModelPlanner,
    AssociationDependencyResolver,
    ClassifiedFieldRole,
    FieldMatchType,
    FormulaIR,
    GrainValidator,
    MultiCDSAdapter,
    PlanApprovalError,
    PlanApprovalService,
    RelationshipDiscoveryService,
    RelationshipType,
)
from src.services.requirement_intelligence.models import (
    DiscoveryFieldType,
    MetadataVerificationStatus,
    RequiredFieldPayload,
    RequirementAnalysisResult,
    SemanticBlueprint,
    SemanticFieldCandidate,
)


# ==============================================================================
# Reusable Offline Fixtures (Zero SAP / Zero DB)
# ==============================================================================


def _billing_item_view() -> CDSViewMetadata:
    return CDSViewMetadata(
        view_name="I_BILLINGDOCUMENTITEM",
        description="Billing Document Item",
        layer=DomainCDSLayer.BASIC,
        source_tables=["VBRP"],
        fields=[
            CDSFieldMetadata(name="BillingDocument", abap_type="CHAR", is_key=True),
            CDSFieldMetadata(name="BillingDocumentItem", abap_type="NUMC", is_key=True),
            CDSFieldMetadata(
                name="SoldToParty",
                alias="Customer",
                abap_type="CHAR",
                annotations={"ObjectModel.foreignKey.association": "_Customer"},
            ),
            CDSFieldMetadata(
                name="Material",
                abap_type="CHAR",
                annotations={"ObjectModel.foreignKey.association": "_Product"},
            ),
            CDSFieldMetadata(name="BillingDocumentDate", alias="BillingDate", abap_type="DATS"),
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
        ],
        associations=[
            CDSAssociationMetadata(
                name="_Customer",
                target_entity="I_CUSTOMER",
                cardinality="[0..1]",
                on_condition="$projection.Customer = _Customer.Customer",
            ),
            CDSAssociationMetadata(
                name="_Product",
                target_entity="I_PRODUCT",
                cardinality="[0..1]",
                on_condition="$projection.Material = _Product.Material",
            ),
        ],
        annotations=[
            CDSAnnotationMetadata(name="VDM.viewType", value="#BASIC"),
        ],
        evidence_source="LOCAL_TEST_CATALOG",
    )


def _customer_master_view(*, with_text_assoc: bool = False) -> CDSViewMetadata:
    assocs = []
    if with_text_assoc:
        assocs.append(
            CDSAssociationMetadata(
                name="_Text",
                target_entity="I_CUSTOMERTEXT",
                cardinality="[0..*]",
                on_condition="$projection.Customer = _Text.Customer",
            )
        )
    return CDSViewMetadata(
        view_name="I_CUSTOMER",
        description="Customer Master",
        layer=DomainCDSLayer.BASIC,
        source_tables=["KNA1"],
        fields=[
            CDSFieldMetadata(name="Customer", abap_type="CHAR", is_key=True),
            CDSFieldMetadata(name="CustomerName", abap_type="CHAR"),
            CDSFieldMetadata(name="Country", abap_type="CHAR"),
        ],
        associations=assocs,
        annotations=[
            CDSAnnotationMetadata(name="Analytics.dataCategory", value="#DIMENSION"),
        ],
        evidence_source="LOCAL_TEST_CATALOG",
    )


def _product_master_view() -> CDSViewMetadata:
    return CDSViewMetadata(
        view_name="I_PRODUCT",
        description="Product Master",
        layer=DomainCDSLayer.BASIC,
        source_tables=["MARA"],
        fields=[
            CDSFieldMetadata(name="Material", abap_type="CHAR", is_key=True),
            CDSFieldMetadata(name="ProductGroup", abap_type="CHAR"),
        ],
        annotations=[
            CDSAnnotationMetadata(name="Analytics.dataCategory", value="#DIMENSION"),
        ],
        evidence_source="LOCAL_TEST_CATALOG",
    )


def _customer_text_view() -> CDSViewMetadata:
    return CDSViewMetadata(
        view_name="I_CUSTOMERTEXT",
        description="Customer Text",
        layer=DomainCDSLayer.BASIC,
        fields=[
            CDSFieldMetadata(
                name="Language",
                abap_type="LANG",
                is_key=True,
                annotations={"Semantics.language": True},
            ),
            CDSFieldMetadata(name="Customer", abap_type="CHAR", is_key=True),
            CDSFieldMetadata(
                name="CustomerName",
                abap_type="CHAR",
                annotations={"Semantics.text": True},
            ),
        ],
        annotations=[
            CDSAnnotationMetadata(name="ObjectModel.dataCategory", value="#TEXT"),
        ],
        evidence_source="LOCAL_TEST_CATALOG",
    )


def _base_requirement(fields: list[RequiredFieldPayload], *, release: str = "2023") -> RequirementAnalysisResult:
    return RequirementAnalysisResult(
        status="completed",
        s4hana_release=release,
        domain="Sales",
        entities=["BillingDocument", "Customer"],
        required_fields=fields,
    )


# ==============================================================================
# 1–5: Adapter Tests (Single, Multi, Exact, Semantic, Unresolved)
# ==============================================================================


class TestMultiCDSAdapter:
    def test_exact_semantic_and_unresolved_field_matching(self):
        req = _base_requirement([
            RequiredFieldPayload(
                name="NetAmount",
                semantic_type="MEASURE",
                source_requirement_id="REQ-1",
            ),
            RequiredFieldPayload(
                name="Revenue",
                semantic_type="MEASURE",
                source_requirement_id="REQ-1",
            ),
            RequiredFieldPayload(
                name="NonExistentMetricXYZ",
                semantic_type="MEASURE",
                source_requirement_id="REQ-1",
            ),
        ])
        bundle = MultiCDSAdapter.adapt(
            req,
            [_billing_item_view()],
            discovery_scores={"I_BILLINGDOCUMENTITEM": 95.0},
            discovery_evidence={"I_BILLINGDOCUMENTITEM": ["Exact field match"]},
        )

        by_req = {m.requested_field: m for m in bundle.field_mappings}
        # Exact technical match preserves verified status
        assert by_req["NetAmount"].match_type == FieldMatchType.EXACT_METADATA_MATCH
        assert by_req["NetAmount"].cds_field_name == "NetAmount"
        assert by_req["NetAmount"].verification_status == MetadataVerificationStatus.VERIFIED_IN_CATALOG
        assert by_req["NetAmount"].currency_reference == "TransactionCurrency"
        assert by_req["NetAmount"].source_requirement_id == "REQ-1"

        # Semantic match NEVER promoted to EXACT_METADATA_MATCH or VERIFIED
        assert by_req["Revenue"].match_type == FieldMatchType.SEMANTIC_CONCEPT_MATCH
        assert by_req["Revenue"].verification_status == MetadataVerificationStatus.REQUIRES_VALIDATION
        assert by_req["Revenue"].cds_field_name == "NetAmount"

        # Unresolved field retained explicitly
        assert by_req["NonExistentMetricXYZ"].match_type == FieldMatchType.UNRESOLVED
        assert by_req["NonExistentMetricXYZ"].verification_status == MetadataVerificationStatus.NOT_FOUND
        assert len(bundle.unresolved_fields) == 1
        assert bundle.source_views[0].discovery_score == 95.0
        assert bundle.source_views[0].discovery_evidence == ["Exact field match"]

    def test_prefers_higher_discovery_score_and_tracks_alternatives(self):
        view_a = _customer_master_view()
        view_b = _billing_item_view()
        req = _base_requirement([RequiredFieldPayload(name="Customer", semantic_type="DIMENSION")])
        bundle = MultiCDSAdapter.adapt(
            req,
            [view_a, view_b],
            discovery_scores={"I_BILLINGDOCUMENTITEM": 92.0, "I_CUSTOMER": 60.0},
        )
        m = bundle.field_mappings[0]
        assert m.cds_view_name == "I_BILLINGDOCUMENTITEM"
        assert len(m.alternatives) == 1
        assert m.alternatives[0]["cds_view"] == "I_CUSTOMER"


# ==============================================================================
# 6–7: Field Classification & Currency/Unit Preservation
# ==============================================================================


class TestFieldClassifier:
    def test_classifies_keys_dates_currencies_units_measures_and_text(self):
        view = _billing_item_view()
        by_name = {f.alias or f.name: f for f in view.fields}
        assert AnalyticalFieldClassifier.classify(by_name["BillingDocument"]).role == ClassifiedFieldRole.KEY
        assert AnalyticalFieldClassifier.classify(by_name["BillingDate"]).role == ClassifiedFieldRole.DATE
        assert AnalyticalFieldClassifier.classify(by_name["TransactionCurrency"]).role == ClassifiedFieldRole.CURRENCY
        assert AnalyticalFieldClassifier.classify(by_name["BillingQuantityUnit"]).role == ClassifiedFieldRole.UNIT

        net = AnalyticalFieldClassifier.classify(by_name["NetAmount"])
        assert net.role == ClassifiedFieldRole.MEASURE
        assert net.aggregation_default == "#SUM"
        assert net.currency_reference == "TransactionCurrency"

        qty = AnalyticalFieldClassifier.classify(by_name["BillingQuantity"])
        assert qty.role == ClassifiedFieldRole.MEASURE
        assert qty.aggregation_default == "#SUM"
        assert qty.quantity_reference == "BillingQuantityUnit"

        text_view = _customer_text_view()
        txt_fld = next(f for f in text_view.fields if f.name == "CustomerName")
        assert AnalyticalFieldClassifier.classify(txt_fld).role == ClassifiedFieldRole.TEXT

    def test_safeguards_ratios_unknown_types_and_conflicts(self):
        # Ratio / Margin / Price NEVER get #SUM
        ratio = AnalyticalFieldClassifier.classify(field_name="GrossMarginPct", abap_type="DEC")
        assert ratio.role == ClassifiedFieldRole.MEASURE
        assert ratio.aggregation_default == "#NONE"

        price = AnalyticalFieldClassifier.classify(field_name="UnitPrice", abap_type="CURR")
        assert price.aggregation_default == "#NONE"

        # Name containing "Amount" with UNKNOWN type MUST NOT be assumed MEASURE
        ambiguous = AnalyticalFieldClassifier.classify(field_name="MysteryAmount", abap_type="UNKNOWN")
        assert ambiguous.role == ClassifiedFieldRole.UNRESOLVED
        assert ambiguous.requires_validation is True

        # Date requested as MEASURE -> UNRESOLVED conflict
        date_conflict = AnalyticalFieldClassifier.classify(
            field_name="PostingDate",
            abap_type="DATS",
            requirement_semantic_type="MEASURE",
        )
        assert date_conflict.role == ClassifiedFieldRole.UNRESOLVED
        assert len(date_conflict.conflicts) >= 1

        # Key carrying #SUM -> UNRESOLVED conflict
        key_conflict = AnalyticalFieldClassifier.classify(
            field_name="DocumentNumber",
            abap_type="CHAR",
            is_key=True,
            annotations={"Aggregation.default": "#SUM"},
        )
        assert key_conflict.role == ClassifiedFieldRole.UNRESOLVED
        assert len(key_conflict.conflicts) >= 1


# ==============================================================================
# 8–14: Relationships, Association Closure, Grain & Multi-CDS Scenarios 1–8
# ==============================================================================


class TestRelationshipsClosureAndScenarios:
    def test_scenario_1_single_transactional_cds_view(self):
        req = _base_requirement([
            RequiredFieldPayload(name="Customer", semantic_type="DIMENSION"),
            RequiredFieldPayload(name="BillingDate", semantic_type="DIMENSION"),
            RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE"),
            RequiredFieldPayload(name="BillingQuantity", semantic_type="MEASURE"),
        ])
        planner = AnalyticalModelPlanner()
        res = planner.plan(req, [_billing_item_view()], sap_release="2023")
        assert res.analytical_model is not None
        assert res.model_validation is not None and res.model_validation.valid is True
        assert res.grain_report.integration_strategy == "SINGLE_SOURCE"
        # Currency & unit reference fields auto-preserved
        assert {c.field_name for c in res.analytical_model.currency_references} == {"TransactionCurrency"}
        assert {u.field_name for u in res.analytical_model.quantity_references} == {"BillingQuantityUnit"}
        assert res.plan_hash is not None and len(res.plan_hash) == 64

    def test_scenario_2_transactional_with_customer_and_product_master(self):
        req = _base_requirement([
            RequiredFieldPayload(name="Customer", semantic_type="DIMENSION"),
            RequiredFieldPayload(name="CustomerName", semantic_type="DIMENSION"),
            RequiredFieldPayload(name="Material", semantic_type="DIMENSION"),
            RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE"),
        ])
        res = AnalyticalModelPlanner().plan(
            req,
            [_billing_item_view(), _customer_master_view(), _product_master_view()],
            sap_release="2025",
        )
        assert res.analytical_model is not None
        assert res.model_validation is not None and res.model_validation.valid is True
        assert res.grain_report.integration_strategy == "JOIN_STAR"
        assoc_names = {a.name for a in res.analytical_model.associations}
        assert "_Customer" in assoc_names and "_Product" in assoc_names
        assert res.analytical_model.sap_release == "2025"

    def test_scenario_3_text_and_language_dependent_association(self):
        req = _base_requirement([
            RequiredFieldPayload(name="Customer", semantic_type="DIMENSION"),
            RequiredFieldPayload(name="CustomerName", semantic_type="DIMENSION"),
            RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE"),
        ])
        res = AnalyticalModelPlanner().plan(
            req,
            [_billing_item_view(), _customer_master_view(with_text_assoc=True), _customer_text_view()],
            sap_release="2023",
        )
        # To-many _Text association must be flagged, not flattened into a join
        assert any(r.is_to_many and r.target_view == "I_CUSTOMERTEXT" for r in res.relationship_report.relationships)
        assert any(r.language_filter is not None for r in res.relationship_report.relationships)
        assert all(j.target_cds_view != "I_CUSTOMERTEXT" for j in res.analytical_model.joins)
        assert any(a.name == "_Text" and a.target_cds_view == "I_CUSTOMERTEXT" for a in res.analytical_model.associations)
        assert res.status == "REQUIRES_VALIDATION"

    def test_language_dependent_text_without_association_not_flattened_to_join(self):
        # Even without an explicit _Text association, a language-dependent text view
        # must NOT be auto-flattened into an analytical JOIN with invented 0..1 cardinality.
        req = _base_requirement([
            RequiredFieldPayload(name="Customer", semantic_type="DIMENSION"),
            RequiredFieldPayload(name="CustomerName", semantic_type="DIMENSION"),
            RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE"),
        ])
        res = AnalyticalModelPlanner().plan(
            req,
            [_billing_item_view(), _customer_text_view()],
            sap_release="2023",
        )
        text_rels = [r for r in res.relationship_report.relationships if r.target_view == "I_CUSTOMERTEXT"]
        assert len(text_rels) == 1
        assert text_rels[0].relationship_type == RelationshipType.ASSOCIATION
        assert text_rels[0].is_to_many is True
        assert text_rels[0].cardinality == "UNKNOWN"
        assert text_rels[0].language_filter is not None
        assert "$session.system_language" in text_rels[0].language_filter
        assert text_rels[0].status == "REQUIRES_VALIDATION"
        assert all(j.target_cds_view != "I_CUSTOMERTEXT" for j in res.analytical_model.joins)
        assert res.status == "REQUIRES_VALIDATION"

    def test_scenario_4_multiple_transactional_views_compatible_grain(self):
        fact_a = CDSViewMetadata(
            view_name="I_FACT_ACTUAL",
            layer=DomainCDSLayer.BASIC,
            fields=[
                CDSFieldMetadata(name="CompanyCode", abap_type="CHAR", is_key=True),
                CDSFieldMetadata(name="FiscalPeriod", abap_type="NUMC", is_key=True),
                CDSFieldMetadata(name="Currency", abap_type="CUKY", annotations={"Semantics.currencyCode": True}),
                CDSFieldMetadata(name="ActualAmount", abap_type="CURR", annotations={"Semantics.amount.currencyCode": "Currency"}),
            ],
        )
        fact_b = CDSViewMetadata(
            view_name="I_FACT_COST",
            layer=DomainCDSLayer.BASIC,
            fields=[
                CDSFieldMetadata(name="CompanyCode", abap_type="CHAR", is_key=True),
                CDSFieldMetadata(name="FiscalPeriod", abap_type="NUMC", is_key=True),
                CDSFieldMetadata(name="Currency", abap_type="CUKY", annotations={"Semantics.currencyCode": True}),
                CDSFieldMetadata(name="CostAmount", abap_type="CURR", annotations={"Semantics.amount.currencyCode": "Currency"}),
            ],
        )
        req = _base_requirement([
            RequiredFieldPayload(name="ActualAmount", semantic_type="MEASURE"),
            RequiredFieldPayload(name="CostAmount", semantic_type="MEASURE"),
        ])
        res = AnalyticalModelPlanner().plan(req, [fact_a, fact_b], sap_release="2023")
        assert any(
            r.relationship_type == RelationshipType.JOIN and len(r.source_fields) == 2
            for r in res.relationship_report.relationships
        )
        # Live uniqueness not verified, so requires validation
        assert res.grain_report.data_uniqueness_verified is False
        assert res.status == "REQUIRES_VALIDATION"

    def test_scenario_5_different_fact_grains_refuses_join_and_assesses_union(self):
        mard_like = CDSViewMetadata(
            view_name="I_STOCK_BY_SLOC",
            layer=DomainCDSLayer.BASIC,
            fields=[
                CDSFieldMetadata(name="Material", abap_type="CHAR", is_key=True),
                CDSFieldMetadata(name="Plant", abap_type="CHAR", is_key=True),
                CDSFieldMetadata(name="StorageLocation", abap_type="CHAR", is_key=True),
                CDSFieldMetadata(name="BaseUnit", abap_type="UNIT", annotations={"Semantics.unitOfMeasure": True}),
                CDSFieldMetadata(name="StockQty", abap_type="QUAN", annotations={"Semantics.quantity.unitOfMeasure": "BaseUnit"}),
            ],
        )
        mbew_like = CDSViewMetadata(
            view_name="I_STOCK_VALUATION",
            layer=DomainCDSLayer.BASIC,
            fields=[
                CDSFieldMetadata(name="Material", abap_type="CHAR", is_key=True),
                CDSFieldMetadata(name="ValuationArea", abap_type="CHAR", is_key=True),
                CDSFieldMetadata(name="Currency", abap_type="CUKY", annotations={"Semantics.currencyCode": True}),
                CDSFieldMetadata(name="StockValue", abap_type="CURR", annotations={"Semantics.amount.currencyCode": "Currency"}),
            ],
        )
        req = _base_requirement([
            RequiredFieldPayload(name="StockQty", semantic_type="MEASURE"),
            RequiredFieldPayload(name="StockValue", semantic_type="MEASURE"),
        ])
        res = AnalyticalModelPlanner().plan(req, [mard_like, mbew_like], sap_release="2025")
        assert res.analytical_model is not None
        assert res.grain_report.integration_strategy == "UNION_CANDIDATE"
        assert res.grain_report.union_assessment is not None
        assert res.grain_report.union_assessment["eligible"] is True
        assert "MATERIAL" in res.grain_report.union_assessment["shared_dimensions"]
        assert any(f["risk_type"] == "MULTI_FACT_DIFFERENT_GRAINS" for f in res.grain_report.fanout_risks)
        assert res.analytical_model.joins == []
        assert res.status == "REQUIRES_VALIDATION"

    def test_scenario_6_incomplete_relationship_evidence_does_not_fabricate_join(self):
        v1 = CDSViewMetadata(
            view_name="I_VIEW_ALPHA",
            layer=DomainCDSLayer.BASIC,
            fields=[
                CDSFieldMetadata(name="DocA", abap_type="CHAR", is_key=True),
                CDSFieldMetadata(name="SharedText", abap_type="CHAR"),
            ],
        )
        v2 = CDSViewMetadata(
            view_name="I_VIEW_BETA",
            layer=DomainCDSLayer.BASIC,
            fields=[
                CDSFieldMetadata(name="DocB", abap_type="CHAR", is_key=True),
                CDSFieldMetadata(name="SharedText", abap_type="CHAR"),
            ],
        )
        req = _base_requirement([RequiredFieldPayload(name="SharedText", semantic_type="DIMENSION")])
        res = AnalyticalModelPlanner().plan(req, [v1, v2], sap_release="2023")
        assert res.relationship_report.relationships == []
        assert set(res.relationship_report.disconnected_views) == {"I_VIEW_ALPHA", "I_VIEW_BETA"}
        assert res.analytical_model.joins == []
        assert res.status == "REQUIRES_VALIDATION"

    def test_scenario_7_circular_association_detection_and_unsafe_to_many(self):
        v_a = CDSViewMetadata(
            view_name="I_CYCLE_A",
            layer=DomainCDSLayer.BASIC,
            fields=[
                CDSFieldMetadata(
                    name="KeyA",
                    abap_type="CHAR",
                    is_key=True,
                    annotations={"ObjectModel.foreignKey.association": "_ToB"},
                ),
            ],
            associations=[
                CDSAssociationMetadata(
                    name="_ToB",
                    target_entity="I_CYCLE_B",
                    cardinality="[0..*]",
                    on_condition="$projection.KeyA = _ToB.KeyB",
                ),
            ],
        )
        v_b = CDSViewMetadata(
            view_name="I_CYCLE_B",
            layer=DomainCDSLayer.BASIC,
            fields=[CDSFieldMetadata(name="KeyB", abap_type="CHAR", is_key=True)],
            associations=[
                CDSAssociationMetadata(
                    name="_ToA",
                    target_entity="I_CYCLE_A",
                    cardinality="[0..1]",
                    on_condition="$projection.KeyB = _ToA.KeyA",
                ),
            ],
        )
        req = _base_requirement([RequiredFieldPayload(name="KeyA", semantic_type="DIMENSION")])
        res = AnalyticalModelPlanner().plan(req, [v_a, v_b], sap_release="2023")
        assert len(res.association_closure.cycles) >= 1
        assert len(res.association_closure.unsafe_to_many) >= 1
        assert any("Circular association dependency" in e for e in res.blocking_reasons)
        assert any("to-many" in e for e in res.blocking_reasons)
        assert res.status == "REQUIRES_VALIDATION"

    def test_scenario_8_unmapped_requested_field_retained_as_unresolved(self):
        req = _base_requirement([
            RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE"),
            RequiredFieldPayload(name="CarbonFootprintScore", semantic_type="MEASURE"),
        ])
        res = AnalyticalModelPlanner().plan(req, [_billing_item_view()], sap_release="2023")
        assert any(u.requested_field == "CarbonFootprintScore" for u in res.unresolved_fields)
        assert res.status == "REQUIRES_VALIDATION"

    def test_composite_key_join_and_missing_assoc_target(self):
        item_v = CDSViewMetadata(
            view_name="I_ORDER_ITEM",
            layer=DomainCDSLayer.BASIC,
            fields=[
                CDSFieldMetadata(name="SalesOrder", abap_type="CHAR", is_key=True),
                CDSFieldMetadata(name="SalesOrderItem", abap_type="NUMC", is_key=True),
                CDSFieldMetadata(name="Plant", abap_type="CHAR"),
                CDSFieldMetadata(name="StorageLocation", abap_type="CHAR"),
                CDSFieldMetadata(name="Curr", abap_type="CUKY", annotations={"Semantics.currencyCode": True}),
                CDSFieldMetadata(name="NetAmount", abap_type="CURR", annotations={"Semantics.amount.currencyCode": "Curr"}),
            ],
            associations=[
                CDSAssociationMetadata(
                    name="_Missing",
                    target_entity="I_NONEXISTENT_VIEW",
                    cardinality="[0..1]",
                    on_condition="$projection.Plant = _Missing.Plant",
                )
            ],
        )
        sloc_dim = CDSViewMetadata(
            view_name="I_STORAGE_LOC",
            layer=DomainCDSLayer.BASIC,
            fields=[
                CDSFieldMetadata(name="Plant", abap_type="CHAR", is_key=True),
                CDSFieldMetadata(name="StorageLocation", abap_type="CHAR", is_key=True),
                CDSFieldMetadata(name="SlocName", abap_type="CHAR"),
            ],
        )
        req = _base_requirement([
            RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE"),
            RequiredFieldPayload(name="SlocName", semantic_type="DIMENSION"),
        ])
        res = AnalyticalModelPlanner().plan(req, [item_v, sloc_dim], sap_release="2023")
        assert any(
            r.relationship_type == RelationshipType.JOIN
            and set(r.target_fields) == {"Plant", "StorageLocation"}
            and r.status == "VERIFIED_METADATA"
            for r in res.relationship_report.relationships
        )
        assert any(mt["target_view"] == "I_NONEXISTENT_VIEW" for mt in res.association_closure.missing_targets)


# ==============================================================================
# 15–20: Formula Compatibility, SHA-256 Plan Approval & Release Support
# ==============================================================================


class TestFormulasApprovalAndReleases:
    @pytest.mark.parametrize("release", ["2023", "2025"])
    def test_formula_compatibility_and_release_support(self, release: str):
        req = _base_requirement(
            [
                RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE"),
                RequiredFieldPayload(name="BillingQuantity", semantic_type="MEASURE"),
            ],
            release=release,
        )
        asp = FormulaIR(
            formula_id="FORMULA_AVG_SELLING_PRICE",
            alias="AvgSellingPrice",
            operation="RATIO",
            numerator="NetAmount",
            denominator="BillingQuantity",
            calculation_phase="POST_AGGREGATION",
            result_semantics="QUANTITY",
            numerator_is_currency=True,
        )
        res = AnalyticalModelPlanner().plan(
            req,
            [_billing_item_view()],
            sap_release=release,
            extra_formulas=[asp],
        )
        assert res.analytical_model is not None
        assert res.analytical_model.sap_release == release
        assert len(res.formula_checks) == 1
        assert res.formula_checks[0].compatible is True
        assert res.formula_checks[0].strategy == "MODERN_ANALYTICAL_PROJECTION"
        assert res.analytical_model.consumption_query is not None
        assert len(res.analytical_model.consumption_query.kpi_formulas) == 1

    def test_unsupported_release_blocks_planning(self):
        req = _base_requirement([RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE")], release="2020")
        res = AnalyticalModelPlanner().plan(req, [_billing_item_view()], sap_release="2020")
        assert res.status == "BLOCKED"
        assert res.analytical_model is None
        assert any("Unsupported SAP S/4HANA release" in b for b in res.blocking_reasons)

    def test_deterministic_sha256_hash_approval_and_invalidation(self):
        req = _base_requirement([
            RequiredFieldPayload(name="Customer", semantic_type="DIMENSION"),
            RequiredFieldPayload(name="NetAmount", semantic_type="MEASURE"),
        ])
        res1 = AnalyticalModelPlanner().plan(req, [_billing_item_view()], sap_release="2023")
        res2 = AnalyticalModelPlanner().plan(req, [_billing_item_view()], sap_release="2023")

        assert res1.analytical_model is not None and res2.analytical_model is not None
        # Different plan_id / timestamps MUST NOT change canonical hash
        assert res1.plan_id != res2.plan_id
        assert res1.plan_hash == res2.plan_hash

        # Valid approval succeeds
        approval = PlanApprovalService.approve_plan(
            res1.analytical_model,
            approved_by="architect.user",
            expected_hash=res1.plan_hash or "",
            model_version=1,
        )
        assert approval.status == "APPROVED"
        assert PlanApprovalService.verify_approval(approval, res1.analytical_model, model_version=1) is True

        # Modifying ANY material field invalidates prior hash & rejects stale approval
        modified = res1.analytical_model.model_copy(deep=True)
        modified.sap_release = "2025"
        modified_hash = PlanApprovalService.compute_model_hash(modified, model_version=1)
        assert modified_hash != res1.plan_hash
        assert PlanApprovalService.verify_approval(approval, modified, model_version=1) is False

        invalidated = PlanApprovalService.invalidate_if_modified(approval, modified, model_version=1)
        assert invalidated.status == "INVALIDATED"

        with pytest.raises(PlanApprovalError, match="Stale or mismatched plan hash"):
            PlanApprovalService.approve_plan(
                modified,
                approved_by="architect.user",
                expected_hash=res1.plan_hash or "",
                model_version=1,
            )

        # Version bump also invalidates approval
        assert PlanApprovalService.verify_approval(approval, res1.analytical_model, model_version=2) is False
