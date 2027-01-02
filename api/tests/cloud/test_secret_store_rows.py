"""The row lock of a secret: it finds the row of its name in its cloud and scope, or nothing."""

from fastapi import FastAPI

from app.cloud import secret_store


async def test_a_lock_finds_nothing_for_a_name_that_is_not_stored(cloud: FastAPI) -> None:
    async with cloud.state.sessions.begin() as session:
        assert await secret_store.lock(session, "aws", "", "missing") is None
