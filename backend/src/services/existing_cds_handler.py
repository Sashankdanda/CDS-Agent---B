"""Existing CDS Object State Verification & Hash Comparison for Analytical CDS Studio."""

from __future__ import annotations

import hashlib
from typing import Any, Dict, Optional


def normalize_source_hash(source: Optional[str]) -> str:
    if not source:
        return ""
    return hashlib.sha256(source.replace("\r\n", "\n").strip().encode("utf-8")).hexdigest()


async def check_existing_cds_state(
    adt_client: Any,
    cds_name: str,
    generated_source: str,
) -> Dict[str, Any]:
    """Verify whether a CDS object already exists in SAP and compare its active source hash."""
    existing_src: Optional[str] = None
    try:
        if hasattr(adt_client, "get_ddl_source"):
            existing_src = await adt_client.get_ddl_source(cds_name)
        elif hasattr(adt_client, "get_cds_source"):
            existing_src = await adt_client.get_cds_source(cds_name)
    except Exception:
        existing_src = None

    if not existing_src:
        return {"cds_name": cds_name, "exists": False, "status": "NOT_EXISTS", "skip_creation": False}

    gen_hash = normalize_source_hash(generated_source)
    ext_hash = normalize_source_hash(existing_src)
    if gen_hash == ext_hash:
        return {
            "cds_name": cds_name,
            "exists": True,
            "status": "ALREADY_ACTIVE_VERIFIED",
            "skip_creation": True,
            "source_hash": ext_hash,
        }

    return {
        "cds_name": cds_name,
        "exists": True,
        "status": "SOURCE_DIFFERS",
        "skip_creation": False,
        "requires_update_approval": True,
        "existing_hash": ext_hash,
        "generated_hash": gen_hash,
    }


def rename_cube_and_query(
    cube_ddl: str,
    query_ddl: str,
    old_cube: str,
    new_cube: str,
    old_query: str,
    new_query: str,
) -> Dict[str, str]:
    """Deterministically rename Cube and Query entities + Query->Cube reference without touching formulas or annotations."""
    import re
    oc, nc = old_cube.strip().upper(), new_cube.strip().upper()
    oq, nq = old_query.strip().upper(), new_query.strip().upper()
    updated_cube = re.sub(rf"\b{re.escape(oc)}\b", nc, cube_ddl, flags=re.IGNORECASE)
    updated_query = re.sub(rf"\b{re.escape(oq)}\b", nq, query_ddl, flags=re.IGNORECASE)
    updated_query = re.sub(rf"\b{re.escape(oc)}\b", nc, updated_query, flags=re.IGNORECASE)
    return {
        "cube_name": nc,
        "query_name": nq,
        "cube_ddl": updated_cube,
        "query_ddl": updated_query,
    }


def resolve_deployment_targets(mode: str, cube_name: str, query_name: str) -> Dict[str, Any]:
    """Return which objects should be written vs read-only verified for CUBE_ONLY, QUERY_ONLY, or BOTH."""
    m = (mode or "BOTH").upper()
    if m == "CUBE_ONLY":
        return {"write_cube": True, "write_query": False, "verify_cube_only": False, "cube": cube_name, "query": query_name}
    if m == "QUERY_ONLY":
        return {"write_cube": False, "write_query": True, "verify_cube_only": True, "cube": cube_name, "query": query_name}
    return {"write_cube": True, "write_query": True, "verify_cube_only": False, "cube": cube_name, "query": query_name}
