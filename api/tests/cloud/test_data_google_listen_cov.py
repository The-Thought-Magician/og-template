"""Firestore's Listen stream, driven through its generator on the cloud's sessions: a stream holds a
limited number of targets, a target's documents are in one database, and an error in the client's
requests ends the stream with that same error."""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI

from app.cloud.call import Refused
from app.cloud.data import google_listen
from app.cloud.data.google_names import Scope
from app.config import Settings

from .data_google_support import DOCS, Google, google, google_on, limited_google  # noqa: F401

ALL = Scope("test-key", None, None)
USERS = f"{DOCS}/users"


async def drain(cloud: FastAPI, cloud_settings: Settings, requests: AsyncIterator[Any]) -> None:
    async for _ in google_listen.listen(cloud.state.sessions, cloud_settings, ALL, requests):
        pass


async def test_a_stream_refuses_a_target_beyond_its_limit(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(google_listen, "MAX_TARGETS", 1)

    async def requests() -> AsyncIterator[dict[str, Any]]:
        yield {"addTarget": {"targetId": 1, "documents": {"documents": [f"{USERS}/a"]}}}
        yield {"addTarget": {"targetId": 2, "documents": {"documents": [f"{USERS}/b"]}}}

    with pytest.raises(Refused) as caught:
        await drain(cloud, cloud_settings, requests())
    assert caught.value.code == "RESOURCE_EXHAUSTED"


async def test_the_documents_of_one_target_are_in_one_database(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    other = "projects/p/databases/app-other/documents/users/b"

    async def requests() -> AsyncIterator[dict[str, Any]]:
        yield {"addTarget": {"targetId": 5, "documents": {"documents": [f"{USERS}/a", other]}}}

    with pytest.raises(Refused) as caught:
        await drain(cloud, cloud_settings, requests())
    assert caught.value.code == "INVALID_ARGUMENT"


async def test_an_error_in_the_client_requests_ends_the_stream_with_that_error(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    async def requests() -> AsyncIterator[dict[str, Any]]:
        for message in ():
            yield message
        raise RuntimeError("the client went away")

    with pytest.raises(RuntimeError, match="the client went away"):
        await drain(cloud, cloud_settings, requests())
