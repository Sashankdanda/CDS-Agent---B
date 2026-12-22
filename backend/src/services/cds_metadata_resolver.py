"""Read-only CDS Metadata Resolution & Enrichment Service (Slice 3F.1).

Reuses existing standalone project components strictly read-only:
- Priority 1: Complete local DDL source in ``cds_views.source_code`` parsed via
  ``CDSDDLParser.parse_cds_metadata()``.
- Priority 2: Indexed SQLite metadata in ``cds_fields`` and ``cds_associations``
  matched case-insensitively (``UPPER(cds_name) = UPPER(?)``).
- Priority 3: Read-only live SAP ADT enrichment via
  ``SAPADTConnector.get_cds_view_metadata()`` (ONLY when ADT is enabled and
  configured, or an explicit connector is injected).
- Priority 4: Honest incomplete error (HTTP 404 / 503) — NEVER fabricates
  fields, associations, or verification status.

NEVER writes to ``backend/data/sap_cds.db`` and NEVER performs SAP writes or
activations.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Set, Tuple

import httpx
from pydantic import BaseModel, Field

from src.config import Settings, get_settings
from src.core.exceptions import SAPConnectorError, SAPNotFoundError
from src.models.domain import CDSConstructType, CDSLayer, EvidenceLevel
from src.sap.adt_connector import SAPADTConnector
from src.sap.models import (
    CDSAssociationMetadata,
    CDSFieldMetadata,
    CDSViewMetadata,
)
from src.sap.parser import CDSDDLParser
from src.services.requirement_intelligence.config import get_cds_db_path

logger = logging.getLogger("sap_cds_platform.cds_metadata_resolver")

_DEFINE_CDS_RE = re.compile(
    r"\bdefine\s+(?:root\s+|custom\s+|transient\s+)?(?:projection\s+)?view(?:\s+entity)?\s+[A-Za-z0-9_/]+",
    re.IGNORECASE,
)
_TYPED_ABAP_RE = re.compile(
    r"^(?:abap\.)?([A-Za-z0-9_]+)(?:\s*\(\s*(\d+)(?:\s*,\s*(\d+))?\s*\))?$",
    re.IGNORECASE,
)
_KNOWN_ABAP_TYPES: Set[str] = {
    "CHAR", "SSTRING", "STRING", "NUMC", "DATS", "TIMS", "UTCLONG",
    "TIMESTAMP", "TIMESTAMPL", "CURR", "CUKY", "QUAN", "UNIT", "DEC",
    "DECFLOAT16", "DECFLOAT34", "FLTP", "INT1", "INT2", "INT4", "INT8",
    "CLNT", "LANG", "RAW", "LCHR", "ACCP",
}


class CDSMetadataResolutionError(Exception):
    """Structured error mapped to HTTP 404 or 503 by discovery API routes."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}


class CDSMetadataResolutionResponse(BaseModel):
    """API response wrapping actual ``CDSViewMetadata`` with honest provenance."""

    view_name: str
    metadata: CDSViewMetadata
    resolution_source: Literal["LOCAL_DDL_SOURCE", "LOCAL_SQLITE_INDEX", "LIVE_SAP_ADT"]
    completeness: Literal["COMPLETE_DDL", "INDEXED_PARTIAL", "INCOMPLETE"]
    verified_against_live_adt: bool = False
    has_ddl_source: bool = False
    field_count: int = 0
    association_count: int = 0
    parameter_count: int = 0
    warnings: List[str] = Field(default_factory=list)


def is_meaningful_ddl(source_code: Optional[str]) -> bool:
    """Return True only when ``source_code`` holds a real CDS definition (not a stub/placeholder)."""
    if not source_code or not source_code.strip():
        return False
    stripped = CDSDDLParser._strip_comments(source_code).strip()
    if len(stripped) < 40:
        return False
    if not _DEFINE_CDS_RE.search(stripped):
        return False
    return "{" in stripped and "}" in stripped


