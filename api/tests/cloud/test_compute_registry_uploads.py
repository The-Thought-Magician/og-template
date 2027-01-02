"""The OCI data plane through its own door, with the database: upload sessions, digests, mounts,
manifests, tags, names
and prefixes. Each call is one HTTP request to `registry_serve.serve` and one transaction.

The server does not claim the data plane until the join adds it, so a small app stands in front of
`serve` here.
"""

import base64
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.exc import DataError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from app.cloud import auth
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.compute import registry_oci, registry_serve
from app.cloud.compute import registry_store as store
from app.cloud.compute.registry_oci_base import Ctx, digest_of
from app.cloud.compute.registry_oci_manifests import catalog
from app.cloud.compute.registry_tokens import ACTIONS, Grant, issue
from app.cloud.compute.settings_registry import registry_settings
from app.cloud.compute.tables_registry import RegistryUpload
from app.config import Settings

KEY = "test-key"
TEAM = "team/app"
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
OCI_INDEX = "application/vnd.oci.image.index.v1+json"
MB = 1024 * 1024


@pytest.fixture
async def reg(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setenv("REGISTRY_ENABLED", "true")
    monkeypatch.setenv("REGISTRY_MAX_BLOB_MB", "1")
    registry_settings.cache_clear()
    sessions = cloud.state.sessions
    async with sessions.begin() as session:
        for name, config in (
            ("team/app", {}),
            ("team/other", {}),
            ("team/locked", {"immutable_tags": True}),
            ("secret/db", {}),
        ):
            await store.create_repo(session, name, "oracle", KEY, config, 200)
        token, _ = await issue(
            session, key_id=KEY, cloud="oracle", prefix="team/", now=datetime.now(UTC), hours=12
        )

    async def handle(request: Request) -> Response:
        return await registry_serve.serve(request, "req-test", sessions, cloud_settings)

    methods = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"]
    app = Starlette(routes=[Route("/{path:path}", handle, methods=methods)])
    basic = base64.b64encode(f"user:{token}".encode()).decode()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"authorization": f"Basic {basic}"},
    ) as client:
        yield client
    registry_settings.cache_clear()


def code_of(response: httpx.Response) -> str:
    return response.json()["errors"][0]["code"]


async def start(reg: httpx.AsyncClient, repo: str = TEAM, image: str = "") -> str:
    """Opens an upload and returns its path."""
    path = f"/v2/{repo}{'/' + image if image else ''}/blobs/uploads/"
    response = await reg.post(path)
    assert response.status_code == 202
    upload = response.headers["Docker-Upload-UUID"]
    return f"/v2/{repo}{'/' + image if image else ''}/blobs/uploads/{upload}"


async def test_chunks_join_in_order_and_the_digest_of_all_of_them_is_checked(
    reg: httpx.AsyncClient,
) -> None:
    url = await start(reg)
    assert (
        await reg.patch(url, content=b"hello", headers={"content-range": "0-4"})
    ).status_code == 202
    assert (
        await reg.patch(url, content=b" world", headers={"content-range": "5-10"})
    ).status_code == 202
    status = await reg.get(url)
    assert status.status_code == 204 and status.headers["Range"] == "0-10"
    done = await reg.put(url, params={"digest": digest_of(b"hello world")})
    assert done.status_code == 201
    assert done.headers["Docker-Content-Digest"] == digest_of(b"hello world")
    got = await reg.get(f"/v2/{TEAM}/blobs/{digest_of(b'hello world')}")
    assert got.status_code == 200 and got.content == b"hello world"


async def test_a_chunk_that_does_not_follow_the_last_one_is_refused(reg: httpx.AsyncClient) -> None:
    url = await start(reg)
    await reg.patch(url, content=b"abc", headers={"content-range": "0-2"})
    late = await reg.patch(url, content=b"xyz", headers={"content-range": "9-11"})
    assert late.status_code == 416
    assert code_of(late) == "BLOB_UPLOAD_INVALID"
    assert (await reg.get(url)).headers["Range"] == "0-2"


async def test_a_wrong_digest_at_the_end_keeps_no_blob_and_leaves_the_upload_open(
    reg: httpx.AsyncClient,
) -> None:
    url = await start(reg)
    await reg.patch(url, content=b"abc", headers={"content-range": "0-2"})
    wrong = await reg.put(url, params={"digest": digest_of(b"other")})
    assert wrong.status_code == 400 and code_of(wrong) == "DIGEST_INVALID"
    assert (await reg.get(f"/v2/{TEAM}/blobs/{digest_of(b'abc')}")).status_code == 404
    assert (await reg.get(url)).status_code == 204


