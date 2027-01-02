"""Cloud Functions and Cloud Build over the database: the upload, a deploy, a build, lists, cancel,
and the keys that see each name. The sign-in is replaced by a key with a prefix, and the
containers are switched on through the settings, so nothing runs."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from starlette.responses import Response

from app.cloud import auth
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused, Request
from app.cloud.compute import google_functions as router
from app.cloud.compute import google_functions_handoff as handoff
from app.cloud.compute import google_functions_store as store
from app.config import Settings

TOKEN_PATH = "/google/functions/uploads/"


class Queued:
    """The build runner of these tests: a build is kept QUEUED, as nothing runs it here."""

    def start(self, build_id: str) -> None:
        return None


@pytest.fixture
def on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("GOOGLE_FUNCTIONS_ENABLED", "true")
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    monkeypatch.setenv("GOOGLE_FUNCTIONS_RUNTIMES", json.dumps({"python312": "python:3.12-slim"}))
    handoff.set_runner(Queued())
    yield
    handoff.set_runner(None)


def as_key(monkeypatch: pytest.MonkeyPatch, prefix: str | None) -> None:
    async def caller(call: Call, api: str = "cloudfunctions") -> Caller:
        return Caller(key_id="test", queue_prefix=None, group_prefix=None, function_prefix=prefix)

    monkeypatch.setattr(auth, "google_caller", caller)


async def send(
    app: FastAPI, settings: Settings, method: str, raw: str, query: str = "", body: bytes = b""
) -> dict[str, Any]:
    request = Request(
        method=method, raw_path=raw, query=query, headers={}, body=body, request_id="test"
    )
    async with app.state.sessions.begin() as session:
        call = Call(request, session, settings, datetime.now(UTC), app.state.sessions, None)
        response = await router.answer(call)
    return json.loads(response.body) if response.body else {}


async def upload(app: FastAPI, settings: Settings, region: str) -> str:
    made = await send(
        app,
        settings,
        "POST",
        f"/v2/projects/p/locations/{region}/functions:generateUploadUrl",
        body=b"{}",
    )
    token = made["storageSource"]["object"]
    await send(app, settings, "PUT", TOKEN_PATH + token, body=b"zip-bytes")
    return token


def function_body(token: str) -> bytes:
    body = {
        "buildConfig": {
            "runtime": "python312",
            "entryPoint": "hello",
            "source": {"storageSource": {"object": token}},
        },
        "serviceConfig": {"availableMemory": "256M"},
    }
    return json.dumps(body).encode()


async def test_off_by_default_a_deploy_is_refused(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    as_key(monkeypatch, "fn-")
    monkeypatch.delenv("GOOGLE_FUNCTIONS_ENABLED", raising=False)
    region = cloud_settings.cloud_region
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"/v2/projects/p/locations/{region}/functions",
            "functionId=fn-one",
            b"{}",
        )
    assert refused.value.code == "FAILED_PRECONDITION"


async def test_deploy_then_delete(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    region = cloud_settings.cloud_region
    base = f"/v2/projects/p/locations/{region}"
    token = await upload(cloud, cloud_settings, region)
    op = await send(
        cloud,
        cloud_settings,
        "POST",
        f"{base}/functions",
        "functionId=fn-one",
        function_body(token),
    )
    assert op["done"] is False
    op_id = op["name"].rsplit("/", 1)[1]
    fn = await send(cloud, cloud_settings, "GET", f"{base}/functions/fn-one")
    assert fn["state"] == "DEPLOYING"
    listed = await send(cloud, cloud_settings, "GET", f"{base}/functions")
    assert [item["name"].rsplit("/", 1)[1] for item in listed["functions"]] == ["fn-one"]
    got = await send(cloud, cloud_settings, "GET", f"{base}/operations/{op_id}")
    assert got["metadata"]["verb"] == "create"
    deleted = await send(cloud, cloud_settings, "DELETE", f"{base}/functions/fn-one")
    assert deleted["done"] is True
    with pytest.raises(Refused) as gone:
        await send(cloud, cloud_settings, "GET", f"{base}/functions/fn-one")
    assert gone.value.status == 404


async def test_a_build_is_queued_then_cancelled(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    region = cloud_settings.cloud_region
    token = await upload(cloud, cloud_settings, region)
    body = {
        "source": {"storageSource": {"object": token}},
        "steps": [{"name": "alpine:3.20", "args": ["echo"]}],
    }
    # The archive is of this region, so the build is made in it too (the regional Cloud Build).
    base = f"/v1/projects/p/locations/{region}"
    op = await send(cloud, cloud_settings, "POST", f"{base}/builds", body=json.dumps(body).encode())
    build_id = op["metadata"]["build"]["id"]
    got = await send(cloud, cloud_settings, "GET", f"{base}/builds/{build_id}")
    assert got["status"] == "QUEUED"
    cancelled = await send(cloud, cloud_settings, "POST", f"{base}/builds/{build_id}:cancel")
    assert cancelled["status"] == "CANCELLED"
    ended = await send(cloud, cloud_settings, "GET", f"{base}/operations/{build_id}")
    assert ended["done"] is True
    assert ended["error"]["code"] == 1


async def test_a_key_without_a_prefix_sees_no_function(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, None)
    listed = await send(
        cloud,
        cloud_settings,
        "GET",
        f"/v2/projects/p/locations/{cloud_settings.cloud_region}/functions",
    )
    assert listed == {"functions": [], "unreachable": []}


async def test_another_location_is_not_found(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", "/v2/projects/p/locations/mars-1/functions/fn-one")
    assert refused.value.status == 404


async def test_a_name_outside_the_prefix_is_refused(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "GET",
            f"/v2/projects/p/locations/{cloud_settings.cloud_region}/functions/other-one",
        )
    assert refused.value.status == 403


async def reply_of(
    app: FastAPI, settings: Settings, method: str, raw: str, body: bytes = b""
) -> Response:
    """The reply itself, for a call whose answer is not JSON, such as an archive."""
    request = Request(
        method=method, raw_path=raw, query="", headers={}, body=body, request_id="test"
    )
    async with app.state.sessions.begin() as session:
        call = Call(request, session, settings, datetime.now(UTC), app.state.sessions, None)
        return await router.answer(call)


async def test_an_upload_url_is_refused_without_a_prefix_the_switch_or_an_unbuilt_option(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    region = cloud_settings.cloud_region
    path = f"/v2/projects/p/locations/{region}/functions:generateUploadUrl"
    as_key(monkeypatch, None)
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", path, body=b"{}")
    assert refused.value.status == 403
    as_key(monkeypatch, "fn-")
    for body in (b'{"kmsKeyName": "k"}', b'{"environment": "GEN_1"}'):
        with pytest.raises(Refused) as refused:
            await send(cloud, cloud_settings, "POST", path, body=body)
        assert refused.value.code == "UNIMPLEMENTED"
    monkeypatch.delenv("GOOGLE_FUNCTIONS_ENABLED", raising=False)
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", path, body=b"{}")
    assert refused.value.code == "FAILED_PRECONDITION"


async def test_an_archive_is_sent_once_read_back_and_checked_for_size(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    region = cloud_settings.cloud_region
    token = await upload(cloud, cloud_settings, region)
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", TOKEN_PATH + token, body=b"again")
    assert refused.value.status == 400
    read = await reply_of(cloud, cloud_settings, "GET", TOKEN_PATH + token)
    assert bytes(read.body) == b"zip-bytes"
    assert read.media_type == "application/zip"
    made = await send(
        cloud,
        cloud_settings,
        "POST",
        f"/v2/projects/p/locations/{region}/functions:generateUploadUrl",
        body=b"{}",
    )
    fresh = made["storageSource"]["object"]
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", TOKEN_PATH + fresh, body=b"")
    assert refused.value.status == 400
    with pytest.raises(Refused) as refused:
        await reply_of(cloud, cloud_settings, "GET", TOKEN_PATH + fresh)
    assert refused.value.status == 404
    monkeypatch.setenv("GOOGLE_FUNCTIONS_MAX_SOURCE_MB", "1")
    made = await send(
        cloud,
        cloud_settings,
        "POST",
        f"/v2/projects/p/locations/{region}/functions:generateUploadUrl",
        body=b"{}",
    )
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "PUT",
            TOKEN_PATH + made["storageSource"]["object"],
            body=b"x" * (1024 * 1024 + 1),
        )
    assert refused.value.status == 413


async def test_a_download_link_is_given_for_a_deployed_function_and_an_archive_is_used_once(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    region = cloud_settings.cloud_region
    base = f"/v2/projects/p/locations/{region}"
    token = await upload(cloud, cloud_settings, region)
    await send(
        cloud,
        cloud_settings,
        "POST",
        f"{base}/functions",
        "functionId=fn-one",
        function_body(token),
    )
    link = await send(cloud, cloud_settings, "POST", f"{base}/functions/fn-one:generateDownloadUrl")
    assert link["downloadUrl"].endswith(f"{TOKEN_PATH}{token}")
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{base}/functions",
            "functionId=fn-two",
            function_body(token),
        )
    assert refused.value.status == 400
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{base}/functions/fn-nine:generateDownloadUrl")
    assert refused.value.status == 404


async def test_a_deployed_function_is_patched_only_when_it_is_idle_and_in_its_fields(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    region = cloud_settings.cloud_region
    base = f"/v2/projects/p/locations/{region}"
    token = await upload(cloud, cloud_settings, region)
    await send(
        cloud,
        cloud_settings,
        "POST",
        f"{base}/functions",
        "functionId=fn-one",
        function_body(token),
    )
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PATCH", f"{base}/functions/fn-one", body=b"{}")
    assert refused.value.status == 400
    async with cloud.state.sessions.begin() as session:
        row = await store.function_row(session, "p", region, "fn-one")
        assert row is not None
        row.state = "ACTIVE"
    for query, body, code in (
        ("updateMask=buildConfig.runtime", b"{}", "UNIMPLEMENTED"),
        ("updateMask=entryPoint", b"{}", "UNIMPLEMENTED"),
    ):
        with pytest.raises(Refused) as refused:
            await send(cloud, cloud_settings, "PATCH", f"{base}/functions/fn-one", query, body)
        assert refused.value.code == code
    op = await send(
        cloud,
        cloud_settings,
        "PATCH",
        f"{base}/functions/fn-one",
        "updateMask=description",
        b'{"description": "new words"}',
    )
    assert op["done"] is False
    got = await send(cloud, cloud_settings, "GET", f"{base}/functions/fn-one")
    assert got["description"] == "new words"


async def test_the_function_list_pages_and_refuses_filters_and_orders(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    region = cloud_settings.cloud_region
    base = f"/v2/projects/p/locations/{region}"
    for name in ("fn-one", "fn-two"):
        token = await upload(cloud, cloud_settings, region)
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{base}/functions",
            f"functionId={name}",
            function_body(token),
        )
    first = await send(cloud, cloud_settings, "GET", f"{base}/functions", "pageSize=1")
    assert len(first["functions"]) == 1
    second = await send(
        cloud,
        cloud_settings,
        "GET",
        f"{base}/functions",
        f"pageSize=1&pageToken={first['nextPageToken']}",
    )
    assert len(second["functions"]) == 1
    for query in ("filter=x", "orderBy=name"):
        with pytest.raises(Refused) as refused:
            await send(cloud, cloud_settings, "GET", f"{base}/functions", query)
        assert refused.value.code == "UNIMPLEMENTED"
    as_key(monkeypatch, None)
    assert await send(cloud, cloud_settings, "GET", f"{base}/functions") == {
        "functions": [],
        "unreachable": [],
    }


async def test_the_runtimes_and_the_operations_are_listed_and_the_rest_is_refused(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    region = cloud_settings.cloud_region
    base = f"/v2/projects/p/locations/{region}"
    runtimes = await send(cloud, cloud_settings, "GET", f"{base}/runtimes")
    assert [item["name"] for item in runtimes["runtimes"]] == ["python312"]
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", f"{base}/runtimes", "filter=x")
    assert refused.value.code == "UNIMPLEMENTED"
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{base}/runtimes")
    assert refused.value.status == 404
    token = await upload(cloud, cloud_settings, region)
    op = await send(
        cloud,
        cloud_settings,
        "POST",
        f"{base}/functions",
        "functionId=fn-one",
        function_body(token),
    )
    op_id = op["name"].rsplit("/", 1)[1]
    listed = await send(cloud, cloud_settings, "GET", f"{base}/operations")
    assert listed["operations"]
    assert (await send(cloud, cloud_settings, "GET", f"{base}/operations/{op_id}"))["name"] == op[
        "name"
    ]
    for method, path in (
        ("GET", f"{base}/operations/{op_id}/extra"),
        ("POST", f"{base}/operations"),
        ("GET", f"{base}/functions/fn-one:unknownVerb"),
        ("POST", f"{base}/functions/fn-one:getIamPolicy"),
        ("POST", f"{base}/functions/fn-one:detachFunction"),
    ):
        with pytest.raises(Refused) as refused:
            await send(cloud, cloud_settings, method, path)
        assert refused.value.status in (404, 501)


async def fresh_token(
    cloud: FastAPI, settings: Settings, region: str, path: str = "functions"
) -> str:
    made = await send(
        cloud,
        settings,
        "POST",
        f"/v2/projects/p/locations/{region}/{path}:generateUploadUrl",
        body=b"{}",
    )
    return str(made["storageSource"]["object"])


async def test_an_archive_must_be_sent_and_of_this_place_and_not_expired(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    region = cloud_settings.cloud_region
    base = f"/v2/projects/p/locations/{region}"
    unsent = await fresh_token(cloud, cloud_settings, region)
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{base}/functions",
            "functionId=fn-one",
            function_body(unsent),
        )
    assert refused.value.status == 400
    elsewhere = await upload(cloud, cloud_settings, region)
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"/v2/projects/q/locations/{region}/functions",
            "functionId=fn-one",
            function_body(elsewhere),
        )
    assert refused.value.status == 400
    expired = await upload(cloud, cloud_settings, region)
    async with cloud.state.sessions.begin() as session:
        row = await store.upload_row(session, expired)
        assert row is not None
        row.expires_at = datetime(2000, 1, 1, tzinfo=UTC)
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{base}/functions",
            "functionId=fn-one",
            function_body(expired),
        )
    assert refused.value.status == 400
    late = await fresh_token(cloud, cloud_settings, region)
    async with cloud.state.sessions.begin() as session:
        row = await store.upload_row(session, late)
        assert row is not None
        row.expires_at = datetime(2000, 1, 1, tzinfo=UTC)
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", TOKEN_PATH + late, body=b"zip-bytes")
    assert refused.value.status == 404


async def test_a_function_archive_that_is_gone_has_no_download_link(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    region = cloud_settings.cloud_region
    base = f"/v2/projects/p/locations/{region}"
    token = await upload(cloud, cloud_settings, region)
    await send(
        cloud,
        cloud_settings,
        "POST",
        f"{base}/functions",
        "functionId=fn-one",
        function_body(token),
    )
    async with cloud.state.sessions.begin() as session:
        row = await store.upload_row(session, token)
        assert row is not None
        row.data = None
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{base}/functions/fn-one:generateDownloadUrl")
    assert refused.value.status == 404


async def test_the_operations_are_paged_and_filtered_and_none_are_shown_without_a_prefix(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    as_key(monkeypatch, "fn-")
    region = cloud_settings.cloud_region
    base = f"/v2/projects/p/locations/{region}"
    for name in ("fn-one", "fn-two"):
        token = await upload(cloud, cloud_settings, region)
        await send(
            cloud,
            cloud_settings,
            "POST",
            f"{base}/functions",
            f"functionId={name}",
            function_body(token),
        )
    first = await send(cloud, cloud_settings, "GET", f"{base}/operations", "pageSize=1")
    assert len(first["operations"]) == 1
    assert "nextPageToken" in first
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", f"{base}/operations", "filter=done")
    assert refused.value.code == "UNIMPLEMENTED"
    as_key(monkeypatch, None)
    assert await send(cloud, cloud_settings, "GET", f"{base}/operations") == {"operations": []}


async def test_a_global_build_takes_an_archive_sent_to_a_region(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    """Cloud Build is global, so a build in `global` takes an archive sent to any region of the
    project, and its operation says its message type."""
    as_key(monkeypatch, "fn-")
    token = await upload(cloud, cloud_settings, cloud_settings.cloud_region)
    body = {
        "source": {"storageSource": {"object": token}},
        "steps": [{"name": "alpine:3.20", "args": ["echo"]}],
    }
    base = "/v1/projects/p/locations/global"
    op = await send(cloud, cloud_settings, "POST", f"{base}/builds", body=json.dumps(body).encode())
    assert op["metadata"]["@type"].endswith("google.devtools.cloudbuild.v1.BuildOperationMetadata")
    build_id = op["metadata"]["build"]["id"]
    cancelled = await send(cloud, cloud_settings, "POST", f"{base}/builds/{build_id}:cancel")
    assert cancelled["status"] == "CANCELLED"


async def test_an_upload_url_has_no_generation_yet(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch, on: None
) -> None:
    """Google sends a generation as a number; none exists before the upload, so it is left out."""
    as_key(monkeypatch, "fn-")
    region = cloud_settings.cloud_region
    made = await send(
        cloud,
        cloud_settings,
        "POST",
        f"/v2/projects/p/locations/{region}/functions:generateUploadUrl",
        body=b"{}",
    )
    assert "generation" not in made["storageSource"]
    assert made["storageSource"]["object"]
