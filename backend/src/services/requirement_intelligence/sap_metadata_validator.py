"""Independent SAP Metadata Validation Gate.

Strictly separated from semantic mapping and LLM suggestions:
- Uses ONLY the standalone ``sap_cds.db`` location (via ``config.get_cds_db_path()``)
  in read-only mode (``mode=ro``).
- Executes ONLY indexed/exact lookups on ``cds_views`` and ``cds_fields`` when a
  candidate carries a concrete ``suggested_cds_view`` (avoiding full-table scans
  on the 820 MB production catalog).
- Handles ``vdm_view_type IS NULL`` honestly (never blindly trusts or discards
  NULL rows; notes classification status).
- NEVER modifies SAP objects or the local catalog.
- NEVER labels an LLM- or dictionary-generated field as verified unless actual
  SAP metadata confirms it.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from src.services.requirement_intelligence.config import (
    RequirementIntelligenceConfig,
    get_ri_config,
)
from src.services.requirement_intelligence.models import (
    MetadataVerificationStatus,
    SAPMetadataCheckResult,
    SAPMetadataValidationSummary,
    SemanticFieldCandidate,
)

logger = logging.getLogger("sap_cds_platform.requirement_intelligence.sap_metadata_validator")


def open_readonly_catalog(db_path: Path) -> sqlite3.Connection:
    """Open the standalone ``sap_cds.db`` strictly read-only."""
    if not db_path.is_file():
        raise FileNotFoundError(f"Standalone SAP CDS metadata catalog not found at: {db_path}")
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def get_catalog_status(config: Optional[RequirementIntelligenceConfig] = None) -> dict:
    """Report availability of the standalone SQLite catalog without writing to it."""
    cfg = config or get_ri_config()
    exists = cfg.cds_db_path.is_file()
    return {
        "catalog_available": exists,
        "catalog_path": str(cfg.cds_db_path),
        "s4hana_release": cfg.s4hana_release,
        "s4core_release": cfg.s4core_release,
        "supported_release": cfg.is_supported_release,
    }


def _lookup_views_and_fields(
    db_path: Path,
    view_names: Set[str],
) -> Tuple[Dict[str, Optional[str]], Dict[str, Set[str]]]:
    """Perform exact read-only lookups for candidate CDS views and their fields.

    Returns ``(view_vdm_types, view_fields)`` where keys are uppercase CDS names.
    """
    if not view_names:
        return {}, {}
    ordered = sorted(view_names)
    placeholders = ",".join("?" for _ in ordered)
    view_vdm_types: Dict[str, Optional[str]] = {}
    view_exact_names: List[str] = []
    view_fields: Dict[str, Set[str]] = {}

    conn = open_readonly_catalog(db_path)
    try:
        cur = conn.cursor()
        cur.execute(
            f"SELECT cds_name, vdm_view_type FROM cds_views WHERE UPPER(cds_name) IN ({placeholders})",
            ordered,
        )
        for row in cur.fetchall():
            exact_name = str(row["cds_name"] or "").strip()
            v_up = exact_name.upper()
            if v_up:
                view_vdm_types[v_up] = row["vdm_view_type"]
                view_exact_names.append(exact_name)

        if view_exact_names:
            f_placeholders = ",".join("?" for _ in view_exact_names)
            cur.execute(
                f"SELECT cds_name, fieldname FROM cds_fields WHERE cds_name IN ({f_placeholders})",
                view_exact_names,
            )
            for row in cur.fetchall():
                v_up = str(row["cds_name"] or "").strip().upper()
                f_up = str(row["fieldname"] or "").strip().upper()
                if v_up and f_up:
                    view_fields.setdefault(v_up, set()).add(f_up)
    finally:
        conn.close()

    return view_vdm_types, view_fields


def validate_candidates_against_metadata(
    candidates: List[SemanticFieldCandidate],
    *,
    config: Optional[RequirementIntelligenceConfig] = None,
    check_catalog: bool = True,
) -> SAPMetadataValidationSummary:
    """Validate proposed fields read-only against standalone ``sap_cds.db`` metadata.

    Verification rules:
    - Exact match on ``cds_views.cds_name`` AND ``cds_fields.fieldname`` ->
      ``VERIFIED_IN_CATALOG`` (never assumed from dictionary guesses).
    - View exists in catalog but field element is not matched -> ``PARTIAL``.
    - No concrete ``suggested_cds_view``, catalog unavailable, or ambiguous
      mapping -> ``REQUIRES_VALIDATION``.
    - Single explicit ``suggested_cds_view`` checked against readable catalog
      and absent -> ``REQUIRES_VALIDATION`` with clear diagnostic note (since
      the view may still exist on live SAP ADT / another release).
    """
    cfg = config or get_ri_config()
    catalog_available = cfg.cds_db_path.is_file()

    if not catalog_available:
        logger.warning("Standalone sap_cds.db not found at %s", cfg.cds_db_path)

    candidate_views: Set[str] = set()
    if catalog_available and check_catalog:
        for cand in candidates:
            if cand.suggested_cds_view and "/" not in cand.suggested_cds_view:
                v_clean = cand.suggested_cds_view.strip().upper()
                if v_clean and " " not in v_clean:
                    candidate_views.add(v_clean)

    view_vdm_types: Dict[str, Optional[str]] = {}
    view_fields: Dict[str, Set[str]] = {}
    catalog_query_failed = False

    if catalog_available and check_catalog and candidate_views:
        try:
            view_vdm_types, view_fields = _lookup_views_and_fields(cfg.cds_db_path, candidate_views)
        except (sqlite3.Error, FileNotFoundError, OSError) as exc:
            catalog_query_failed = True
            logger.warning("Read-only catalog validation lookup failed: %s", exc)

    verified_count = 0
    partial_count = 0
    requires_validation_count = 0
    not_found_count = 0
    results: List[SAPMetadataCheckResult] = []

    for cand in candidates:
        status = MetadataVerificationStatus.REQUIRES_VALIDATION
        verified_view: Optional[str] = None
        verified_field: Optional[str] = None
        validation_source = "none"

        if not catalog_available:
            note = "Standalone sap_cds.db is unavailable; candidate cannot be verified."
        elif not check_catalog:
            note = "Catalog lookup disabled; candidate requires verification against standalone sap_cds.db / SAP ADT."
        elif catalog_query_failed:
            note = "Catalog lookup failed; candidate kept as REQUIRES_VALIDATION."
        elif cand.suggested_cds_view and "/" not in cand.suggested_cds_view and " " not in cand.suggested_cds_view.strip():
            v_up = cand.suggested_cds_view.strip().upper()
            if v_up in view_vdm_types:
                validation_source = "sqlite_catalog"
                verified_view = cand.suggested_cds_view.strip()
                vdm_val = view_vdm_types[v_up]
                vdm_note = f"vdm_view_type={vdm_val}" if vdm_val else "vdm_view_type=NULL (requires classifier check)"
                f_up = (cand.suggested_cds_field or "").strip().upper()
                if f_up and f_up in view_fields.get(v_up, set()):
                    status = MetadataVerificationStatus.VERIFIED_IN_CATALOG
                    verified_field = cand.suggested_cds_field.strip()
                    note = f"Verified view and field in standalone sap_cds.db ({vdm_note})."
                else:
                    status = MetadataVerificationStatus.PARTIAL
                    note = (
                        f"View '{verified_view}' found in sap_cds.db ({vdm_note}), "
                        f"but field '{cand.suggested_cds_field or cand.name}' was not matched."
                    )
            else:
                validation_source = "sqlite_catalog"
                note = (
                    f"Suggested view '{cand.suggested_cds_view}' was not found in standalone sap_cds.db; "
                    "verify against live SAP ADT / target S/4HANA release."
                )
        else:
            note = "No unambiguous CDS view candidate to verify; requires metadata discovery & SAP validation."

        if status == MetadataVerificationStatus.VERIFIED_IN_CATALOG:
            verified_count += 1
        elif status == MetadataVerificationStatus.PARTIAL:
            partial_count += 1
        elif status == MetadataVerificationStatus.NOT_FOUND:
            not_found_count += 1
        else:
            requires_validation_count += 1

        results.append(
            SAPMetadataCheckResult(
                field_name=cand.name,
                origin=cand.origin,
                status=status,
                suggested_sap_table=cand.suggested_sap_table,
                suggested_sap_field=cand.suggested_sap_field,
                verified_cds_view=verified_view,
                verified_cds_field=verified_field,
                validation_source=validation_source,
                s4hana_release=cfg.s4hana_release,
                note=note,
            )
        )

    return SAPMetadataValidationSummary(
        catalog_available=catalog_available,
        catalog_path=str(cfg.cds_db_path),
        live_adt_checked=False,
        s4hana_release=cfg.s4hana_release,
        verified_count=verified_count,
        partial_count=partial_count,
        requires_validation_count=requires_validation_count,
        not_found_count=not_found_count,
        results=results,
    )
