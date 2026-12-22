"""Reusable business formula definitions and release-aware lookup registry.

Selectively adapted from ``cds-code-agent/backend/app/knowledge/formulas_registry.py``.
Preserves all 40 formula definitions (34+ analytical families) with zero S3D or
external-repo dependencies.
"""

from __future__ import annotations

import re
from typing import List, Optional

from src.services.analytical_cds_generation.models import (
    CDSLayer,
    FormulaDefinition,
    SUPPORTED_RELEASES,
    VerificationStatus,
)


def _f(
    fid: str,
    name: str,
    defn: str,
    inputs: List[str],
    result_type: str,
    layer: CDSLayer,
    stage: str,
    agg: str,
    syntax: str,
    *,
    sem: str = "Dimensionless / compatible with operands",
    params: Optional[List[str]] = None,
    zero_div: str = "Guard divisor != 0",
    nulls: str = "Handle NULL safely without untyped zero",
    errors: Optional[List[str]] = None,
    releases: Optional[List[str]] = None,
) -> FormulaDefinition:
    return FormulaDefinition(
        formula_id=fid,
        name=name,
        business_definition=defn,
        required_inputs=inputs,
        result_type=result_type,
        currency_or_unit_semantics=sem,
        required_parameters=params or [],
        applicable_layer=layer,
        calculation_grain="Post-aggregation analytical query" if stage == "POST_AGGREGATION_CONSUMPTION" else "Row/item grain",
        calculation_stage=stage,
        aggregation_behavior=agg,
        zero_denominator_policy=zero_div,
        null_handling=nulls,
        supported_syntax=syntax,
        known_errors=errors or [],
        verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
        supported_releases=releases or list(SUPPORTED_RELEASES),
    )


