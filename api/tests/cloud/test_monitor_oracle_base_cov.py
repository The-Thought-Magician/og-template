"""Oracle's monitor base on the database: removing an item that is not stored changes nothing, and
the item that is stored stays. The calls are made directly, with the scope of one tenancy. No cloud
is called, and the background loop is not started."""

from fastapi import FastAPI

from app.cloud.monitor import oracle_base

from .topics_oracle_support import oracle_app  # noqa: F401 (the fixture is used by name)

TENANCY = "ocid1.tenancy.oc1..aaa"


async def test_removing_an_item_that_is_not_stored_keeps_the_others(oracle_app: FastAPI) -> None:
    async with oracle_app.state.sessions.begin() as session:
        await oracle_base.item_put(
            session, TENANCY, oracle_base.SUPPRESSION, "kept", {"displayName": "kept"}
        )
    async with oracle_app.state.sessions.begin() as session:
        await oracle_base.item_remove(session, TENANCY, oracle_base.SUPPRESSION, "ghost")
    async with oracle_app.state.sessions.begin() as session:
        kept = await oracle_base.item_get(session, TENANCY, oracle_base.SUPPRESSION, "kept")
    assert kept is not None
    assert kept.settings == {"displayName": "kept"}
