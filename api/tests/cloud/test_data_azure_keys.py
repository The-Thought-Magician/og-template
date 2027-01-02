"""The Azure data keys: making the Table and Cosmos keys, the names they refuse, and the refusal of
a service that is switched off. The keys are read from the test database; no network is used.
"""

import pytest
from fastapi import FastAPI

from app.cloud.data import azure_auth, azure_cosmos_auth, azure_keys
from app.config import Settings
from app.models import CloudKey

from .data_azure_support import ACCOUNT, Master, Table, cosmos_key, door, table_key


async def test_a_table_key_is_made_once_and_its_prefix_is_changed_after(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    async with cloud.state.sessions.begin() as session:
        first = await azure_keys.make_tables(session, cloud_settings, "keyed", "")
    assert first
    async with cloud.state.sessions.begin() as session:
        again = await azure_keys.make_tables(session, cloud_settings, "keyed", "pre")
    assert again is None
    async with cloud.state.sessions.begin() as session:
        key = await session.get(CloudKey, "keyed")
        assert key is not None
        assert key.cloud == azure_auth.KIND
        assert key.settings == {"tables": "pre"}


async def test_a_table_name_of_another_kind_of_key_is_refused(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    async with cloud.state.sessions.begin() as session:
        session.add(CloudKey(id="mixed", cloud=azure_cosmos_auth.KIND, settings={}))
    async with cloud.state.sessions.begin() as session:
        with pytest.raises(ValueError, match="another kind of key"):
            await azure_keys.make_tables(session, cloud_settings, "mixed", "")


async def test_a_cosmos_account_name_must_be_four_to_forty_four_characters(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    async with cloud.state.sessions.begin() as session:
        with pytest.raises(ValueError, match="4 to 44"):
            await azure_keys.make_cosmos(session, cloud_settings, "Bad_Name", "")
    async with cloud.state.sessions.begin() as session:
        with pytest.raises(ValueError, match="4 to 44"):
            await azure_keys.make_cosmos(session, cloud_settings, "ab", "")


async def test_a_cosmos_key_is_made_once_per_account(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    await cosmos_key(cloud, cloud_settings, "once-acct")
    with pytest.raises(ValueError, match="already exists"):
        await cosmos_key(cloud, cloud_settings, "once-acct")


async def test_table_calls_are_refused_while_the_switch_is_off(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AZURE_TABLES_ENABLED", "false")
    key = await table_key(cloud, cloud_settings, ACCOUNT)
    async with door(cloud) as http:
        client = Table(http, key)
        got = await client.shared("GET", f"/{ACCOUNT}", query="restype=service&comp=stats")
    assert got.status_code == 503
    assert "AZURE_TABLES_ENABLED" in got.text


async def test_cosmos_calls_are_refused_while_the_switch_is_off(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AZURE_COSMOS_ENABLED", "false")
    key = await cosmos_key(cloud, cloud_settings, ACCOUNT)
    async with door(cloud) as http:
        client = Master(http, key, ACCOUNT)
        got = await client.call("GET", "/")
    assert got.status_code == 503
    assert "AZURE_COSMOS_ENABLED" in got.text


async def test_a_key_made_at_the_same_moment_is_refused_in_a_sentence(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    await cosmos_key(cloud, cloud_settings, "racing")

    async def unseen(*_args: object, **_kwargs: object) -> None:
        # The other request's key is not seen yet, so this one reaches the insert.
        return None

    async with cloud.state.sessions.begin() as session:
        monkeypatch.setattr(session, "get", unseen)
        with pytest.raises(ValueError, match="just made by another request"):
            await azure_keys.make_cosmos(session, cloud_settings, "racing", "")
