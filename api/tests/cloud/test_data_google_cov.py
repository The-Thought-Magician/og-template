"""The Google data door through the HTTP door, for the two refusals the other tests do not
reach: a Firestore collection that takes no PATCH is not a known call, and a key with no
Bigtable name prefix is denied before any Bigtable call runs."""

from datetime import UTC, datetime

import httpx
from fastapi import FastAPI

from app.cloud.auth import Caller
from app.cloud.call import Call, Request
from app.cloud.data.google import caller_scope
from app.config import Settings

from .data_google_support import DB, Google, google, google_on, limited_google, make_key, token  # noqa: F401
from .test_data_google_bigtable import BASE


async def test_a_patch_of_a_collection_is_not_a_known_firestore_call(google: Google) -> None:
    assert await google.refused("PATCH", f"/v1/{DB}/documents/people", {}) == "NOT_FOUND"


async def test_a_key_with_no_bigtable_prefix_is_denied(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    key = await make_key(cloud, cloud_settings)
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        keyless = Google(http, token(cloud_settings, key))
        assert await keyless.refused("GET", f"{BASE}/projects/p/instances") == "PERMISSION_DENIED"


async def test_a_streams_caller_scope_reads_the_prefixes_of_its_key(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    """The gRPC streams (Listen and Write) take their scope through caller_scope, not a request."""
    key = await make_key(cloud, cloud_settings, firestore="app-", bigtable="app-")
    request = Request("GET", "/v2/x", "", {}, b"", "req-test")
    async with cloud.state.sessions.begin() as session:
        call = Call(
            request=request, session=session, settings=cloud_settings, now=datetime.now(UTC)
        )
        scope = await caller_scope(call, Caller(key, None, None))
    assert (scope.firestore_prefix, scope.bigtable_prefix) == ("app-", "app-")
