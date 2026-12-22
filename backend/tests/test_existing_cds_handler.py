"""Regression tests for ExistingCDSHandler (ALREADY_ACTIVE_VERIFIED vs SOURCE_DIFFERS vs NOT_EXISTS)."""

import pytest
from src.services.existing_cds_handler import check_existing_cds_state


@pytest.mark.asyncio
async def test_existing_cds_matching_source_returns_already_active_verified():
    class _MockClient:
        async def get_ddl_source(self, name: str):
            return "define view entity ZI_ANALYTICS_CUBE as select from I_BillingDocumentItem { key BillingDocument }\n"

    res = await check_existing_cds_state(
        _MockClient(),
        "ZI_ANALYTICS_CUBE",
        "define view entity ZI_ANALYTICS_CUBE as select from I_BillingDocumentItem { key BillingDocument }",
    )
    assert res["status"] == "ALREADY_ACTIVE_VERIFIED"
    assert res["skip_creation"] is True


@pytest.mark.asyncio
async def test_existing_cds_different_source_requires_update_approval():
    class _MockClient:
        async def get_ddl_source(self, name: str):
            return "define view entity ZI_ANALYTICS_CUBE as select from I_BillingDocumentItem { key BillingDocument }"

    res = await check_existing_cds_state(
        _MockClient(),
        "ZI_ANALYTICS_CUBE",
        "define view entity ZI_ANALYTICS_CUBE as select from I_BillingDocumentItem { key BillingDocument, NetAmount }",
    )
    assert res["status"] == "SOURCE_DIFFERS"
    assert res["requires_update_approval"] is True


def test_resolve_deployment_targets_modes():
    from src.services.existing_cds_handler import resolve_deployment_targets
    c = resolve_deployment_targets("CUBE_ONLY", "ZI_CUBE", "ZC_Q")
    assert c["write_cube"] is True and c["write_query"] is False
    q = resolve_deployment_targets("QUERY_ONLY", "ZI_ANALYTICS_CBNI", "ZC_ANALYTICS_Q")
    assert q["write_cube"] is False and q["write_query"] is True and q["verify_cube_only"] is True
    b = resolve_deployment_targets("BOTH", "ZI_CUBE", "ZC_Q")
    assert b["write_cube"] is True and b["write_query"] is True