def _parse_indexed_data_type(raw_type: Optional[str]) -> Tuple[str, int, int]:
    """Parse an indexed SQLite data_type string without inventing unverified ABAP types."""
    clean = (raw_type or "").strip()
    if not clean:
        return "UNKNOWN", 0, 0
    match = _TYPED_ABAP_RE.match(clean)
    if not match:
        return "UNKNOWN", 0, 0
    base = match.group(1).upper()
    length = int(match.group(2)) if match.group(2) else 0
    decimals = int(match.group(3)) if match.group(3) else 0
    if base in _KNOWN_ABAP_TYPES:
        return base, length, decimals
    return "UNKNOWN", length, decimals


def _resolve_layer_from_row(view_row: Dict[str, Any]) -> CDSLayer:
    vdm = str(view_row.get("vdm_view_type") or "").strip().upper().replace("#", "")
    if vdm in ("COMPOSITE", "CUBE"):
        return CDSLayer.COMPOSITE
    if vdm == "CONSUMPTION":
        return CDSLayer.CONSUMPTION
    if vdm == "EXTENSION":
        return CDSLayer.EXTENSION
    return CDSLayer.BASIC


def _table_columns(cur: sqlite3.Cursor, table_name: str) -> Set[str]:
    try:
        cur.execute(f"PRAGMA table_info({table_name})")
        return {str(r[1]).lower() for r in cur.fetchall()}
    except sqlite3.Error:
        return set()


def _read_local_catalog(
    db_path: Path,
    clean_name: str,
) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]], bool]:
    """Perform strictly read-only case-insensitive lookups in standalone ``sap_cds.db``.

    Returns ``(view_row, field_rows, assoc_rows, catalog_available)``.
    """
    if not db_path.is_file():
        return None, [], [], False

    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.cursor()
        view_cols = _table_columns(cur, "cds_views")
        view_row: Optional[Dict[str, Any]] = None
        if "cds_name" in view_cols:
            cur.execute(
                "SELECT * FROM cds_views WHERE UPPER(cds_name) = UPPER(?) LIMIT 1",
                (clean_name,),
            )
            r = cur.fetchone()
            if r is not None:
                view_row = dict(r)

        field_rows: List[Dict[str, Any]] = []
        field_cols = _table_columns(cur, "cds_fields")
        if "cds_name" in field_cols and "fieldname" in field_cols:
            select_f = [
                col
                for col in ("cds_name", "fieldname", "field_label", "data_type", "length", "decimals", "is_key", "source", "data_element")
                if col in field_cols
            ]
            cur.execute(
                f"SELECT {', '.join(select_f)} FROM cds_fields WHERE UPPER(cds_name) = UPPER(?)",
                (clean_name,),
            )
            field_rows = [dict(fr) for fr in cur.fetchall()]

        assoc_rows: List[Dict[str, Any]] = []
        assoc_cols = _table_columns(cur, "cds_associations")
        if "cds_name" in assoc_cols and "target_entity" in assoc_cols:
            select_a = [
                col
                for col in ("cds_name", "target_entity", "association_name", "cardinality", "on_condition")
                if col in assoc_cols
            ]
            cur.execute(
                f"SELECT {', '.join(select_a)} FROM cds_associations WHERE UPPER(cds_name) = UPPER(?)",
                (clean_name,),
            )
            assoc_rows = [dict(ar) for ar in cur.fetchall()]

        return view_row, field_rows, assoc_rows, True
    finally:
        conn.close()


