"""Offline unit and API route tests for Slice 3F.1 CDS Metadata Resolution.

All tests use isolated temporary SQLite databases (``tmp_path``) and mocked
read-only SAP ADT connectors. Never modifies ``backend/data/sap_cds.db`` and
never performs live SAP connections or writes.
"""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import httpx
import pytest

from src.config import Settings
from src.core.exceptions import SAPConnectorError, SAPNotFoundError
from src.models.domain import CDSLayer, EvidenceLevel
from src.sap.models import (
    CDSAssociationMetadata,
    CDSFieldMetadata,
    CDSViewMetadata,
)
from src.services.cds_metadata_resolver import (
    CDSMetadataResolutionError,
    is_meaningful_ddl,
    resolve_view_metadata,
)
from src.services.discovery_service import CDSDiscoveryService

SAMPLE_FULL_DDL = """@AbapCatalog.sqlViewName: 'ISDBILLDOCITM'
@AccessControl.authorizationCheck: #CHECK
@VDM.viewType: #BASIC
@EndUserText.label: 'Billing Document Item'
define view I_BillingDocumentItem
  as select from vbrp
  association [1..1] to I_BillingDocument as _BillingDocument
    on $projection.BillingDocument = _BillingDocument.BillingDocument
{
  key vbrp.vbeln as BillingDocument,
  key vbrp.posnr as BillingDocumentItem,
      vbrp.netwr as NetAmount,
      vbrp.waerk as TransactionCurrency,
      _BillingDocument
}
"""

PLACEHOLDER_29_CHARS = "// Source not indexed locally"