async def test_a_monolithic_post_checks_its_digest(reg: httpx.AsyncClient) -> None:
    wrong = await reg.post(
        f"/v2/{TEAM}/blobs/uploads/", params={"digest": digest_of(b"x")}, content=b"y"
    )
    assert wrong.status_code == 400 and code_of(wrong) == "DIGEST_INVALID"
    good = await reg.post(
        f"/v2/{TEAM}/blobs/uploads/", params={"digest": digest_of(b"y")}, content=b"y"
    )
    assert good.status_code == 201


async def test_a_bad_digest_text_is_refused_before_any_row_is_read(reg: httpx.AsyncClient) -> None:
    response = await reg.get(f"/v2/{TEAM}/blobs/sha256:ABC")
    assert response.status_code == 400 and code_of(response) == "DIGEST_INVALID"


async def test_an_upload_begun_for_one_image_is_unknown_under_another(
    reg: httpx.AsyncClient,
) -> None:
    url = await start(reg, image="x")
    other = url.replace("/x/blobs/", "/y/blobs/")
    response = await reg.get(other)
    assert response.status_code == 404 and code_of(response) == "BLOB_UPLOAD_UNKNOWN"


async def test_an_upload_id_that_is_not_a_uuid_is_unknown(reg: httpx.AsyncClient) -> None:
    response = await reg.get(f"/v2/{TEAM}/blobs/uploads/not-a-uuid")
    assert response.status_code == 404 and code_of(response) == "BLOB_UPLOAD_UNKNOWN"


async def test_a_blob_that_grows_past_the_cap_is_refused_as_it_grows(
    reg: httpx.AsyncClient,
) -> None:
    url = await start(reg)
    big = b"a" * MB
    assert (
        await reg.patch(url, content=big, headers={"content-range": f"0-{MB - 1}"})
    ).status_code == 202
    over = await reg.patch(url, content=b"b", headers={"content-range": f"{MB}-{MB}"})
    assert over.status_code == 413 and code_of(over) == "SIZE_INVALID"


async def test_a_cancelled_upload_is_gone(reg: httpx.AsyncClient) -> None:
    url = await start(reg)
    assert (await reg.delete(url)).status_code == 204
    assert (await reg.get(url)).status_code == 404


async def test_a_mount_from_a_repository_the_key_may_not_read_starts_an_upload(
    reg: httpx.AsyncClient,
) -> None:
    digest = digest_of(b"shared")
    response = await reg.post(
        f"/v2/{TEAM}/blobs/uploads/", params={"mount": digest, "from": "elsewhere/repo"}
    )
    assert response.status_code == 202
    assert "Docker-Upload-UUID" in response.headers


async def test_a_mount_of_a_blob_the_source_does_not_have_starts_an_upload(
    reg: httpx.AsyncClient,
) -> None:
    response = await reg.post(
        f"/v2/{TEAM}/blobs/uploads/", params={"mount": digest_of(b"nothing"), "from": "team/other"}
    )
    assert response.status_code == 202


async def test_a_mount_of_a_readable_blob_links_it_without_bytes(reg: httpx.AsyncClient) -> None:
    digest = digest_of(b"shared")
    put = await reg.post(
        "/v2/team/other/blobs/uploads/", params={"digest": digest}, content=b"shared"
    )
    assert put.status_code == 201
    mounted = await reg.post(
        f"/v2/{TEAM}/blobs/uploads/", params={"mount": digest, "from": "team/other"}
    )
    assert mounted.status_code == 201
    got = await reg.get(f"/v2/{TEAM}/blobs/{digest}")
    assert got.status_code == 200 and got.content == b"shared"


async def test_an_upload_idle_for_longer_than_the_limit_is_dropped_by_the_next_start(
    reg: httpx.AsyncClient, cloud: FastAPI
) -> None:
    old_id = str(uuid.uuid4())
    three_days = timedelta(days=3)
    async with cloud.state.sessions.begin() as session:
        row = await store.repo_named(session, TEAM)
        assert row is not None
        await store.start_upload(
            session, row, "", old_id, datetime.now(UTC) - three_days, timedelta(hours=24)
        )
    assert (await reg.get(f"/v2/{TEAM}/blobs/uploads/{old_id}")).status_code == 204
    # A new upload starts now, and its start drops every upload idle for longer than the limit.
    await reg.post(f"/v2/{TEAM}/blobs/uploads/")
    assert (await reg.get(f"/v2/{TEAM}/blobs/uploads/{old_id}")).status_code == 404
    async with cloud.state.sessions.begin() as session:
        left = await session.scalar(select(RegistryUpload.id).where(RegistryUpload.id == old_id))
    assert left is None


