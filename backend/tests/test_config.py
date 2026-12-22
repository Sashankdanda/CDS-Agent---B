"""Tests for Application Configuration."""

from src.config import Settings


def test_settings_defaults(monkeypatch):
    """Verifies declared default settings independent of active .env or OS env vars."""
    for env_var in (
        "APP_PORT",
        "SAP_SYSTEM_ID",
        "SAP_CLIENT",
        "SAP_S4HANA_RELEASE",
        "SAP_CONNECTOR_ENABLED",
        "CORS_ORIGINS",
    ):
        monkeypatch.delenv(env_var, raising=False)

    default_settings = Settings(_env_file=None)
    assert default_settings.APP_PORT == 8000
    assert default_settings.SAP_SYSTEM_ID == "DEV"
    assert default_settings.SAP_CLIENT == "100"
    assert default_settings.SAP_CONNECTOR_ENABLED is False
    assert isinstance(default_settings.CORS_ORIGINS, list)
    assert len(default_settings.CORS_ORIGINS) >= 1