def _create_catalog_db(
    db_path: Path,
    *,
    views: Optional[List[Dict[str, Any]]] = None,
    fields: Optional[List[Dict[str, Any]]] = None,
    associations: Optional[List[Dict[str, Any]]] = None,
    joins: Optional[List[Dict[str, Any]]] = None,
) -> Path:
    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE cds_views (
                cds_name TEXT PRIMARY KEY,
                label TEXT,
                domain TEXT,
                grain TEXT,
                source_type TEXT,
                package TEXT,
                application_component TEXT,
                vdm_view_type TEXT,
                parent_name TEXT,
                source_code TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE cds_fields (
                cds_name TEXT,
                fieldname TEXT,
                field_label TEXT,
                data_type TEXT,
                length INTEGER,
                decimals INTEGER,
                is_key INTEGER,
                source TEXT,
                data_element TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE cds_associations (
                cds_name TEXT,
                target_entity TEXT,
                association_name TEXT,
                cardinality TEXT,
                on_condition TEXT
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE cds_joins (
                left_entity TEXT,
                right_entity TEXT,
                join_type TEXT,
                left_fields TEXT,
                right_fields TEXT,
                cardinality TEXT,
                source_evidence TEXT
            )
            """
        )

        for v in views or []:
            cur.execute(
                """
                INSERT INTO cds_views (
                    cds_name, label, domain, grain, source_type, package,
                    application_component, vdm_view_type, parent_name, source_code
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    v.get("cds_name"),
                    v.get("label"),
                    v.get("domain"),
                    v.get("grain", "Item"),
                    v.get("source_type", "CDS View"),
                    v.get("package", "VF_VDM"),
                    v.get("application_component", "SD-BIL"),
                    v.get("vdm_view_type", "BASIC"),
                    v.get("parent_name", ""),
                    v.get("source_code"),
                ),
            )
        for f in fields or []:
            cur.execute(
                """
                INSERT INTO cds_fields (
                    cds_name, fieldname, field_label, data_type,
                    length, decimals, is_key, source, data_element
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f.get("cds_name"),
                    f.get("fieldname"),
                    f.get("field_label"),
                    f.get("data_type"),
                    f.get("length"),
                    f.get("decimals"),
                    1 if f.get("is_key") else 0,
                    f.get("source", "CATALOG"),
                    f.get("data_element"),
                ),
            )
        for a in associations or []:
            cur.execute(
                """
                INSERT INTO cds_associations (
                    cds_name, target_entity, association_name, cardinality, on_condition
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    a.get("cds_name"),
                    a.get("target_entity"),
                    a.get("association_name"),
                    a.get("cardinality"),
                    a.get("on_condition"),
                ),
            )
        for j in joins or []:
            cur.execute(
                """
                INSERT INTO cds_joins (
                    left_entity, right_entity, join_type, left_fields,
                    right_fields, cardinality, source_evidence
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    j.get("left_entity"),
                    j.get("right_entity"),
                    j.get("join_type"),
                    j.get("left_fields"),
                    j.get("right_fields"),
                    j.get("cardinality"),
                    j.get("source_evidence"),
                ),
            )
        conn.commit()
    finally:
        conn.close()
    return db_path


def _offline_settings(**overrides: Any) -> Settings:
    defaults: Dict[str, Any] = {
        "SAP_CONNECTOR_ENABLED": False,
        "SAP_CONNECTOR_TYPE": "mock",
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)


def _sample_live_metadata(view_name: str = "I_BILLINGDOCUMENTITEMBASIC") -> CDSViewMetadata:
    return CDSViewMetadata(
        view_name=view_name,
        description="Billing Document Item Basic",
        source_type="view_entity",
        package="VF_VDM",
        layer=CDSLayer.BASIC,
        source_tables=["VBRP"],
        parameters=[],
        fields=[
            CDSFieldMetadata(
                name="BillingDocument",
                is_key=True,
                data_type="CHAR(10)",
                abap_type="CHAR",
                length=10,
                description="Billing Document",
                evidence_level=EvidenceLevel.LEVEL_1_EXACT_FIELD,
                evidence_source="SAP_ADT_DDL_SOURCE",
            ),
            CDSFieldMetadata(
                name="NetAmount",
                is_key=False,
                data_type="CURR(15,2)",
                abap_type="CURR",
                length=15,
                decimals=2,
                description="Net Amount",
                evidence_level=EvidenceLevel.LEVEL_1_EXACT_FIELD,
                evidence_source="SAP_ADT_DDL_SOURCE",
            ),
        ],
        associations=[
            CDSAssociationMetadata(
                name="_BillingDocument",
                target_entity="I_BILLINGDOCUMENT",
                cardinality="[1..1]",
                on_condition="$projection.BillingDocument = _BillingDocument.BillingDocument",
                is_exposed=True,
                evidence_level=EvidenceLevel.LEVEL_3_VERIFIED_ASSOCIATION,
                evidence_source="SAP_ADT_DDL_SOURCE",
            )
        ],
        raw_source=SAMPLE_FULL_DDL,
        evidence_level=EvidenceLevel.LEVEL_1_EXACT_FIELD,
        evidence_source="SAP_ADT_DDL_SOURCE",
    )


class _StubADTConnector:
    def __init__(self, result: Any = None, exc: Optional[Exception] = None) -> None:
        self._result = result
        self._exc = exc
        self.calls: List[str] = []

    async def get_cds_view_metadata(self, view_name: str) -> CDSViewMetadata:
        self.calls.append(view_name)
        if self._exc is not None:
            raise self._exc
        return self._result


class TestMeaningfulDDLGuard:
    def test_rejects_empty_and_placeholder_stub(self) -> None:
        assert is_meaningful_ddl(None) is False
        assert is_meaningful_ddl("") is False
        assert is_meaningful_ddl(PLACEHOLDER_29_CHARS) is False
        assert is_meaningful_ddl("// " + "x" * 100) is False

    def test_accepts_complete_cds_definition(self) -> None:
        assert is_meaningful_ddl(SAMPLE_FULL_DDL) is True


class TestResolveViewMetadataPriorities:
    @pytest.mark.asyncio
    async def test_1_complete_local_ddl_source(self, tmp_path: Path) -> None:
        db = _create_catalog_db(
            tmp_path / "sap_cds.db",
            views=[
                {
                    "cds_name": "I_BILLINGDOCUMENTITEM",
                    "label": "Billing Document Item",
                    "source_code": SAMPLE_FULL_DDL,
                }
            ],
            associations=[
                {
                    "cds_name": "I_BillingDocumentItem",
                    "target_entity": "I_CUSTOMER",
                    "association_name": "_Customer",
                    "cardinality": "0..1",
                    "on_condition": "$projection.SoldToParty = _Customer.Customer",
                }
            ],
        )

        res = await resolve_view_metadata(
            "I_BILLINGDOCUMENTITEM",
            db_path=db,
            settings=_offline_settings(),
        )

        assert res.view_name == "I_BILLINGDOCUMENTITEM"
        assert res.resolution_source == "LOCAL_DDL_SOURCE"
        assert res.completeness == "COMPLETE_DDL"
        assert res.verified_against_live_adt is False
        assert res.has_ddl_source is True
        assert res.field_count >= 4
        assert res.association_count >= 1
        assert res.metadata.evidence_source == "LOCAL_SQLITE_DDL_SOURCE"
        assert any("additional indexed association" in w for w in res.warnings)

    @pytest.mark.asyncio
    async def test_2_indexed_fields_and_associations_with_placeholder_source(self, tmp_path: Path) -> None:
        db = _create_catalog_db(
            tmp_path / "sap_cds.db",
            views=[
                {
                    "cds_name": "I_BILLINGDOCUMENTITEMCUBE",
                    "label": "Billing Document Item Cube",
                    "vdm_view_type": "COMPOSITE",
                    "source_code": PLACEHOLDER_29_CHARS,
                }
            ],
            fields=[
                {
                    "cds_name": "I_BILLINGDOCUMENTITEMCUBE",
                    "fieldname": "BillingDocument",
                    "field_label": "Billing Doc",
                    "data_type": "abap.char(10)",
                    "is_key": True,
                },
                {
                    "cds_name": "I_BILLINGDOCUMENTITEMCUBE",
                    "fieldname": "NetAmount",
                    "field_label": "Net Amount",
                    "data_type": "CURR(15,2)",
                    "is_key": False,
                },
            ],
            associations=[
                {
                    "cds_name": "I_BILLINGDOCUMENTITEMCUBE",
                    "target_entity": "I_PRODUCT",
                    "association_name": "_Product",
                    "cardinality": "0..1",
                    "on_condition": "$projection.Product = _Product.Product",
                }
            ],
        )

        res = await resolve_view_metadata(
            "I_BILLINGDOCUMENTITEMCUBE",
            db_path=db,
            settings=_offline_settings(),
        )

        assert res.resolution_source == "LOCAL_SQLITE_INDEX"
        assert res.completeness == "INDEXED_PARTIAL"
        assert res.verified_against_live_adt is False
        assert res.has_ddl_source is False
        assert res.field_count == 2
        assert res.association_count == 1
        assert res.metadata.layer == CDSLayer.COMPOSITE
        assert res.metadata.fields[0].abap_type == "CHAR"
        assert res.metadata.fields[0].length == 10
        assert res.metadata.fields[1].abap_type == "CURR"
        assert res.metadata.fields[1].decimals == 2
        assert res.metadata.associations[0].cardinality == "[0..1]"
        assert any("placeholder" in w.lower() for w in res.warnings)
        assert any("reconstructed from indexed" in w.lower() for w in res.warnings)

    @pytest.mark.asyncio
    async def test_3_and_4_case_insensitive_and_mixed_case_associations(self, tmp_path: Path) -> None:
        db = _create_catalog_db(
            tmp_path / "sap_cds.db",
            views=[
                {
                    "cds_name": "I_BillingDocumentItem",
                    "label": "Billing Document Item",
                    "source_code": "",
                }
            ],
            fields=[
                {
                    "cds_name": "i_billingdocumentitem",
                    "fieldname": "BillingDocument",
                    "field_label": "Billing Doc",
                    "data_type": "CHAR(10)",
                    "is_key": True,
                }
            ],
            associations=[
                {
                    "cds_name": "I_BillingDocumentItem",
                    "target_entity": "I_SalesOrganization",
                    "association_name": "_SalesOrg",
                    "cardinality": "0..1",
                    "on_condition": "$projection.SalesOrganization = _SalesOrg.SalesOrganization",
                }
            ],
        )

        res = await resolve_view_metadata(
            "i_billingdocumentitem",
            db_path=db,
            settings=_offline_settings(),
        )

        assert res.view_name == "I_BILLINGDOCUMENTITEM"
        assert res.field_count == 1
        assert res.association_count == 1
        assert res.metadata.associations[0].name == "_SalesOrg"
        assert res.metadata.associations[0].target_entity == "I_SALESORGANIZATION"

    @pytest.mark.asyncio
    async def test_5_and_6_missing_or_placeholder_source_without_fields(self, tmp_path: Path) -> None:
        db = _create_catalog_db(
            tmp_path / "sap_cds.db",
            views=[
                {"cds_name": "I_NOSOURCE", "label": "No Source", "source_code": None},
                {"cds_name": "I_STUBSOURCE", "label": "Stub Source", "source_code": PLACEHOLDER_29_CHARS},
            ],
        )

        for vname in ("I_NOSOURCE", "I_STUBSOURCE"):
            with pytest.raises(CDSMetadataResolutionError) as exc_info:
                await resolve_view_metadata(vname, db_path=db, settings=_offline_settings())
            assert exc_info.value.status_code == 503
            assert exc_info.value.code == "METADATA_INCOMPLETE_ADT_UNAVAILABLE"

    @pytest.mark.asyncio
    async def test_7_missing_fields_does_not_fabricate(self, tmp_path: Path) -> None:
        db = _create_catalog_db(
            tmp_path / "sap_cds.db",
            views=[{"cds_name": "I_BILLINGDOCUMENTITEMBASIC", "source_code": PLACEHOLDER_29_CHARS}],
            fields=[],
            associations=[],
        )

        with pytest.raises(CDSMetadataResolutionError) as exc_info:
            await resolve_view_metadata(
                "I_BILLINGDOCUMENTITEMBASIC",
                db_path=db,
                settings=_offline_settings(),
            )
        assert exc_info.value.status_code == 503
        assert "0 indexed fields" in exc_info.value.message

    @pytest.mark.asyncio
    async def test_8_missing_associations_preserves_zero_without_fabrication(self, tmp_path: Path) -> None:
        db = _create_catalog_db(
            tmp_path / "sap_cds.db",
            views=[{"cds_name": "I_FIELDS_ONLY", "source_code": ""}],
            fields=[
                {
                    "cds_name": "I_FIELDS_ONLY",
                    "fieldname": "CompanyCode",
                    "field_label": "Company Code",
                    "data_type": "CHAR(4)",
                    "is_key": True,
                }
            ],
            associations=[],
        )

        res = await resolve_view_metadata(
            "I_FIELDS_ONLY",
            db_path=db,
            settings=_offline_settings(),
        )
        assert res.field_count == 1
        assert res.association_count == 0
        assert res.metadata.associations == []

    @pytest.mark.asyncio
    async def test_9_adt_fallback_success(self, tmp_path: Path) -> None:
        db = _create_catalog_db(
            tmp_path / "sap_cds.db",
            views=[{"cds_name": "I_BILLINGDOCUMENTITEMBASIC", "source_code": PLACEHOLDER_29_CHARS}],
        )
        connector = _StubADTConnector(result=_sample_live_metadata("I_BILLINGDOCUMENTITEMBASIC"))

        res = await resolve_view_metadata(
            "I_BILLINGDOCUMENTITEMBASIC",
            db_path=db,
            settings=_offline_settings(SAP_CONNECTOR_ENABLED=True, SAP_CONNECTOR_TYPE="adt"),
            connector=connector,
        )

        assert connector.calls == ["I_BILLINGDOCUMENTITEMBASIC"]
        assert res.resolution_source == "LIVE_SAP_ADT"
        assert res.completeness == "COMPLETE_DDL"
        assert res.verified_against_live_adt is True
        assert res.field_count == 2
        assert res.association_count == 1
        assert res.metadata.evidence_source == "SAP_ADT_DDL_SOURCE"

    @pytest.mark.asyncio
    async def test_10_adt_unavailable_returns_503(self, tmp_path: Path) -> None:
        db = _create_catalog_db(
            tmp_path / "sap_cds.db",
            views=[{"cds_name": "I_OFFLINE", "source_code": PLACEHOLDER_29_CHARS}],
        )
        connector = _StubADTConnector(exc=SAPConnectorError("Connection refused"))

        with pytest.raises(CDSMetadataResolutionError) as exc_info:
            await resolve_view_metadata(
                "I_OFFLINE",
                db_path=db,
                settings=_offline_settings(SAP_CONNECTOR_ENABLED=True, SAP_CONNECTOR_TYPE="adt"),
                connector=connector,
            )
        assert exc_info.value.status_code == 503
        assert exc_info.value.code == "SAP_ADT_UNAVAILABLE"

    @pytest.mark.asyncio
    async def test_11_adt_timeout_returns_503(self, tmp_path: Path) -> None:
        db = _create_catalog_db(tmp_path / "sap_cds.db")
        for timeout_exc in (TimeoutError("timed out"), httpx.ReadTimeout("read timeout"), asyncio.TimeoutError()):
            connector = _StubADTConnector(exc=timeout_exc)
            with pytest.raises(CDSMetadataResolutionError) as exc_info:
                await resolve_view_metadata(
                    "I_SLOWVIEW",
                    db_path=db,
                    settings=_offline_settings(SAP_CONNECTOR_ENABLED=True, SAP_CONNECTOR_TYPE="adt"),
                    connector=connector,
                )
            assert exc_info.value.status_code == 503
            assert exc_info.value.code == "SAP_ADT_TIMEOUT"

    @pytest.mark.asyncio
    async def test_12_honest_404_when_absent_or_empty(self, tmp_path: Path) -> None:
        db = _create_catalog_db(tmp_path / "sap_cds.db")

        # Absent locally + ADT disabled -> 404 VIEW_NOT_FOUND
        with pytest.raises(CDSMetadataResolutionError) as exc_info:
            await resolve_view_metadata("I_DOESNOTEXIST", db_path=db, settings=_offline_settings())
        assert exc_info.value.status_code == 404
        assert exc_info.value.code == "VIEW_NOT_FOUND"

        # ADT raises SAPNotFoundError -> 404 VIEW_METADATA_NOT_FOUND
        nf_conn = _StubADTConnector(exc=SAPNotFoundError("Not found in ADT"))
        with pytest.raises(CDSMetadataResolutionError) as exc_nf:
            await resolve_view_metadata(
                "I_DOESNOTEXIST",
                db_path=db,
                settings=_offline_settings(SAP_CONNECTOR_ENABLED=True, SAP_CONNECTOR_TYPE="adt"),
                connector=nf_conn,
            )
        assert exc_nf.value.status_code == 404
        assert exc_nf.value.code == "VIEW_METADATA_NOT_FOUND"

        # ADT returns empty fields -> 404 VIEW_METADATA_EMPTY
        empty_meta = CDSViewMetadata(view_name="I_EMPTY", description="Empty", fields=[])
        empty_conn = _StubADTConnector(result=empty_meta)
        with pytest.raises(CDSMetadataResolutionError) as exc_empty:
            await resolve_view_metadata(
                "I_EMPTY",
                db_path=db,
                settings=_offline_settings(SAP_CONNECTOR_ENABLED=True, SAP_CONNECTOR_TYPE="adt"),
                connector=empty_conn,
            )
        assert exc_empty.value.status_code == 404
        assert exc_empty.value.code == "VIEW_METADATA_EMPTY"

    @pytest.mark.asyncio
    async def test_blank_view_name_returns_400(self, tmp_path: Path) -> None:
        db = _create_catalog_db(tmp_path / "sap_cds.db")
        with pytest.raises(CDSMetadataResolutionError) as exc_info:
            await resolve_view_metadata("   ", db_path=db, settings=_offline_settings())
        assert exc_info.value.status_code == 400
        assert exc_info.value.code == "INVALID_VIEW_NAME"


class TestDiscoveryRouteIntegration:
    @pytest.mark.asyncio
    async def test_v1_and_legacy_view_metadata_routes(self, async_client: httpx.AsyncClient, tmp_path: Path) -> None:
        db = _create_catalog_db(
            tmp_path / "sap_cds.db",
            views=[{"cds_name": "I_BILLINGDOCUMENTITEM", "source_code": SAMPLE_FULL_DDL}],
        )

        with patch("src.services.cds_metadata_resolver.get_cds_db_path", return_value=db), patch(
            "src.services.cds_metadata_resolver.get_settings", return_value=_offline_settings()
        ):
            r_v1 = await async_client.get("/api/v1/discovery/view-metadata/I_BILLINGDOCUMENTITEM")
            r_legacy = await async_client.get("/api/discovery/view-metadata/i_billingdocumentitem")
            r_404 = await async_client.get("/api/v1/discovery/view-metadata/I_UNKNOWN_XYZ")

        assert r_v1.status_code == 200
        body_v1 = r_v1.json()
        assert body_v1["view_name"] == "I_BILLINGDOCUMENTITEM"
        assert body_v1["resolution_source"] == "LOCAL_DDL_SOURCE"
        assert body_v1["verified_against_live_adt"] is False
        assert body_v1["field_count"] >= 4

        assert r_legacy.status_code == 200
        assert r_legacy.json()["view_name"] == "I_BILLINGDOCUMENTITEM"

        assert r_404.status_code == 404
        assert r_404.json()["detail"]["code"] == "VIEW_NOT_FOUND"


class TestDiscoveryServiceCaseInsensitiveRegression:
    @pytest.mark.asyncio
    async def test_direct_search_and_view_details_case_insensitive(self, tmp_path: Path) -> None:
        db = _create_catalog_db(
            tmp_path / "sap_cds.db",
            views=[
                {
                    "cds_name": "I_BILLINGDOCUMENTITEM",
                    "label": "Billing Document Item",
                    "source_code": PLACEHOLDER_29_CHARS,
                }
            ],
            fields=[
                {
                    "cds_name": "I_BillingDocumentItem",
                    "fieldname": "BillingDocument",
                    "field_label": "Billing Doc",
                    "data_type": "CHAR(10)",
                    "is_key": True,
                }
            ],
            associations=[
                {
                    "cds_name": "I_BillingDocumentItem",
                    "target_entity": "I_CUSTOMER",
                    "association_name": "_Customer",
                    "cardinality": "0..1",
                    "on_condition": "$projection.SoldToParty = _Customer.Customer",
                }
            ],
            joins=[
                {
                    "left_entity": "i_billingdocumentitem",
                    "right_entity": "I_BILLINGDOCUMENT",
                    "join_type": "INNER",
                    "left_fields": "BillingDocument",
                    "right_fields": "BillingDocument",
                    "cardinality": "N..1",
                    "source_evidence": "TEST",
                }
            ],
        )

        svc = CDSDiscoveryService(db_path=str(db))
        svc.settings = _offline_settings()

        results = await svc.direct_search("I_BillingDocumentItem")
        assert len(results) == 1
        assert results[0]["total_fields"] == 1
        assert results[0]["associations_count"] == 1

        details = await svc.get_view_details("i_billingdocumentitem")
        assert details is not None
        assert details["cds_name"] == "I_BILLINGDOCUMENTITEM"
        assert len(details["fields"]) == 1
        assert len(details["associations"]) == 1
        assert len(details["joins"]) == 1