def get_formula_definitions() -> List[FormulaDefinition]:
    """Return all 40 analytical formula definitions (34+ KPI/measure families)."""
    return [
        # Core 7
        FormulaDefinition(
            formula_id="FORMULA_GROSS_PROFIT",
            name="Gross Profit",
            business_definition="Net Revenue minus Cost Amount at compatible currency and grain.",
            required_inputs=["Revenue", "Cost"],
            input_data_types={"Revenue": ["CURR", "DEC", "DECFLOAT34"], "Cost": ["CURR", "DEC", "DECFLOAT34"]},
            result_type="CURR",
            currency_or_unit_semantics="Must bind to compatible CurrencyCode via @Semantics.amount.currencyCode.",
            applicable_layer=CDSLayer.CUBE,
            calculation_grain="Row-level / item grain of Cube",
            calculation_stage="ROW_LEVEL_CUBE",
            aggregation_behavior="ADDITIVE (#SUM) when both operands share identical currency",
            zero_denominator_policy="N/A",
            null_handling="Use coalesce(operand, cast(0 as abap.curr(15,2))) only if verified compatible.",
            supported_syntax="(<RevenueExpr> - <CostExpr>) as GrossProfitAmount",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
        ),
        FormulaDefinition(
            formula_id="FORMULA_GROSS_MARGIN_PCT",
            name="Gross Margin Percentage",
            business_definition="Aggregated Gross Profit / Aggregated Revenue * 100 (equivalently (Revenue - Cost) / Revenue * 100).",
            required_inputs=["GrossProfit", "Revenue"],
            result_type="DECFLOAT34",
            currency_or_unit_semantics="Dimensionless percentage; never bind to unverified PERCENTAGEUNIT.",
            applicable_layer=CDSLayer.CONSUMPTION,
            calculation_grain="Post-aggregation analytical query",
            calculation_stage="POST_AGGREGATION_CONSUMPTION",
            aggregation_behavior="NON_ADDITIVE (must NOT be summed across rows)",
            zero_denominator_policy="Return 0 or NULL when Aggregated Revenue = 0",
            null_handling="Avoid NDIV0 in Basic/Cube DDL; use ratio_of() in transient query or NDIV0 only in classic 2023 query formula annotation",
            supported_syntax="ratio_of( portion => <GrossProfit>, total => <Revenue> ) * 100",
            known_errors=["ERR_NDIV0_UNKNOWN", "ERR_PERCENTAGEUNIT_NOT_FOUND"],
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
        ),
        FormulaDefinition(
            formula_id="FORMULA_REVENUE_TO_COST_RATIO",
            name="Revenue-to-Cost Ratio",
            business_definition="Aggregated Revenue / Aggregated Cost * 100. Distinct from Gross Margin Percentage.",
            required_inputs=["Revenue", "Cost"],
            result_type="DECFLOAT34",
            currency_or_unit_semantics="Dimensionless percentage/ratio; distinct business meaning from Gross Margin Percentage.",
            applicable_layer=CDSLayer.CONSUMPTION,
            calculation_grain="Post-aggregation analytical query",
            calculation_stage="POST_AGGREGATION_CONSUMPTION",
            aggregation_behavior="NON_ADDITIVE (must NOT be summed across rows)",
            zero_denominator_policy="Return 0 or NULL when Aggregated Cost = 0",
            null_handling="Avoid NDIV0 in Basic/Cube DDL; use ratio_of() in transient query or NDIV0 only in classic 2023 query formula annotation",
            supported_syntax="ratio_of( portion => curr_to_decfloat_amount( <Revenue> ), total => curr_to_decfloat_amount( <Cost> ) ) * 100",
            known_errors=["ERR_NDIV0_UNKNOWN"],
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
        ),
        FormulaDefinition(
            formula_id="FORMULA_AVG_SELLING_PRICE",
            name="Average Selling Price",
            business_definition="Aggregated Revenue / Compatible Aggregated Quantity.",
            required_inputs=["Revenue", "Quantity"],
            result_type="DECFLOAT34",
            currency_or_unit_semantics="Currency per unit (only valid across compatible units)",
            applicable_layer=CDSLayer.CONSUMPTION,
            calculation_grain="Post-aggregation analytical query",
            calculation_stage="POST_AGGREGATION_CONSUMPTION",
            aggregation_behavior="NON_ADDITIVE",
            zero_denominator_policy="Guard divisor != 0",
            null_handling="Guard null quantities",
            supported_syntax="ratio_of( portion => curr_to_decfloat_amount( <Revenue> ), total => <Quantity> )",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
        ),
        FormulaDefinition(
            formula_id="FORMULA_AVG_INVOICE_VALUE",
            name="Average Invoice Value",
            business_definition="Aggregated Revenue / Distinct Invoice Count.",
            required_inputs=["Revenue", "BillingDocument"],
            result_type="DECFLOAT34",
            currency_or_unit_semantics="Currency amount per distinct invoice",
            applicable_layer=CDSLayer.CONSUMPTION,
            calculation_grain="Post-aggregation analytical query",
            calculation_stage="POST_AGGREGATION_CONSUMPTION",
            aggregation_behavior="NON_ADDITIVE",
            zero_denominator_policy="Guard distinct count > 0",
            null_handling="Guard nulls",
            supported_syntax="ratio_of( portion => curr_to_decfloat_amount( <Revenue> ), total => $projection.DistinctInvoiceCount )",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
        ),
        FormulaDefinition(
            formula_id="FORMULA_YOY_GROWTH_PCT",
            name="Year-over-Year Growth Percentage",
            business_definition="(Current Year Revenue - Previous Year Revenue) / Previous Year Revenue * 100.",
            required_inputs=["Revenue", "FiscalOrCalendarYear"],
            result_type="DECFLOAT34",
            currency_or_unit_semantics="Dimensionless percentage",
            required_parameters=["P_CurrentYear", "P_PreviousYear"],
            applicable_layer=CDSLayer.CONSUMPTION,
            calculation_grain="Post-aggregation period comparison",
            calculation_stage="POST_AGGREGATION_CONSUMPTION",
            aggregation_behavior="NON_ADDITIVE",
            zero_denominator_policy="Guard Previous Year Revenue != 0",
            null_handling="Treat missing period as 0",
            supported_syntax="ratio_of( portion => curr_to_decfloat_amount( CurrentYearRevenue ) - curr_to_decfloat_amount( PreviousYearRevenue ), total => curr_to_decfloat_amount( PreviousYearRevenue ) ) * 100",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
        ),
        FormulaDefinition(
            formula_id="FORMULA_TARGET_ATTAINMENT_PCT",
            name="Target Attainment Percentage",
            business_definition="Actual / Target * 100.",
            required_inputs=["Actual", "Target"],
            result_type="DECFLOAT34",
            currency_or_unit_semantics="Dimensionless percentage",
            applicable_layer=CDSLayer.CONSUMPTION,
            calculation_grain="Post-aggregation comparison",
            calculation_stage="POST_AGGREGATION_CONSUMPTION",
            aggregation_behavior="NON_ADDITIVE",
            zero_denominator_policy="Guard Target != 0",
            null_handling="Guard nulls",
            supported_syntax="ratio_of( portion => <Actual>, total => <Target> ) * 100",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
        ),
        FormulaDefinition(
            formula_id="FORMULA_TARGET_GAP",
            name="Target Gap",
            business_definition="Actual - Target.",
            required_inputs=["Actual", "Target"],
            result_type="CURR",
            currency_or_unit_semantics="Same currency as Actual and Target",
            applicable_layer=CDSLayer.CUBE,
            calculation_grain="Compatible Actual & Target grain",
            calculation_stage="ROW_LEVEL_CUBE",
            aggregation_behavior="ADDITIVE (#SUM) when Actual and Target share identical grain & currency",
            zero_denominator_policy="N/A",
            null_handling="Coalesce operands if safe",
            supported_syntax="(ActualAmount - TargetAmount) as TargetGapAmount",
            verification_status=VerificationStatus.DOCUMENTATION_VERIFIED,
        ),
        # Remaining 32 families
        _f("FORMULA_SUM", "Additive Sum", "Standard additive aggregation across Cube rows.", ["Measure"], "CURR", CDSLayer.CUBE, "ROW_LEVEL_CUBE", "ADDITIVE (#SUM)", "@Aggregation.default: #SUM"),
        _f("FORMULA_MIN", "Minimum Aggregation", "Minimum value across group.", ["Measure"], "DEC", CDSLayer.CUBE, "ROW_LEVEL_CUBE", "MIN (#MIN)", "@Aggregation.default: #MIN"),
        _f("FORMULA_MAX", "Maximum Aggregation", "Maximum value across group.", ["Measure"], "DEC", CDSLayer.CUBE, "ROW_LEVEL_CUBE", "MAX (#MAX)", "@Aggregation.default: #MAX"),
        _f("FORMULA_COUNT", "Row Count", "Row count indicator (cast(1 as abap.int4)).", ["Key"], "INT4", CDSLayer.CUBE, "ROW_LEVEL_CUBE", "ADDITIVE (#SUM)", "@Aggregation.default: #SUM cast( 1 as abap.int4 ) as RecordCount"),
        _f("FORMULA_DISTINCT_COUNT", "Distinct Count", "Count of distinct dimension keys via Consumption exception aggregation.", ["Key"], "INT4", CDSLayer.CONSUMPTION, "POST_AGGREGATION_CONSUMPTION", "DISTINCT_COUNT", "@AnalyticsDetails.exceptionAggregationSteps: [{ exceptionAggregationBehavior: #COUNT_DISTINCT, exceptionAggregationElements: ['<Key>'] }]"),
        _f("FORMULA_AVERAGE", "Analytical Average", "Aggregated numerator / aggregated denominator or exception AVG.", ["Measure"], "DECFLOAT34", CDSLayer.CONSUMPTION, "POST_AGGREGATION_CONSUMPTION", "NON_ADDITIVE", "ratio_of( portion => <MeasureSum>, total => <RecordCount> )"),
        _f("FORMULA_PERCENTAGE", "Percentage Share", "Part / Total * 100.", ["Part", "Total"], "DECFLOAT34", CDSLayer.CONSUMPTION, "POST_AGGREGATION_CONSUMPTION", "NON_ADDITIVE", "ratio_of( portion => <PartMeasure>, total => <TotalMeasure> ) * 100"),
        _f("FORMULA_RATIO", "General Ratio", "Aggregated Numerator / Aggregated Denominator.", ["Numerator", "Denominator"], "DECFLOAT34", CDSLayer.CONSUMPTION, "POST_AGGREGATION_CONSUMPTION", "NON_ADDITIVE", "ratio_of( portion => <Numerator>, total => <Denominator> )"),
        _f("FORMULA_SAFE_DIVISION", "Safe Division", "Row-level or query-level zero-guarded division.", ["Numerator", "Denominator"], "DECFLOAT34", CDSLayer.CUBE, "ROW_LEVEL_CUBE", "NONE", "case when <Denominator> <> 0 then division( <Numerator>, <Denominator>, 4 ) else cast( 0 as abap.dec(15,4) ) end"),
        _f("FORMULA_MOM", "Month-over-Month Growth", "(Current Month - Previous Month) / Previous Month * 100.", ["Measure", "YearMonth"], "DECFLOAT34", CDSLayer.CONSUMPTION, "POST_AGGREGATION_CONSUMPTION", "NON_ADDITIVE", "ratio_of( portion => CurrentMonth - PreviousMonth, total => PreviousMonth ) * 100", params=["P_ReportingMonth"]),
        _f("FORMULA_QOQ", "Quarter-over-Quarter Growth", "(Current Quarter - Previous Quarter) / Previous Quarter * 100.", ["Measure", "YearQuarter"], "DECFLOAT34", CDSLayer.CONSUMPTION, "POST_AGGREGATION_CONSUMPTION", "NON_ADDITIVE", "ratio_of( portion => CurrentQuarter - PreviousQuarter, total => PreviousQuarter ) * 100"),
        _f("FORMULA_YTD", "Year-to-Date", "Cumulative measure from start of year to reporting period.", ["Measure", "FiscalYear", "FiscalPeriod"], "CURR", CDSLayer.CONSUMPTION, "POST_AGGREGATION_CONSUMPTION", "RESTRICTED_MEASURE", "Restricted measure filtered to FiscalYear = $parameters.P_CurrentYear and FiscalPeriod <= $parameters.P_ToPeriod", params=["P_CurrentYear", "P_ToPeriod"]),
        _f("FORMULA_MTD", "Month-to-Date", "Measure filtered from month start to key date.", ["Measure", "PostingDate"], "CURR", CDSLayer.CONSUMPTION, "POST_AGGREGATION_CONSUMPTION", "RESTRICTED_MEASURE", "Restricted measure bounded by P_KeyDate month start..P_KeyDate", params=["P_KeyDate"]),
        _f("FORMULA_QTD", "Quarter-to-Date", "Measure filtered from quarter start to key date.", ["Measure", "FiscalQuarter"], "CURR", CDSLayer.CONSUMPTION, "POST_AGGREGATION_CONSUMPTION", "RESTRICTED_MEASURE", "Restricted measure bounded by current quarter up to P_KeyDate", params=["P_KeyDate"]),
        _f("FORMULA_CURRENT_PERIOD", "Current Period Measure", "Measure restricted to current reporting period.", ["Measure", "Year"], "CURR", CDSLayer.CONSUMPTION, "POST_AGGREGATION_CONSUMPTION", "RESTRICTED_MEASURE", "case when ReportingYear = $parameters.P_CurrentYear then Measure else cast( 0 as abap.curr(15,2) ) end", params=["P_CurrentYear"]),
        _f("FORMULA_PREVIOUS_PERIOD", "Previous Period Measure", "Measure restricted to previous reporting period.", ["Measure", "Year"], "CURR", CDSLayer.CONSUMPTION, "POST_AGGREGATION_CONSUMPTION", "RESTRICTED_MEASURE", "case when ReportingYear = $parameters.P_PreviousYear then Measure else cast( 0 as abap.curr(15,2) ) end", params=["P_PreviousYear"]),
        _f("FORMULA_RESTRICTED_MEASURE", "Restricted Measure", "Measure filtered by dimension condition.", ["Measure", "FilterDimension"], "CURR", CDSLayer.CONSUMPTION, "POST_AGGREGATION_CONSUMPTION", "RESTRICTED_MEASURE", "case when <Condition> then <Measure> else cast( 0 as abap.curr(15,2) ) end"),
        _f("FORMULA_CURRENCY_CONVERSION", "Currency Conversion", "Convert source CURR to P_DisplayCurrency.", ["Amount", "SourceCurrency", "ExchangeRateDate"], "CURR", CDSLayer.CUBE, "ROW_LEVEL_CUBE", "ADDITIVE (#SUM)", "currency_conversion( amount => <Amt>, source_currency => <SrcCurr>, target_currency => $parameters.P_DisplayCurrency, exchange_rate_date => <Date>, exchange_rate_type => $parameters.P_ExchangeRateType )", params=["P_DisplayCurrency", "P_ExchangeRateType"]),
        _f("FORMULA_QUANTITY_CONVERSION", "Quantity Conversion", "Convert source QUAN to target unit.", ["Quantity", "SourceUnit", "Material"], "QUAN", CDSLayer.CUBE, "ROW_LEVEL_CUBE", "ADDITIVE (#SUM)", "unit_conversion( quantity => <Qty>, source_unit => <SrcUnit>, target_unit => $parameters.P_TargetUnit )", params=["P_TargetUnit"]),
        _f("FORMULA_ACTUAL_TARGET", "Actual vs Target Union", "Unified actual & target rows with common grain.", ["Actual", "Target"], "CURR", CDSLayer.COMPOSITE, "ROW_LEVEL_CUBE", "ADDITIVE (#SUM)", "UNION ALL aligning Actual and Target streams with zero-typed counterpart"),
        _f("FORMULA_TARGET_ACHIEVEMENT", "Target Achievement", "Aggregated Actual / Aggregated Target * 100.", ["Actual", "Target"], "DECFLOAT34", CDSLayer.CONSUMPTION, "POST_AGGREGATION_CONSUMPTION", "NON_ADDITIVE", "ratio_of( portion => <Actual>, total => <Target> ) * 100"),
        _f("FORMULA_VARIANCE", "Variance", "Actual - Baseline/Target.", ["Actual", "Baseline"], "CURR", CDSLayer.CUBE, "ROW_LEVEL_CUBE", "ADDITIVE (#SUM)", "( ActualAmount - BaselineAmount ) as VarianceAmount"),
        _f("FORMULA_VARIANCE_PCT", "Variance Percentage", "(Actual - Baseline) / Baseline * 100.", ["Actual", "Baseline"], "DECFLOAT34", CDSLayer.CONSUMPTION, "POST_AGGREGATION_CONSUMPTION", "NON_ADDITIVE", "ratio_of( portion => ActualAmount - BaselineAmount, total => BaselineAmount ) * 100"),
        _f("FORMULA_MARGIN", "Margin Amount", "Revenue - Cost.", ["Revenue", "Cost"], "CURR", CDSLayer.CUBE, "ROW_LEVEL_CUBE", "ADDITIVE (#SUM)", "( NetRevenue - CostAmount ) as MarginAmount"),
        _f("FORMULA_CUSTOMER_RETENTION", "Customer Retention Rate", "Retained Customers / Prior Period Active Customers * 100.", ["Customer", "Period"], "DECFLOAT34", CDSLayer.CONSUMPTION, "POST_AGGREGATION_CONSUMPTION", "NON_ADDITIVE", "ratio_of( portion => RetainedCustomerCount, total => PriorActiveCustomerCount ) * 100"),
        _f("FORMULA_CUSTOMER_CHURN", "Customer Churn Rate", "Churned Customers / Prior Period Active Customers * 100.", ["Customer", "Period"], "DECFLOAT34", CDSLayer.CONSUMPTION, "POST_AGGREGATION_CONSUMPTION", "NON_ADDITIVE", "ratio_of( portion => ChurnedCustomerCount, total => PriorActiveCustomerCount ) * 100"),
        _f("FORMULA_AGING_BUCKET", "Aging Bucket Classification", "Overdue days bucketed relative to P_KeyDate.", ["NetDueDate"], "CHAR", CDSLayer.CUBE, "ROW_LEVEL_CUBE", "NONE (DIMENSION)", "case when dats_days_between( NetDueDate, $parameters.P_KeyDate ) <= 0 then 'NOT_DUE' when dats_days_between( NetDueDate, $parameters.P_KeyDate ) <= 30 then '1_30' else 'GT_30' end", params=["P_KeyDate"]),
        _f("FORMULA_DATE_DIFFERENCE", "Date Difference", "Days between two ABAP DATS fields.", ["StartDate", "EndDate"], "INT4", CDSLayer.CUBE, "ROW_LEVEL_CUBE", "NONE", "dats_days_between( StartDate, EndDate )"),
        _f("FORMULA_SNAPSHOT", "Key-Date Snapshot Open Amount", "Open items as of P_KeyDate (posting <= key date and not cleared as of key date).", ["PostingDate", "ClearingDate", "Amount"], "CURR", CDSLayer.COMPOSITE, "ROW_LEVEL_CUBE", "SEMI_ADDITIVE", "case when PostingDate <= $parameters.P_KeyDate and ( ClearingDate is initial or ClearingDate > $parameters.P_KeyDate ) then Amount else cast( 0 as abap.curr(15,2) ) end", params=["P_KeyDate"]),
        _f("FORMULA_RUNNING_TOTAL", "Running Total", "Cumulative running sum across ordered periods.", ["Measure", "Period"], "CURR", CDSLayer.CONSUMPTION, "POST_AGGREGATION_CONSUMPTION", "EXCEPTION_AGGREGATION", "Analytical query / SAC running total over time dimension"),
        _f("FORMULA_WEIGHTED_AVERAGE", "Weighted Average", "SUM(Value * Weight) / SUM(Weight).", ["Value", "Weight"], "DECFLOAT34", CDSLayer.CONSUMPTION, "POST_AGGREGATION_CONSUMPTION", "NON_ADDITIVE", "Compute WeightedProduct in Cube and divide SUM(WeightedProduct)/SUM(Weight) in Consumption"),
        _f("FORMULA_EXCEPTION_AGGREGATION", "Exception Aggregation", "Non-sum aggregation (LAST/FIRST/AVG/COUNT_DISTINCT) over reference element.", ["Measure", "ReferenceElement"], "DECFLOAT34", CDSLayer.CONSUMPTION, "POST_AGGREGATION_CONSUMPTION", "EXCEPTION_AGGREGATION", "@AnalyticsDetails.exceptionAggregationSteps: [{ exceptionAggregationBehavior: #<BEHAVIOR>, exceptionAggregationElements: ['<RefElem>'] }]"),
    ]


