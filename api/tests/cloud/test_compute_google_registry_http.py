"""Artifact Registry's Docker repositories, images, packages and tags, through
`google_registry.answer` with the database. Only the Google sign-in is stubbed, and the registry's
settings are set for each test."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from starlette.responses import Response

from app.cloud.call import Call, Refused, Request
from app.cloud.compute import google_registry
from app.cloud.compute.settings_registry import RegistrySettings
from app.cloud.compute.tables_registry import RegistryManifest, RegistryRepository, RegistryTag
from app.config import Settings

BASE = "/v1/projects/p1/locations/us/repositories"
REPO = f"{BASE}/r1"
DIGEST = "sha256:" + "a" * 64
NEXT = "sha256:" + "b" * 64
IMAGE = "team/api"
VERSION = f"projects/p1/locations/us/repositories/r1/packages/team%2Fapi/versions/{DIGEST}"


def json_of(response: Response) -> Any:
    return json.loads(bytes(response.body))


@pytest.fixture
async def registry(cloud: FastAPI, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FastAPI]:
    """The registry on, for a key whose prefix is `p1/`."""
    settings = RegistrySettings(registry_enabled=True)
    monkeypatch.setattr(google_registry, "registry_settings", lambda: settings)

    async def caller(call: Call, service: str) -> SimpleNamespace:
        return SimpleNamespace(key_id="key-1", registry_prefix="p1/")

    monkeypatch.setattr(google_registry.auth, "google_caller", caller)
    yield cloud


async def send(
    cloud: FastAPI,
    settings: Settings,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    query: str = "",
) -> Response:
    raw = b"" if payload is None else json.dumps(payload).encode()
    request = Request(
        method=method, raw_path=path, query=query, headers={}, body=raw, request_id="req-1"
    )
    async with cloud.state.sessions.begin() as session:
        call = Call(request, session, settings, datetime.now(UTC), cloud.state.sessions, None)
        return await google_registry.answer(call)


async def make_repo(cloud: FastAPI, settings: Settings, name: str = "r1") -> None:
    await send(
        cloud,
        settings,
        "POST",
        BASE,
        {"format": "DOCKER", "description": "first"},
        query=f"repositoryId={name}",
    )


async def add_image(cloud: FastAPI, digests: list[str], image: str = IMAGE) -> None:
    """Manifests of an image in repository r1; the first digest is tagged `v1`."""
    async with cloud.state.sessions.begin() as session:
        repo = await session.scalar(
            select(RegistryRepository).where(RegistryRepository.name == "p1/r1")
        )
        assert repo is not None
        row_id = repo.id
        for number, digest in enumerate(digests):
            session.add(
                RegistryManifest(
                    repository_id=row_id,
                    image=image,
                    digest=digest,
                    media_type="application/vnd.docker.distribution.manifest.v2+json",
                    body=b"{}",
                    size=2 + number,
                    pushed_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
            )
        await session.flush()
        session.add(RegistryTag(repository_id=row_id, image=image, tag="v1", digest=digests[0]))


async def test_a_repository_is_made_read_listed_patched_and_deleted(
    registry: FastAPI, cloud_settings: Settings
) -> None:
    await make_repo(registry, cloud_settings)
    got = json_of(await send(registry, cloud_settings, "GET", REPO))
    assert got["name"] == "projects/p1/locations/us/repositories/r1"
    assert got["description"] == "first"
    listed = json_of(await send(registry, cloud_settings, "GET", BASE))
    assert [repo["name"] for repo in listed["repositories"]] == [got["name"]]
    patched = await send(
        registry,
        cloud_settings,
        "PATCH",
        REPO,
        {"description": "second", "labels": {"k": "v"}, "dockerConfig": {"immutableTags": True}},
        query="updateMask=description,labels,dockerConfig.immutableTags",
    )
    assert json_of(patched)["done"] is True
    after = json_of(await send(registry, cloud_settings, "GET", REPO))
    assert after["description"] == "second"
    assert after["labels"] == {"k": "v"}
    assert after["dockerConfig"] == {"immutableTags": True}
    assert (await send(registry, cloud_settings, "DELETE", REPO)).status_code == 200
    with pytest.raises(Refused) as refused:
        await send(registry, cloud_settings, "GET", REPO)
    assert refused.value.status == 404


async def test_a_repository_is_refused_when_the_key_has_no_prefix_or_the_format_is_not_docker(
    registry: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(Refused) as refused:
        await send(
            registry, cloud_settings, "POST", BASE, {"format": "MAVEN"}, query="repositoryId=r2"
        )
    assert refused.value.status == 400
    with pytest.raises(Refused) as refused:
        await send(
            registry, cloud_settings, "POST", BASE, {"format": "DOCKER"}, query="repositoryId=BAD"
        )
    assert refused.value.status == 400

    async def nameless(call: Call, service: str) -> SimpleNamespace:
        return SimpleNamespace(key_id="key-2", registry_prefix=None)

    monkeypatch.setattr(google_registry.auth, "google_caller", nameless)
    assert json_of(await send(registry, cloud_settings, "GET", BASE)) == {"repositories": []}
    with pytest.raises(Refused) as refused:
        await send(
            registry, cloud_settings, "POST", BASE, {"format": "DOCKER"}, query="repositoryId=r3"
        )
    assert refused.value.status == 403


async def test_a_repository_of_another_location_is_not_listed(
    registry: FastAPI, cloud_settings: Settings
) -> None:
    await make_repo(registry, cloud_settings)
    other = json_of(
        await send(registry, cloud_settings, "GET", "/v1/projects/p1/locations/eu/repositories")
    )
    assert other == {"repositories": []}


async def test_a_repository_list_pages_by_name(registry: FastAPI, cloud_settings: Settings) -> None:
    await make_repo(registry, cloud_settings, "r1")
    await make_repo(registry, cloud_settings, "r2")
    page = json_of(await send(registry, cloud_settings, "GET", BASE, query="pageSize=1"))
    assert len(page["repositories"]) == 1
    assert "nextPageToken" in page


async def test_the_images_and_their_tags_are_listed_and_read(
    registry: FastAPI, cloud_settings: Settings
) -> None:
    await make_repo(registry, cloud_settings)
    await add_image(registry, [DIGEST, NEXT])
    images = json_of(await send(registry, cloud_settings, "GET", f"{REPO}/dockerImages"))
    assert len(images["dockerImages"]) == 2
    first = json_of(
        await send(registry, cloud_settings, "GET", f"{REPO}/dockerImages", query="pageSize=1")
    )
    assert first["nextPageToken"]
    one = json_of(
        await send(
            registry,
            cloud_settings,
            "GET",
            f"{REPO}/dockerImages/{IMAGE.replace('/', '%2F')}@{DIGEST}",
        )
    )
    assert one["tags"] == ["p1/r1/team/api:v1"]
    with pytest.raises(Refused) as refused:
        await send(
            registry, cloud_settings, "GET", f"{REPO}/dockerImages/{IMAGE}@{'sha256:' + 'c' * 64}"
        )
    assert refused.value.status == 404


async def test_the_packages_and_their_tags_are_read_created_changed_and_deleted(
    registry: FastAPI, cloud_settings: Settings
) -> None:
    await make_repo(registry, cloud_settings)
    await add_image(registry, [DIGEST, NEXT])
    packages = json_of(await send(registry, cloud_settings, "GET", f"{REPO}/packages"))
    assert packages["packages"][0]["displayName"] == IMAGE
    package = json_of(await send(registry, cloud_settings, "GET", f"{REPO}/packages/team%2Fapi"))
    assert package["displayName"] == IMAGE
    with pytest.raises(Refused) as refused:
        await send(registry, cloud_settings, "GET", f"{REPO}/packages/other%2Fimage")
    assert refused.value.status == 404
    tags = json_of(await send(registry, cloud_settings, "GET", f"{REPO}/packages/team%2Fapi/tags"))
    assert tags["tags"][0]["name"].endswith("/tags/v1")
    created = json_of(
        await send(
            registry,
            cloud_settings,
            "POST",
            f"{REPO}/packages/team%2Fapi/tags",
            {"version": VERSION.replace(DIGEST, NEXT)},
            query="tagId=v2",
        )
    )
    assert created["name"].endswith("/tags/v2")
    got = json_of(
        await send(registry, cloud_settings, "GET", f"{REPO}/packages/team%2Fapi/tags/v2")
    )
    assert got["version"].endswith(NEXT)
    patched = json_of(
        await send(
            registry,
            cloud_settings,
            "PATCH",
            f"{REPO}/packages/team%2Fapi/tags/v2",
            {"version": VERSION},
        )
    )
    assert patched["version"].endswith(DIGEST)
    assert (
        await send(registry, cloud_settings, "DELETE", f"{REPO}/packages/team%2Fapi/tags/v2")
        is not None
    )
    assert (
        await send(registry, cloud_settings, "DELETE", f"{REPO}/packages/team%2Fapi")
    ).status_code == 200


async def test_a_call_the_registry_does_not_serve_is_refused_with_its_status(
    registry: FastAPI, cloud_settings: Settings
) -> None:
    await make_repo(registry, cloud_settings)
    with pytest.raises(Refused) as refused:
        await send(registry, cloud_settings, "PATCH", f"{REPO}/dockerImages")
    assert refused.value.status == 405
    with pytest.raises(Refused) as refused:
        await send(registry, cloud_settings, "GET", f"{BASE}/r1/other")
    assert refused.value.status == 404


async def test_the_registry_is_refused_while_it_is_off(
    registry: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        google_registry, "registry_settings", lambda: RegistrySettings(registry_enabled=False)
    )
    with pytest.raises(Refused) as refused:
        await send(registry, cloud_settings, "GET", BASE)
    assert refused.value.status == 400


async def test_a_repository_patch_changes_only_the_fields_in_its_mask(
    registry: FastAPI, cloud_settings: Settings
) -> None:
    await make_repo(registry, cloud_settings)
    await send(
        registry,
        cloud_settings,
        "PATCH",
        REPO,
        {"description": "only this", "labels": {"k": "v"}},
        query="updateMask=description",
    )
    after = json_of(await send(registry, cloud_settings, "GET", REPO))
    assert after["description"] == "only this"
    assert after["labels"] == {}
    with pytest.raises(Refused) as refused:
        await send(registry, cloud_settings, "PATCH", REPO, {}, query="updateMask=name")
    assert refused.value.status == 400


async def test_the_pages_of_packages_and_tags_carry_a_token(
    registry: FastAPI, cloud_settings: Settings
) -> None:
    await make_repo(registry, cloud_settings)
    await add_image(registry, [DIGEST, NEXT])
    await add_image(registry, [DIGEST], image="other/img")
    one = json_of(
        await send(registry, cloud_settings, "GET", f"{REPO}/packages", query="pageSize=1")
    )
    assert len(one["packages"]) == 1
    assert one["nextPageToken"]
    await send(
        registry,
        cloud_settings,
        "POST",
        f"{REPO}/packages/team%2Fapi/tags",
        {
            "version": (
                f"projects/p1/locations/us/repositories/r1/packages/team%2Fapi/versions/{NEXT}"
            ),
        },
        query="tagId=v2",
    )
    tags = json_of(
        await send(
            registry, cloud_settings, "GET", f"{REPO}/packages/team%2Fapi/tags", query="pageSize=1"
        )
    )
    assert len(tags["tags"]) == 1
    assert tags["nextPageToken"] == "v1"


async def test_a_tag_version_must_be_a_version_name(
    registry: FastAPI, cloud_settings: Settings
) -> None:
    await make_repo(registry, cloud_settings)
    await add_image(registry, [DIGEST])
    with pytest.raises(Refused) as refused:
        await send(
            registry,
            cloud_settings,
            "POST",
            f"{REPO}/packages/team%2Fapi/tags",
            {"version": DIGEST},
            query="tagId=v9",
        )
    assert refused.value.status == 400


async def test_a_method_the_registry_does_not_serve_on_a_path_is_refused(
    registry: FastAPI, cloud_settings: Settings
) -> None:
    await make_repo(registry, cloud_settings)
    for method, path in (
        ("PUT", REPO),
        ("DELETE", f"{REPO}/packages"),
        ("PUT", f"{REPO}/packages/team%2Fapi/tags/v1"),
        ("PUT", f"{REPO}/packages/team%2Fapi/tags"),
    ):
        with pytest.raises(Refused) as refused:
            await send(registry, cloud_settings, method, path)
        assert refused.value.status in (404, 405)


async def test_a_key_outside_the_prefix_sees_no_repository_and_a_bad_page_size_is_refused(
    registry: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_repo(registry, cloud_settings)
    await send(
        registry, cloud_settings, "PATCH", REPO, {"labels": {"k": "v"}}, query="updateMask=labels"
    )
    assert json_of(await send(registry, cloud_settings, "GET", REPO))["labels"] == {"k": "v"}
    with pytest.raises(Refused) as refused:
        await send(registry, cloud_settings, "DELETE", BASE)
    assert refused.value.status == 404
    with pytest.raises(Refused) as refused:
        await send(registry, cloud_settings, "GET", f"{REPO}/dockerImages", query="pageSize=0")
    assert refused.value.status == 400

    async def other(call: Call, service: str) -> SimpleNamespace:
        return SimpleNamespace(key_id="key-3", registry_prefix="zz/")

    monkeypatch.setattr(google_registry.auth, "google_caller", other)
    with pytest.raises(Refused) as refused:
        await send(registry, cloud_settings, "GET", REPO)
    assert refused.value.status == 404