def _reconstruct_from_indexed_rows(
    clean_name: str,
    view_row: Optional[Dict[str, Any]],
    field_rows: List[Dict[str, Any]],
    assoc_rows: List[Dict[str, Any]],
) -> CDSViewMetadata:
    """Reconstruct ``CDSViewMetadata`` strictly from actual indexed SQLite rows."""
    canon_name = str((view_row or {}).get("cds_name") or clean_name).strip().upper()
    desc = str((view_row or {}).get("label") or canon_name).strip()
    pkg = (view_row or {}).get("package") or None
    parent_name = str((view_row or {}).get("parent_name") or "").strip().upper()
    layer = _resolve_layer_from_row(view_row or {})

    fields: List[CDSFieldMetadata] = []
    seen_fields: Set[str] = set()
    for fr in field_rows:
        fname = str(fr.get("fieldname") or "").strip()
        if not fname:
            continue
        fkey = fname.upper()
        if fkey in seen_fields:
            continue
        seen_fields.add(fkey)
        raw_dt = str(fr.get("data_type") or "").strip() or None
        parsed_abap, parsed_len, parsed_dec = _parse_indexed_data_type(raw_dt)
        col_len = int(fr["length"]) if fr.get("length") is not None else parsed_len
        col_dec = int(fr["decimals"]) if fr.get("decimals") is not None else parsed_dec
        src_tag = str(fr.get("source") or "LOCAL_SQLITE_CATALOG").strip()
        fields.append(
            CDSFieldMetadata(
                name=fname,
                is_key=bool(fr.get("is_key")),
                data_type=raw_dt,
                abap_type=parsed_abap,
                length=col_len,
                decimals=col_dec,
                description=str(fr.get("field_label") or fname).strip(),
                evidence_level=EvidenceLevel.LEVEL_1_EXACT_FIELD,
                evidence_source="LOCAL_SQLITE_CATALOG",
                evidence_detail=f"Indexed in standalone sap_cds.db (source={src_tag}).",
            )
        )

    associations: List[CDSAssociationMetadata] = []
    seen_assocs: Set[Tuple[str, str]] = set()
    for ar in assoc_rows:
        target = str(ar.get("target_entity") or "").strip()
        if not target:
            continue
        aname = str(ar.get("association_name") or "").strip() or f"_{target}"
        akey = (aname.upper(), target.upper())
        if akey in seen_assocs:
            continue
        seen_assocs.add(akey)
        card = str(ar.get("cardinality") or "").strip() or "UNKNOWN"
        if card != "UNKNOWN" and not card.startswith("["):
            card = f"[{card}]"
        associations.append(
            CDSAssociationMetadata(
                name=aname,
                target_entity=target.upper(),
                cardinality=card,
                on_condition=str(ar.get("on_condition") or "").strip(),
                is_exposed=True,
                evidence_level=EvidenceLevel.LEVEL_3_VERIFIED_ASSOCIATION,
                evidence_source="LOCAL_SQLITE_CATALOG",
                evidence_detail="Indexed in standalone sap_cds.db (case-insensitive cds_name match).",
            )
        )

    source_tables = [parent_name] if parent_name else []
    raw_src_type = str((view_row or {}).get("source_type") or "").strip().lower()
    src_type = "view_entity" if "entity" in raw_src_type else (raw_src_type or "unknown")
    construct = (
        CDSConstructType.VIEW_ENTITY
        if "entity" in raw_src_type
        else CDSConstructType.UNKNOWN
    )

    return CDSViewMetadata(
        view_name=canon_name,
        description=desc,
        source_type=src_type,
        cds_construct_type=construct,
        package=pkg,
        layer=layer,
        source_tables=source_tables,
        parameters=[],
        fields=fields,
        associations=associations,
        annotations=[],
        raw_source=None,
        evidence_level=EvidenceLevel.LEVEL_1_EXACT_FIELD,
        evidence_source="LOCAL_SQLITE_CATALOG",
    )


