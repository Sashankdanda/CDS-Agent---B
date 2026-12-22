"""Standalone configuration helpers for the Requirement Intelligence package.

All paths and runtime settings resolve strictly from ``cds-agent-domain-wise``
configuration (``src.config``). Zero runtime dependency on any external ADLC
repository.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import FrozenSet, Tuple

from src.config import BACKEND_DIR, Settings, get_settings

# Phase 1 supported input formats (PDF and DOCX are explicitly out of scope).
ALLOWED_UPLOAD_EXTENSIONS: FrozenSet[str] = frozenset({".xlsx", ".csv"})

# Explicitly supported SAP S/4HANA target releases.
SUPPORTED_S4HANA_RELEASES: Tuple[str, ...] = ("2023", "2025")

# Default standalone SAP CDS metadata catalog location.
DEFAULT_CDS_DB_PATH: Path = BACKEND_DIR / "data" / "sap_cds.db"


def get_cds_db_path(override_path: str | Path | None = None) -> Path:
    """Return the standalone ``sap_cds.db`` path without referencing ADLC."""
    if override_path is not None:
        return Path(override_path).expanduser().resolve()
    return DEFAULT_CDS_DB_PATH


@dataclass(frozen=True)
class RequirementIntelligenceConfig:
    """Immutable runtime snapshot derived from standalone application settings."""

    cds_db_path: Path
    s4hana_release: str
    s4core_release: str
    sap_connector_enabled: bool
    sap_connector_type: str
    sap_live_read_only: bool
    llm_configured: bool
    allowed_extensions: FrozenSet[str] = ALLOWED_UPLOAD_EXTENSIONS

    @property
    def is_supported_release(self) -> bool:
        """True when configured release targets S/4HANA 2023 or 2025."""
        return any(self.s4hana_release.startswith(rel) for rel in SUPPORTED_S4HANA_RELEASES)


def get_ri_config(
    settings: Settings | None = None,
    cds_db_path: str | Path | None = None,
) -> RequirementIntelligenceConfig:
    """Build a configuration snapshot from standalone ``Settings``."""
    cfg = settings or get_settings()
    api_key = cfg.GEMINI_API_KEY.get_secret_value() if cfg.GEMINI_API_KEY else ""
    return RequirementIntelligenceConfig(
        cds_db_path=get_cds_db_path(cds_db_path),
        s4hana_release=str(cfg.SAP_S4HANA_RELEASE or "").strip(),
        s4core_release=str(cfg.SAP_S4CORE_RELEASE or "").strip(),
        sap_connector_enabled=bool(cfg.SAP_CONNECTOR_ENABLED),
        sap_connector_type=str(cfg.SAP_CONNECTOR_TYPE or "stub").strip().lower(),
        sap_live_read_only=bool(cfg.SAP_LIVE_READ_ONLY),
        llm_configured=bool(api_key),
    )