async def test_a_malformed_manifest_is_refused_with_the_spec_code(reg: httpx.AsyncClient) -> None:
    body = json.dumps({"config": "not an object", "layers": []}).encode()
    response = await reg.put(
        f"/v2/{TEAM}/manifests/v1", content=body, headers={"content-type": OCI_MANIFEST}
    )
    assert response.status_code == 400 and code_of(response) == "MANIFEST_INVALID"
    layers = json.dumps({"config": {"digest": digest_of(b"c")}, "layers": ["x"]}).encode()
    response = await reg.put(
        f"/v2/{TEAM}/manifests/v2", content=layers, headers={"content-type": OCI_MANIFEST}
    )
    assert code_of(response) == "MANIFEST_INVALID"


async def test_an_index_entry_with_a_digest_that_is_not_text_names_no_manifest(
    reg: httpx.AsyncClient,
) -> None:
    index = json.dumps({"manifests": [{"digest": 5}]}).encode()
    response = await reg.put(
        f"/v2/{TEAM}/manifests/v1", content=index, headers={"content-type": OCI_INDEX}
    )
    assert response.status_code == 400 and code_of(response) == "MANIFEST_BLOB_UNKNOWN"


async def test_a_manifest_put_by_digest_must_match_its_bytes(reg: httpx.AsyncClient) -> None:
    body = b'{"config": {}, "layers": []}'
    response = await reg.put(
        f"/v2/{TEAM}/manifests/{digest_of(b'other')}",
        content=body,
        headers={"content-type": OCI_MANIFEST},
    )
    assert response.status_code == 400 and code_of(response) == "DIGEST_INVALID"


async def _image(reg: httpx.AsyncClient, repo: str, extra: bytes, tag: str) -> httpx.Response:
    config = b"config" + extra
    await reg.post(
        f"/v2/{repo}/blobs/uploads/", params={"digest": digest_of(config)}, content=config
    )
    doc = {
        "schemaVersion": 2,
        "mediaType": OCI_MANIFEST,
        "config": {"digest": digest_of(config), "size": len(config)},
        "layers": [],
    }
    return await reg.put(
        f"/v2/{repo}/manifests/{tag}",
        content=json.dumps(doc).encode(),
        headers={"content-type": OCI_MANIFEST},
    )


async def test_a_tag_of_an_immutable_repository_cannot_move(reg: httpx.AsyncClient) -> None:
    assert (await _image(reg, "team/locked", b"1", "v1")).status_code == 201
    moved = await _image(reg, "team/locked", b"2", "v1")
    assert moved.status_code == 409 and code_of(moved) == "DENIED"


async def test_a_tag_of_a_mutable_repository_moves(reg: httpx.AsyncClient) -> None:
    assert (await _image(reg, TEAM, b"1", "v1")).status_code == 201
    assert (await _image(reg, TEAM, b"2", "v1")).status_code == 201


async def test_a_repository_outside_the_key_prefix_is_denied(reg: httpx.AsyncClient) -> None:
    response = await reg.get("/v2/secret/db/tags/list")
    assert response.status_code == 403 and code_of(response) == "DENIED"


async def test_a_name_with_capitals_is_refused(reg: httpx.AsyncClient) -> None:
    response = await reg.get("/v2/Team/app/tags/list")
    assert response.status_code == 400 and code_of(response) == "NAME_INVALID"


async def test_a_call_without_a_token_is_unauthorized(reg: httpx.AsyncClient) -> None:
    response = await reg.get("/v2/team/app/tags/list", headers={"authorization": ""})
    assert response.status_code == 401 and code_of(response) == "UNAUTHORIZED"
    assert response.headers["WWW-Authenticate"] == 'Basic realm="registry"'


async def test_the_catalog_lists_only_the_names_under_the_prefix(reg: httpx.AsyncClient) -> None:
    response = await reg.get("/v2/_catalog")
    assert response.status_code == 200
    assert response.json()["repositories"] == ["team/app", "team/locked", "team/other"]


