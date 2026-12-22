"""ReleaseContext builder bound strictly to standalone ``src.config.Settings``.

Selectively adapted from ``cds-code-agent/backend/app/knowledge/release_context.py``.
Removes all S3D-specific defaults and checks.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from src.config import Settings, get_settings
from src.services.analytical_cds_generation.models import SUPPORTED_RELEASES


_RELEASE_FEATURES: Dict[str, Dict[str, List[str]]] = {
    "2023": {
        "supported_cds_features": [
            "define_view_entity",
            "define_transient_view_entity_analytical_query",
            "provider_contract_analytical_query",
            "aggregation_default",
            "currency_conversion",
            "unit_conversion",
            "curr_to_decfloat_amount",
            "get_numeric_value",
            "typed_literals",
            "dcl_access_control",
        ],
        "supported_analytical_query_types": [
            "TRANSIENT_ANALYTICAL_QUERY_PROJECTION",
            "CLASSIC_ANALYTICAL_QUERY_DDIC_VIEW",
        ],
    },
    "2025": {
        "supported_cds_features": [
            "define_view_entity",
            "define_transient_view_entity_analytical_query",
            "provider_contract_analytical_query",
            "aggregation_default",
            "currency_conversion",
            "unit_conversion",
            "curr_to_decfloat_amount",
            "get_numeric_value",
            "typed_literals",
            "dcl_access_control",
        ],
        "supported_analytical_query_types": [
            "TRANSIENT_ANALYTICAL_QUERY_PROJECTION",
        ],
    },
}


class ReleaseContext(BaseModel):
    """Structured release compatibility context derived from standalone configuration."""

    selected_release: str
    detected_release: str = "UNKNOWN"
    sap_system_id: str = ""
    sap_client: str = ""
    sap_basis: str = ""
    s4core: str = ""
    supported_cds_features: List[str] = Field(default_factory=list)
    supported_analytical_query_types: List[str] = Field(default_factory=list)
    compatibility_status: Literal[
        "COMPATIBLE",
        "OFFLINE_TARGET_ONLY",
        "RELEASE_MISMATCH",
        "UNSUPPORTED_RELEASE",
        "UNKNOWN",
    ] = "OFFLINE_TARGET_ONLY"
    live_deployment_allowed: bool = False
    mismatch_reason: Optional[str] = None
    evidence: List[str] = Field(default_factory=list)
    verified_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ReleaseContextService:
    """Builds release context using standalone ``Settings`` without hardcoding any SAP system ID."""

    @staticmethod
    def normalize_release(raw_release: Optional[str]) -> str:
        text = str(raw_release or "").strip()
        if "2025" in text or text.startswith("816") or text.startswith("109"):
            return "2025"
        if "2023" in text or text.startswith("758") or text.startswith("108"):
            return "2023"
        return text

    @classmethod
    def build_context(
        cls,
        selected_release: Optional[str] = None,
        *,
        settings: Optional[Settings] = None,
        connection_result: Optional[Dict[str, Any]] = None,
    ) -> ReleaseContext:
        cfg = settings or get_settings()
        raw_selected = selected_release if selected_release is not None else cfg.SAP_S4HANA_RELEASE
        norm_selected = cls.normalize_release(raw_selected)
        sys_id = str(cfg.SAP_SYSTEM_ID or "").strip()
        client = str(cfg.SAP_CLIENT or "").strip()
        read_only = bool(cfg.SAP_LIVE_READ_ONLY)

        if norm_selected not in SUPPORTED_RELEASES:
            return ReleaseContext(
                selected_release=norm_selected,
                sap_system_id=sys_id,
                sap_client=client,
                compatibility_status="UNSUPPORTED_RELEASE",
                live_deployment_allowed=False,
                mismatch_reason=(
                    f"Unsupported SAP S/4HANA release '{raw_selected}'. "
                    f"Supported releases: {', '.join(SUPPORTED_RELEASES)}."
                ),
                evidence=[f"Rejected unsupported target release '{raw_selected}'."],
            )

        features = _RELEASE_FEATURES[norm_selected]
        evidence = [f"Target S/4HANA release: {norm_selected} (system={sys_id or 'UNCONFIGURED'})."]

        if not connection_result or not connection_result.get("connected"):
            evidence.append("Operating in offline target-release mode (no live SAP ADT check executed).")
            return ReleaseContext(
                selected_release=norm_selected,
                sap_system_id=sys_id,
                sap_client=client,
                supported_cds_features=list(features["supported_cds_features"]),
                supported_analytical_query_types=list(features["supported_analytical_query_types"]),
                compatibility_status="OFFLINE_TARGET_ONLY",
                live_deployment_allowed=False,
                evidence=evidence,
            )

        rel_details = connection_result.get("release_details") or {}
        detected_raw = str(rel_details.get("sap_release") or connection_result.get("sap_release") or "UNKNOWN")
        sap_basis = str(rel_details.get("sap_basis") or "")
        s4core = str(rel_details.get("s4core") or "")
        detected_norm = cls.normalize_release(detected_raw if detected_raw != "UNKNOWN" else (sap_basis or s4core))

        if detected_norm not in SUPPORTED_RELEASES:
            compat_status: Literal[
                "COMPATIBLE", "OFFLINE_TARGET_ONLY", "RELEASE_MISMATCH", "UNSUPPORTED_RELEASE", "UNKNOWN"
            ] = "UNKNOWN"
            mismatch = f"Connected SAP release '{detected_raw}' could not be matched to S/4HANA {norm_selected}."
            live_deploy = False
        elif detected_norm == norm_selected:
            compat_status = "COMPATIBLE"
            live_deploy = not read_only
            mismatch = "SAP_LIVE_READ_ONLY=true blocks live deployment." if read_only else None
        else:
            compat_status = "RELEASE_MISMATCH"
            live_deploy = False
            mismatch = (
                f"Target release S/4HANA {norm_selected} differs from connected system release '{detected_raw}'."
            )

        return ReleaseContext(
            selected_release=norm_selected,
            detected_release=detected_raw,
            sap_system_id=str(connection_result.get("system_id") or sys_id),
            sap_client=client,
            sap_basis=sap_basis,
            s4core=s4core,
            supported_cds_features=list(features["supported_cds_features"]),
            supported_analytical_query_types=list(features["supported_analytical_query_types"]),
            compatibility_status=compat_status,
            live_deployment_allowed=live_deploy,
            mismatch_reason=mismatch,
            evidence=evidence,
        )
