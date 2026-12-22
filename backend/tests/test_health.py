"""Tests for Health Endpoint."""

import pytest
from httpx import AsyncClient
from src.api.routes import health as health_route
from src.config import Settings
from src.sap.connector import UnconnectedSAPConnector


@pytest.mark.asyncio
async def test_health_endpoint(async_client: AsyncClient, monkeypatch):
    """Verifies /api/v1/health schema with isolated settings and mocked SAP connector."""
    for env_var in (
        "SAP_SYSTEM_ID",
        "SAP_CLIENT",
        "SAP_S4HANA_RELEASE",
        "SAP_CONNECTOR_ENABLED",
        "SAP_CONNECTOR_TYPE",
    ):
        monkeypatch.delenv(env_var, raising=False)

    isolated_settings = Settings(_env_file=None)
    stub_connector = UnconnectedSAPConnector(settings=isolated_settings)
    monkeypatch.setattr(health_route, "get_sap_connector", lambda: stub_connector)

    response = await async_client.get("/api/v1/health")
    assert response.status_code == 200

    data = response.json()
    assert data["status"] == "healthy"
    assert "SAP CDS Intelligence" in data["app_name"]
    assert "database" in data
    assert "sap_connector" in data
    assert isinstance(data["sap_connector"]["is_connected"], bool)
    assert data["sap_connector"]["is_connected"] is False
    assert data["sap_connector"]["system_id"] == "DEV"
    assert data["sap_connector"]["client"] == "100"
    assert data["sap_connector"]["s4hana_release"] == "2023"


@pytest.mark.asyncio
async def test_correlation_id_header(async_client: AsyncClient, monkeypatch):
    """Verifies that the correlation ID middleware sets X-Correlation-ID in response headers."""
    isolated_settings = Settings(_env_file=None, SAP_CONNECTOR_ENABLED=False)
    stub_connector = UnconnectedSAPConnector(settings=isolated_settings)
    monkeypatch.setattr(health_route, "get_sap_connector", lambda: stub_connector)

    response = await async_client.get("/api/v1/health")
    assert "X-Correlation-ID" in response.headers
    assert len(response.headers["X-Correlation-ID"]) > 0