async def test_the_root_answers_and_a_post_to_it_is_not_served(reg: httpx.AsyncClient) -> None:
    assert (await reg.get("/v2/")).status_code == 200
    assert (await reg.head("/v2")).status_code == 200
    response = await reg.post("/v2/")
    assert response.status_code == 404 and code_of(response) == "UNSUPPORTED"


async def test_a_registry_that_is_off_refuses_every_call(
    reg: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REGISTRY_ENABLED", "false")
    registry_settings.cache_clear()
    response = await reg.get(f"/v2/{TEAM}/tags/list")
    assert response.status_code == 404
    assert "off" in response.json()["errors"][0]["message"]


async def test_tags_and_the_catalog_page_by_n_and_last(reg: httpx.AsyncClient) -> None:
    for tag in ("v1", "v2", "v3"):
        assert (await _image(reg, TEAM, tag.encode(), tag)).status_code == 201
    first = await reg.get(f"/v2/{TEAM}/tags/list", params={"n": "2"})
    assert first.json() == {"name": TEAM, "tags": ["v1", "v2"]}
    assert first.headers["Link"] == f'</v2/{TEAM}/tags/list?n=2&last=v2>; rel="next"'
    second = await reg.get(f"/v2/{TEAM}/tags/list", params={"n": "2", "last": "v2"})
    assert second.json()["tags"] == ["v3"] and "Link" not in second.headers
    catalog = await reg.get("/v2/_catalog", params={"n": "1"})
    assert catalog.json() == {"repositories": ["team/app"]}
    assert catalog.headers["Link"] == '</v2/_catalog?n=1&last=team/app>; rel="next"'


async def test_a_page_size_must_be_a_positive_ascii_number(reg: httpx.AsyncClient) -> None:
    for bad in ("0", "many", "\u00b2"):
        response = await reg.get(f"/v2/{TEAM}/tags/list", params={"n": bad})
        assert response.status_code == 400 and code_of(response) == "UNSUPPORTED"


async def test_tags_of_an_unknown_repository_and_a_tag_post_are_refused(
    reg: httpx.AsyncClient,
) -> None:
    unknown = await reg.get("/v2/team/nothing/tags/list")
    assert unknown.status_code == 404 and code_of(unknown) == "NAME_UNKNOWN"
    posted = await reg.post(f"/v2/{TEAM}/tags/list")
    assert posted.status_code == 404 and code_of(posted) == "UNSUPPORTED"


async def test_a_manifest_is_read_by_digest_or_tag_with_or_without_its_body(
    reg: httpx.AsyncClient,
) -> None:
    digest = (await _image(reg, TEAM, b"m", "v1")).headers["Docker-Content-Digest"]
    by_tag = await reg.get(f"/v2/{TEAM}/manifests/v1")
    assert by_tag.status_code == 200 and by_tag.headers["Docker-Content-Digest"] == digest
    assert by_tag.headers["Content-Type"].startswith(OCI_MANIFEST)
    assert json.loads(by_tag.content)["mediaType"] == OCI_MANIFEST
    by_digest = await reg.head(f"/v2/{TEAM}/manifests/{digest}")
    assert by_digest.status_code == 200 and by_digest.content == b""
    assert by_digest.headers["Docker-Content-Digest"] == digest
    missing = await reg.get(f"/v2/{TEAM}/manifests/v9")
    assert missing.status_code == 404 and code_of(missing) == "MANIFEST_UNKNOWN"


async def test_a_manifest_is_deleted_by_digest_and_not_by_tag(reg: httpx.AsyncClient) -> None:
    digest = (await _image(reg, TEAM, b"d", "v1")).headers["Docker-Content-Digest"]
    by_tag = await reg.delete(f"/v2/{TEAM}/manifests/v1")
    assert by_tag.status_code == 400 and code_of(by_tag) == "UNSUPPORTED"
    deleted = await reg.delete(f"/v2/{TEAM}/manifests/{digest}")
    assert deleted.status_code == 202
    assert (await reg.get(f"/v2/{TEAM}/manifests/{digest}")).status_code == 404


async def test_a_manifest_put_by_digest_and_with_a_bad_reference(reg: httpx.AsyncClient) -> None:
    body = await _unlinked_image(reg, TEAM)
    digest = digest_of(body)
    by_digest = await reg.put(
        f"/v2/{TEAM}/manifests/{digest}", content=body, headers={"content-type": OCI_MANIFEST}
    )
    assert by_digest.status_code == 201 and by_digest.headers["Docker-Content-Digest"] == digest
    bad_tag = await reg.put(f"/v2/{TEAM}/manifests/-bad", content=body)
    assert bad_tag.status_code == 400 and code_of(bad_tag) == "TAG_INVALID"


async def test_a_manifest_with_a_media_type_parameter_is_stored(reg: httpx.AsyncClient) -> None:
    body = await _unlinked_image(reg, TEAM)
    response = await reg.put(
        f"/v2/{TEAM}/manifests/v1",
        content=body,
        headers={"content-type": f"{OCI_MANIFEST}; charset=utf-8"},
    )
    assert response.status_code == 201


async def test_a_manifest_of_an_unknown_kind_or_above_the_cap_is_refused(
    reg: httpx.AsyncClient,
) -> None:
    unknown = await reg.put(
        f"/v2/{TEAM}/manifests/v1",
        content=b'{"schemaVersion": 1}',
        headers={"content-type": "application/vnd.docker.distribution.manifest.v1+prettyjws"},
    )
    assert unknown.status_code == 400 and code_of(unknown) == "MANIFEST_INVALID"
    huge = await reg.put(
        f"/v2/{TEAM}/manifests/v1",
        content=b" " * (4096 * 1024 + 1),
        headers={"content-type": OCI_MANIFEST},
    )
    assert huge.status_code == 413 and code_of(huge) == "SIZE_INVALID"


async def _unlinked_image(reg: httpx.AsyncClient, repo: str) -> bytes:
    """An image whose config blob is in the repository, so its manifest may be put."""
    config = b"config for a put"
    await reg.post(
        f"/v2/{repo}/blobs/uploads/", params={"digest": digest_of(config)}, content=config
    )
    doc = {"config": {"digest": digest_of(config)}, "layers": []}
    return json.dumps(doc).encode()


async def test_a_blob_is_read_headed_and_deleted_by_its_repository(reg: httpx.AsyncClient) -> None:
    data = b"blob-bytes"
    digest = digest_of(data)
    await reg.post(f"/v2/{TEAM}/blobs/uploads/", params={"digest": digest}, content=data)
    head = await reg.head(f"/v2/{TEAM}/blobs/{digest}")
    assert head.status_code == 200 and head.content == b""
    assert head.headers["Docker-Content-Digest"] == digest
    deleted = await reg.delete(f"/v2/{TEAM}/blobs/{digest}")
    assert deleted.status_code == 202
    gone = await reg.get(f"/v2/{TEAM}/blobs/{digest}")
    assert gone.status_code == 404 and code_of(gone) == "BLOB_UNKNOWN"
    again = await reg.delete(f"/v2/{TEAM}/blobs/{digest}")
    assert again.status_code == 404


async def test_a_monolithic_blob_above_the_cap_is_refused(reg: httpx.AsyncClient) -> None:
    big = b"a" * (MB + 1)
    response = await reg.post(
        f"/v2/{TEAM}/blobs/uploads/", params={"digest": digest_of(big)}, content=big
    )
    assert response.status_code == 413 and code_of(response) == "SIZE_INVALID"


async def test_a_mount_from_a_name_that_is_not_valid_is_refused(reg: httpx.AsyncClient) -> None:
    response = await reg.post(
        f"/v2/{TEAM}/blobs/uploads/", params={"mount": digest_of(b"x"), "from": "BAD"}
    )
    assert response.status_code == 400 and code_of(response) == "NAME_INVALID"


async def test_a_chunk_without_a_range_is_kept_and_a_bad_range_is_refused(
    reg: httpx.AsyncClient,
) -> None:
    url = await start(reg)
    kept = await reg.patch(url, content=b"x")
    assert kept.status_code == 202 and kept.headers["Range"] == "0-0"
    bad = await reg.patch(url, content=b"y", headers={"content-range": "bytes 1-2"})
    assert bad.status_code == 416 and code_of(bad) == "BLOB_UPLOAD_INVALID"


async def test_an_upload_ended_without_a_digest_or_above_the_cap_is_refused(
    reg: httpx.AsyncClient,
) -> None:
    url = await start(reg)
    no_digest = await reg.put(url, content=b"x")
    assert no_digest.status_code == 400 and code_of(no_digest) == "DIGEST_INVALID"
    big = b"a" * (MB + 1)
    too_big = await reg.put(url, params={"digest": digest_of(big)}, content=big)
    assert too_big.status_code == 413 and code_of(too_big) == "SIZE_INVALID"


async def test_a_method_the_route_does_not_serve_is_refused(reg: httpx.AsyncClient) -> None:
    url = await start(reg)
    posted = await reg.post(url)
    assert posted.status_code == 405 and code_of(posted) == "UNSUPPORTED"
    blob = await reg.post(f"/v2/{TEAM}/blobs/{digest_of(b'x')}")
    assert blob.status_code == 405
    manifest = await reg.patch(f"/v2/{TEAM}/manifests/v1")
    assert manifest.status_code == 405
    listed = await reg.get(f"/v2/{TEAM}/blobs/uploads/")
    assert listed.status_code == 404 and code_of(listed) == "UNSUPPORTED"
    unknown = await reg.get(f"/v2/{TEAM}/tags/list/extra")
    assert unknown.status_code == 404 and code_of(unknown) == "UNSUPPORTED"


async def test_a_repository_of_another_cloud_is_denied_to_this_key(
    reg: httpx.AsyncClient, cloud: FastAPI
) -> None:
    async with cloud.state.sessions.begin() as session:
        await store.create_repo(session, "team/ecr", "amazon", KEY, {}, 200)
    response = await reg.get("/v2/team/ecr/tags/list")
    assert response.status_code == 403 and code_of(response) == "DENIED"


async def test_a_google_access_token_is_checked_by_the_google_sign_in(
    reg: httpx.AsyncClient, cloud: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with cloud.state.sessions.begin() as session:
        await store.create_repo(session, "team/gapp", "google", KEY, {}, 200)

    def accept(prefix: str | None) -> object:
        async def fake(call: Call, api: str) -> Caller:
            assert api == "artifactregistry" and call.request.headers["authorization"].startswith(
                "Bearer "
            )
            return Caller(
                key_id="g-key", queue_prefix=None, group_prefix=None, registry_prefix=prefix
            )

        return fake

    basic = base64.b64encode(b"oauth2accesstoken:ya29.token").decode()
    headers = {"authorization": f"Basic {basic}"}
    monkeypatch.setattr(auth, "google_caller", accept("team/"))
    accepted = await reg.get("/v2/team/gapp/tags/list", headers=headers)
    assert accepted.status_code == 200 and accepted.json()["tags"] == []
    monkeypatch.setattr(auth, "google_caller", accept(None))
    no_prefix = await reg.get("/v2/team/gapp/tags/list", headers=headers)
    assert no_prefix.status_code == 401 and code_of(no_prefix) == "UNAUTHORIZED"

    async def refuse(call: Call, api: str) -> Caller:
        raise Refused("Unauthorized", "no", 401)

    monkeypatch.setattr(auth, "google_caller", refuse)
    refused = await reg.get("/v2/team/gapp/tags/list", headers=headers)
    assert refused.status_code == 401


async def test_an_error_in_a_route_is_rendered_in_the_spec_form(
    reg: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def crash(ctx: object, request: object) -> object:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(registry_oci, "_dispatch", crash)
    failed = await reg.get(f"/v2/{TEAM}/tags/list")
    assert failed.status_code == 500 and "secret detail" not in failed.text

    async def bad_value(ctx: object, request: object) -> object:
        raise DataError("SELECT", {}, Exception("nul"))

    monkeypatch.setattr(registry_oci, "_dispatch", bad_value)
    bad = await reg.get(f"/v2/{TEAM}/tags/list")
    assert bad.status_code == 400 and code_of(bad) == "NAME_INVALID"

    async def refused(ctx: object, request: object) -> object:
        raise Refused("Code", "plain words", 418)

    monkeypatch.setattr(registry_oci, "_dispatch", refused)
    teapot = await reg.get(f"/v2/{TEAM}/tags/list")
    assert teapot.status_code == 418 and teapot.json()["errors"][0]["message"] == "plain words"


async def test_a_catalog_for_a_grant_with_no_prefix_lists_nothing(cloud: FastAPI) -> None:
    grant = Grant(KEY, "oracle", "", ACTIONS)
    now = datetime.now(UTC)
    async with cloud.state.sessions.begin() as session:
        ctx = Ctx(session, grant, registry_settings(), now, "http://test")
        response = await catalog(ctx, None, None)
    assert json.loads(bytes(response.body)) == {"repositories": []}