async def resolve_view_metadata(
    view_name: str,
    *,
    db_path: Optional[Path] = None,
    settings: Optional[Settings] = None,
    connector: Optional[Any] = None,
) -> CDSMetadataResolutionResponse:
    """Resolve structured ``CDSViewMetadata`` using the 4-tier read-only priority order."""
    clean_name = (view_name or "").strip().upper()
    if not clean_name:
        raise CDSMetadataResolutionError(400, "INVALID_VIEW_NAME", "CDS view name cannot be empty.")

    cfg = settings or get_settings()
    target_db = Path(db_path) if db_path is not None else get_cds_db_path()
    warnings: List[str] = []

    view_row: Optional[Dict[str, Any]] = None
    field_rows: List[Dict[str, Any]] = []
    assoc_rows: List[Dict[str, Any]] = []
    catalog_available = False

    try:
        view_row, field_rows, assoc_rows, catalog_available = _read_local_catalog(target_db, clean_name)
    except (sqlite3.Error, OSError) as exc:
        logger.warning("Read-only local catalog lookup failed for '%s': %s", clean_name, exc)
        warnings.append(f"Local catalog read failed ({exc}); falling back to read-only SAP ADT if configured.")

    raw_ddl = str((view_row or {}).get("source_code") or "") if view_row else ""

    # ------------------------------------------------------------------
    # Priority 1: Complete Local CDS DDL Source
    # ------------------------------------------------------------------
    if view_row is not None and is_meaningful_ddl(raw_ddl):
        meta = CDSDDLParser.parse_cds_metadata(raw_ddl, object_name=str(view_row.get("cds_name") or clean_name))
        if meta.fields:
            meta.view_name = str(meta.view_name or clean_name).strip().upper()
            meta.evidence_source = "LOCAL_SQLITE_DDL_SOURCE"
            if not meta.package and view_row.get("package"):
                meta.package = str(view_row["package"])
            if (not meta.description or meta.description.startswith("CDS View ")) and view_row.get("label"):
                meta.description = str(view_row["label"])

            # Check for any mixed-case indexed associations absent from DDL (inform without fabricating)
            ddl_assoc_keys = {(a.name.upper(), a.target_entity.upper()) for a in meta.associations}
            extra_db_assocs = [
                ar
                for ar in assoc_rows
                if (
                    str(ar.get("association_name") or f"_{ar.get('target_entity')}").strip().upper(),
                    str(ar.get("target_entity") or "").strip().upper(),
                )
                not in ddl_assoc_keys
                and str(ar.get("target_entity") or "").strip()
            ]
            if extra_db_assocs:
                warnings.append(
                    f"{len(extra_db_assocs)} additional indexed association(s) in sap_cds.db were not parsed from local DDL."
                )

            return CDSMetadataResolutionResponse(
                view_name=meta.view_name,
                metadata=meta,
                resolution_source="LOCAL_DDL_SOURCE",
                completeness="COMPLETE_DDL",
                verified_against_live_adt=False,
                has_ddl_source=True,
                field_count=len(meta.fields),
                association_count=len(meta.associations),
                parameter_count=len(meta.parameters),
                warnings=warnings,
            )
        warnings.append(
            f"Local DDL source for '{clean_name}' produced 0 parsed fields; falling back to indexed metadata."
        )
    elif view_row is not None and raw_ddl.strip():
        warnings.append(
            f"Local source_code for '{clean_name}' ({len(raw_ddl)} chars) is a placeholder/incomplete stub and was not parsed as full DDL."
        )

    # ------------------------------------------------------------------
    # Priority 2: Indexed SQLite Metadata (cds_fields + cds_associations)
    # ------------------------------------------------------------------
    if field_rows:
        meta = _reconstruct_from_indexed_rows(clean_name, view_row, field_rows, assoc_rows)
        if meta.fields:
            warnings.append(
                "Metadata reconstructed from indexed sap_cds.db rows (no complete local DDL source). "
                "Parameters, field-level semantic annotations (@Semantics.*), and aliases may be incomplete "
                "until verified against live SAP ADT."
            )
            return CDSMetadataResolutionResponse(
                view_name=meta.view_name,
                metadata=meta,
                resolution_source="LOCAL_SQLITE_INDEX",
                completeness="INDEXED_PARTIAL",
                verified_against_live_adt=False,
                has_ddl_source=False,
                field_count=len(meta.fields),
                association_count=len(meta.associations),
                parameter_count=len(meta.parameters),
                warnings=warnings,
            )

    # ------------------------------------------------------------------
    # Priority 3: Read-Only Live SAP ADT Enrichment
    # ------------------------------------------------------------------
    adt_enabled = connector is not None or (
        bool(cfg.SAP_CONNECTOR_ENABLED) and str(cfg.SAP_CONNECTOR_TYPE or "").strip().lower() == "adt"
    )
    if adt_enabled:
        adt_conn = connector or SAPADTConnector(settings=cfg)
        try:
            live_meta = await adt_conn.get_cds_view_metadata(clean_name)
        except (asyncio.TimeoutError, TimeoutError, httpx.TimeoutException) as exc:
            raise CDSMetadataResolutionError(
                503,
                "SAP_ADT_TIMEOUT",
                f"Read-only SAP ADT request timed out while enriching metadata for '{clean_name}'.",
                details={
                    "view_name": clean_name,
                    "local_view_found": view_row is not None,
                    "local_field_count": len(field_rows),
                    "local_association_count": len(assoc_rows),
                    "error": str(exc),
                },
            )
        except SAPNotFoundError as exc:
            raise CDSMetadataResolutionError(
                404,
                "VIEW_METADATA_NOT_FOUND",
                f"CDS view '{clean_name}' has no complete local metadata and was not found in SAP ADT.",
                details={
                    "view_name": clean_name,
                    "local_view_found": view_row is not None,
                    "local_field_count": len(field_rows),
                    "local_association_count": len(assoc_rows),
                    "error": str(exc),
                },
            )
        except (SAPConnectorError, httpx.HTTPError, OSError) as exc:
            raise CDSMetadataResolutionError(
                503,
                "SAP_ADT_UNAVAILABLE",
                f"Live read-only SAP ADT enrichment failed for '{clean_name}': {exc}",
                details={
                    "view_name": clean_name,
                    "local_view_found": view_row is not None,
                    "local_field_count": len(field_rows),
                    "local_association_count": len(assoc_rows),
                },
            )

        if live_meta is not None and live_meta.fields:
            live_meta.view_name = str(live_meta.view_name or clean_name).strip().upper()
            live_meta.evidence_source = "SAP_ADT_DDL_SOURCE"
            return CDSMetadataResolutionResponse(
                view_name=live_meta.view_name,
                metadata=live_meta,
                resolution_source="LIVE_SAP_ADT",
                completeness="COMPLETE_DDL",
                verified_against_live_adt=True,
                has_ddl_source=bool(live_meta.raw_source),
                field_count=len(live_meta.fields),
                association_count=len(live_meta.associations),
                parameter_count=len(live_meta.parameters),
                warnings=warnings,
            )

        raise CDSMetadataResolutionError(
            404,
            "VIEW_METADATA_EMPTY",
            f"SAP ADT returned no field metadata for '{clean_name}'; incomplete metadata is not marked verified.",
            details={
                "view_name": clean_name,
                "local_view_found": view_row is not None,
                "local_field_count": len(field_rows),
                "local_association_count": len(assoc_rows),
            },
        )

    # ------------------------------------------------------------------
    # Priority 4: Honest Incomplete Result (404 / 503 — zero fabrication)
    # ------------------------------------------------------------------
    if view_row is not None or not catalog_available:
        missing_parts: List[str] = []
        if not catalog_available:
            missing_parts.append("local sap_cds.db unavailable")
        else:
            if not is_meaningful_ddl(raw_ddl):
                missing_parts.append(
                    f"source_code missing/placeholder ({len(raw_ddl)} chars)"
                )
            if not field_rows:
                missing_parts.append("0 indexed fields")
            if not assoc_rows:
                missing_parts.append("0 indexed associations")
        raise CDSMetadataResolutionError(
            503,
            "METADATA_INCOMPLETE_ADT_UNAVAILABLE",
            f"Metadata for '{clean_name}' is incomplete ({', '.join(missing_parts)}) "
            "and read-only live SAP ADT enrichment is not enabled/connected.",
            details={
                "view_name": clean_name,
                "catalog_available": catalog_available,
                "local_view_found": view_row is not None,
                "source_code_length": len(raw_ddl),
                "local_field_count": len(field_rows),
                "local_association_count": len(assoc_rows),
                "adt_enabled": False,
            },
        )

    raise CDSMetadataResolutionError(
        404,
        "VIEW_NOT_FOUND",
        f"CDS view '{clean_name}' was not found in standalone sap_cds.db and live SAP ADT is not enabled.",
        details={
            "view_name": clean_name,
            "catalog_available": catalog_available,
            "adt_enabled": False,
        },
    )