class FormulaRegistry:
    """Release-aware lookup and layer placement helper over all 40 formula definitions."""

    def __init__(self) -> None:
        self.formulas: List[FormulaDefinition] = get_formula_definitions()
        self.by_id = {f.formula_id: f for f in self.formulas}

    def get(self, formula_id: str) -> Optional[FormulaDefinition]:
        return self.by_id.get((formula_id or "").strip().upper())

    def list_for_release(self, release: str = "2023", layer: Optional[str] = None) -> List[FormulaDefinition]:
        rel = str(release or "").strip()
        if rel and rel not in SUPPORTED_RELEASES:
            return []
        out: List[FormulaDefinition] = []
        for f in self.formulas:
            if rel and f.supported_releases and rel not in f.supported_releases:
                continue
            if layer and f.applicable_layer.value.upper() != layer.upper():
                continue
            out.append(f)
        return out

    def recommend_for_kpi(self, kpi_name: str, release: str = "2023") -> Optional[FormulaDefinition]:
        rel = str(release or "").strip()
        if rel and rel not in SUPPORTED_RELEASES:
            return None
        kl = re.sub(r"[^a-z0-9]", "", (kpi_name or "").lower())
        # Average Order Value requires Aggregated Revenue / Distinct Order Count,
        # NOT an ordinary row average (FORMULA_AVERAGE). Leave unmapped until an
        # explicit FormulaIR with distinct order count semantics is supplied.
        if any(k in kl for k in ("averageordervalue", "avgordervalue", "aov")):
            return None
        keyword_map = [
            (("revenuetocost", "revtocost", "revenuecostratio"), "FORMULA_REVENUE_TO_COST_RATIO"),
            (("grossmargin", "marginpct", "marginpercentage"), "FORMULA_GROSS_MARGIN_PCT"),
            (("grossprofit", "marginamount"), "FORMULA_GROSS_PROFIT"),
            (("averagesellingprice", "avgsellingprice"), "FORMULA_AVG_SELLING_PRICE"),
            (("averageinvoice", "avginvoice"), "FORMULA_AVG_INVOICE_VALUE"),
            (("yoy", "yearoveryear"), "FORMULA_YOY_GROWTH_PCT"),
            (("mom", "monthovermonth"), "FORMULA_MOM"),
            (("qoq", "quarteroverquarter"), "FORMULA_QOQ"),
            (("ytd", "yeartodate"), "FORMULA_YTD"),
            (("mtd", "monthtodate"), "FORMULA_MTD"),
            (("qtd", "quartertodate"), "FORMULA_QTD"),
            (("distinct", "uniquecustomer", "customercount"), "FORMULA_DISTINCT_COUNT"),
            (("attainment", "achievement"), "FORMULA_TARGET_ATTAINMENT_PCT"),
            (("targetgap", "variance"), "FORMULA_TARGET_GAP"),
            (("aging", "overdue"), "FORMULA_AGING_BUCKET"),
            (("snapshot", "openamount"), "FORMULA_SNAPSHOT"),
            (("retention",), "FORMULA_CUSTOMER_RETENTION"),
            (("churn",), "FORMULA_CUSTOMER_CHURN"),
            (("weightedavg", "weightedaverage"), "FORMULA_WEIGHTED_AVERAGE"),
            (("runningtotal", "cumulative"), "FORMULA_RUNNING_TOTAL"),
            (("pct", "percentage"), "FORMULA_PERCENTAGE"),
            (("ratio",), "FORMULA_RATIO"),
            (("avg", "average"), "FORMULA_AVERAGE"),
        ]
        for keys, fid in keyword_map:
            if any(k in kl for k in keys):
                cand = self.by_id.get(fid)
                if cand and (not cand.supported_releases or rel in cand.supported_releases):
                    return cand
        return None
