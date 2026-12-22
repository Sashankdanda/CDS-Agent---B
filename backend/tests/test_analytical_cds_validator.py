"""Regression tests for AnalyticalCDSValidator and SAP ADT HTTP 400 XML error extraction."""

from src.services.analytical_cds_validator import AnalyticalCDSValidator, parse_adt_http_error_xml


def test_query_validator_blocks_sql_sum_and_invalid_count_distinct():
    ddl = """
    @VDM.viewType: #CONSUMPTION
    define transient view entity ZC_ANALYTICS_Q
      provider contract analytical_query
      as projection on ZI_ANALYTICS_CUBE
    {
      @DefaultAggregation: #COUNT_DISTINCT
      BillingDocument,
      sum( case when BillingDocument != '' then 1 else 0 end ) as DocCount
    }
    """
    findings = AnalyticalCDSValidator().validate_query("ZC_ANALYTICS_Q", ddl, "2023")
    codes = {f.error_code for f in findings}
    assert "ANALYTICAL_QUERY_SQL_AGG_FORBIDDEN" in codes
    assert "INVALID_COUNT_DISTINCT_ANNOTATION" in codes


def test_cube_validator_catches_unused_parameter_and_unused_join():
    ddl = """
    @Analytics.dataCategory: #CUBE
    define view entity ZI_ANALYTICS_CUBE
      with parameters P_CurrentYear : abap.numc(4)
      as select from I_BillingDocumentItem as Item
      left outer join I_SalesDocumentItem as Sales on Item.SalesDocument = Sales.SalesDocument
    {
      key Item.BillingDocument,
      Item.NetAmount
    }
    """
    findings = AnalyticalCDSValidator().validate_cube("ZI_ANALYTICS_CUBE", ddl, "2023")
    codes = {f.error_code for f in findings}
    assert "UNUSED_CDS_PARAMETER" in codes
    assert "UNUSED_JOIN_ALIAS" in codes


def test_parse_adt_http_400_ddls_050_xml():
    xml = """<?xml version="1.0" encoding="utf-8"?>
    <exc:exception xmlns:exc="http://www.sap.com/abapxml/types/communicationserver">
      <type id="ExceptionResourceAlreadyExists"/>
      <message>Syntax error in ZC_ANALYTICS_Q: DDL source could not be saved.</message>
    </exc:exception>"""
    parsed = parse_adt_http_error_xml(xml, http_status=400)
    assert parsed["http_status"] == 400
    assert "Syntax error in ZC_ANALYTICS_Q" in parsed["message"]


def test_cross_layer_contract_blocks_incompatible_query_fields():
    cube_ddl = """
    @Analytics.dataCategory: #CUBE
    define view entity ZI_ANALYTICS_CUBE
      with parameters P_CurrentYear : abap.numc(4)
      as select from I_BillingDocumentItem
    {
      key BillingDocument,
      key BillingDocumentItem,
      SoldToParty,
      Product,
      BillingDocumentDate,
      TransactionCurrency,
      BillingQuantityUnit,
      NetAmount,
      CostAmount,
      BillingQuantity
    }
    """
    query_ddl = """
    @VDM.viewType: #CONSUMPTION
    define transient view entity ZC_ANALYTICS_Q345678
      provider contract analytical_query
      as projection on ZI_ANALYTICS_CUBE
    {
      SalesOrder,
      SalesOrderItem,
      Customer,
      Material,
      OrderQuantity
    }
    """
    findings = AnalyticalCDSValidator().validate_cube_to_query_contract(
        "ZI_ANALYTICS_CUBE", cube_ddl, "ZC_ANALYTICS_Q345678", query_ddl, "2023"
    )
    codes = {f.error_code for f in findings}
    assert "CROSS_LAYER_MISSING_CUBE_FIELD" in codes
    assert "UNUSED_CDS_PARAMETER" in codes
