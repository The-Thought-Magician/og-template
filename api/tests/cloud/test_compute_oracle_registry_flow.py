"""OCIR management from start to end, through `oracle_registry.answer` with the database: a
repository is made, read, changed, listed, filtered and paged, moved to another compartment, and
its images are read and deleted. Images are written straight into the tables, as the data plane
would write them. The `ocir` fixture and `send` come from test_compute_oracle_registry_more."""

import json
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.compute import oracle_registry
from app.cloud.compute import oracle_registry_calls as registry_calls
from app.cloud.compute.oracle_registry_calls import use_settings
from app.cloud.compute.oracle_registry_spec import IMAGE_PREFIX
from app.cloud.compute.registry_errors import Fault
from app.cloud.compute.settings_oracle_registry import OracleRegistrySettings
from app.cloud.compute.tables_registry import RegistryManifest, RegistryRepository, RegistryTag
from app.config import Settings

from .test_compute_oracle_registry_more import BASE, COMPARTMENT, KEY, json_of, ocir, send  # noqa: F401
from .topics_oracle_support import oracle_app  # noqa: F401


def items_of(response: Any) -> Any:
    """The items of a collection, as Oracle's SDK reads them."""
    return json_of(response)["items"]


REPOS = f"{BASE}/repositories"
NAME = "local/team/app"


async def make_repo(
    app: FastAPI, cloud_settings: Settings, name: str = NAME, **extra: Any
) -> dict[str, Any]:
    body = {"compartmentId": COMPARTMENT, "displayName": name} | extra
    return json_of(await send(app, cloud_settings, "POST", REPOS, body))


async def refused(
    app: FastAPI,
    cloud_settings: Settings,
    method: str,
    path: str,
    payload: object = None,
    query: str = "",
) -> Refused:
    with pytest.raises(Refused) as error:
        await send(app, cloud_settings, method, path, payload, query)
    return error.value


async def add_image(app: FastAPI, name: str, digest: str, tag: str | None = None) -> str:
    """Writes a manifest of the repository, and a tag of it if given. Returns its image id."""
    async with app.state.sessions.begin() as session:
        repo = await session.scalar(
            select(RegistryRepository).where(RegistryRepository.name == name)
        )
        assert repo is not None
        manifest = RegistryManifest(
            repository_id=repo.id,
            image="",
            digest=digest,
            media_type="application/vnd.oci.image.manifest.v1+json",
            body=b"{}",
            size=2,
        )
        session.add(manifest)
        await session.flush()
        if tag is not None:
            session.add(RegistryTag(repository_id=repo.id, image="", tag=tag, digest=digest))
        return f"{IMAGE_PREFIX}{manifest.id}"


async def test_a_repository_is_made_read_changed_and_deleted(
    ocir: FastAPI, cloud_settings: Settings
) -> None:
    made = await make_repo(
        ocir, cloud_settings, readme="hello", isPublic=True, freeformTags={"a": "b"}
    )
    assert (made["displayName"], made["readme"], made["isPublic"]) == (NAME, "hello", True)
    assert made["namespace"] == "local"
    path = f"{REPOS}/{made['id']}"
    got = json_of(await send(ocir, cloud_settings, "GET", path))
    assert got["compartmentId"] == COMPARTMENT
    changed = json_of(
        await send(
            ocir,
            cloud_settings,
            "PUT",
            path,
            {"isImmutable": True, "readme": None, "freeformTags": None},
        )
    )
    assert (changed["isImmutable"], changed["readme"], changed["freeformTags"]) == (True, "", {})
    unknown = await refused(ocir, cloud_settings, "PUT", path, {"displayName": "other"})
    assert unknown.status == 400
    assert (await send(ocir, cloud_settings, "DELETE", path)).status_code == 204
    assert (await refused(ocir, cloud_settings, "GET", path)).status == 404


async def test_a_name_and_a_body_are_checked_before_a_repository_is_made(
    ocir: FastAPI, cloud_settings: Settings
) -> None:
    outside = await refused(
        ocir,
        cloud_settings,
        "POST",
        REPOS,
        {"compartmentId": COMPARTMENT, "displayName": "other/app"},
    )
    assert outside.status == 400
    prefix = await refused(
        ocir,
        cloud_settings,
        "POST",
        REPOS,
        {"compartmentId": COMPARTMENT, "displayName": "local/other/app"},
    )
    assert prefix.status == 404
    not_standard = await refused(
        ocir,
        cloud_settings,
        "POST",
        REPOS,
        {"compartmentId": COMPARTMENT, "displayName": NAME, "repositoryType": "PRIVATE"},
    )
    assert not_standard.status == 400
    unknown = await refused(
        ocir,
        cloud_settings,
        "POST",
        REPOS,
        {"compartmentId": COMPARTMENT, "displayName": NAME, "bogus": 1},
    )
    assert unknown.status == 400
    bad_flag = await refused(
        ocir,
        cloud_settings,
        "POST",
        REPOS,
        {"compartmentId": COMPARTMENT, "displayName": NAME, "isPublic": "yes"},
    )
    assert bad_flag.status == 400
    bad_readme = await refused(
        ocir,
        cloud_settings,
        "POST",
        REPOS,
        {"compartmentId": COMPARTMENT, "displayName": NAME, "readme": 5},
    )
    assert bad_readme.status == 400
    bad_tags = await refused(
        ocir,
        cloud_settings,
        "POST",
        REPOS,
        {"compartmentId": COMPARTMENT, "displayName": NAME, "freeformTags": [1]},
    )
    assert bad_tags.status == 400
    await make_repo(ocir, cloud_settings)
    taken = await refused(
        ocir, cloud_settings, "POST", REPOS, {"compartmentId": COMPARTMENT, "displayName": NAME}
    )
    assert taken.status == 409


async def test_the_list_filters_and_pages_by_name_and_id(
    ocir: FastAPI, cloud_settings: Settings
) -> None:
    first = await make_repo(ocir, cloud_settings, "local/team/a")
    await make_repo(ocir, cloud_settings, "local/team/b")
    await make_repo(ocir, cloud_settings, "local/team/c")
    query = f"compartmentId={COMPARTMENT}"
    listed = items_of(await send(ocir, cloud_settings, "GET", REPOS, query=query))
    assert [item["displayName"] for item in listed] == [
        "local/team/a",
        "local/team/b",
        "local/team/c",
    ]
    by_name = items_of(
        await send(ocir, cloud_settings, "GET", REPOS, query=f"{query}&displayName=local/team/b")
    )
    assert [item["displayName"] for item in by_name] == ["local/team/b"]
    by_id = items_of(
        await send(ocir, cloud_settings, "GET", REPOS, query=f"{query}&repositoryId={first['id']}")
    )
    assert [item["displayName"] for item in by_id] == ["local/team/a"]
    page_one = await send(ocir, cloud_settings, "GET", REPOS, query=f"{query}&limit=2")
    assert len(items_of(page_one)) == 2
    rest = items_of(
        await send(
            ocir,
            cloud_settings,
            "GET",
            REPOS,
            query=f"{query}&page={page_one.headers['opc-next-page']}",
        )
    )
    assert [item["displayName"] for item in rest] == ["local/team/c"]
    assert (
        items_of(await send(ocir, cloud_settings, "GET", REPOS, query="compartmentId=other")) == []
    )
    assert (await refused(ocir, cloud_settings, "GET", REPOS)).status == 400
    assert (
        await refused(ocir, cloud_settings, "GET", REPOS, query=f"{query}&sortBy=NAME")
    ).status == 400


async def test_a_key_with_no_registry_prefix_lists_and_makes_nothing(
    ocir: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_repo(ocir, cloud_settings)

    async def caller(call: Any) -> SimpleNamespace:
        return SimpleNamespace(key_id=KEY, registry_prefix=None, scope="tenancy-1")

    monkeypatch.setattr(oracle_registry.auth, "oracle_caller", caller)
    query = f"compartmentId={COMPARTMENT}"
    assert items_of(await send(ocir, cloud_settings, "GET", REPOS, query=query)) == []
    assert items_of(await send(ocir, cloud_settings, "GET", f"{BASE}/images", query=query)) == []
    assert (
        await refused(
            ocir,
            cloud_settings,
            "POST",
            REPOS,
            {"compartmentId": COMPARTMENT, "displayName": "local/team/z"},
        )
    ).status == 404


async def test_the_repository_limit_is_enforced(ocir: FastAPI, cloud_settings: Settings) -> None:
    use_settings(
        OracleRegistrySettings(
            oracle_registry_enabled=True,
            oracle_registry_namespace="local",
            oracle_registry_max_repos=1,
        )
    )
    await make_repo(ocir, cloud_settings, "local/team/one")
    full = await refused(
        ocir,
        cloud_settings,
        "POST",
        REPOS,
        {"compartmentId": COMPARTMENT, "displayName": "local/team/two"},
    )
    assert full.code == "LimitExceeded"


async def test_a_repository_moves_to_another_compartment(
    ocir: FastAPI, cloud_settings: Settings
) -> None:
    made = await make_repo(ocir, cloud_settings)
    path = f"{REPOS}/{made['id']}/actions/changeCompartment"
    other = "ocid1.compartment.oc1..other"
    moved = await send(ocir, cloud_settings, "POST", path, {"compartmentId": other})
    assert moved.status_code == 204
    got = json_of(await send(ocir, cloud_settings, "GET", f"{REPOS}/{made['id']}"))
    assert got["compartmentId"] == other
    extra = await refused(ocir, cloud_settings, "POST", path, {"compartmentId": other, "extra": 1})
    assert extra.status == 400


async def test_images_are_listed_read_filtered_paged_and_deleted(
    ocir: FastAPI, cloud_settings: Settings
) -> None:
    made = await make_repo(ocir, cloud_settings)
    digest_a = "sha256:" + "a" * 64
    first = await add_image(ocir, NAME, digest_a, "v1")
    second = await add_image(ocir, NAME, "sha256:" + "b" * 64)
    listed = items_of(
        await send(
            ocir, cloud_settings, "GET", f"{BASE}/images", query=f"repositoryId={made['id']}"
        )
    )
    assert [item["id"] for item in listed] == [first, second]
    assert listed[0]["version"] == "v1"
    assert listed[1]["displayName"].startswith(f"{NAME}@sha256:")
    by_name = items_of(
        await send(ocir, cloud_settings, "GET", f"{BASE}/images", query=f"repositoryName={NAME}")
    )
    assert len(by_name) == 2
    none = items_of(
        await send(
            ocir, cloud_settings, "GET", f"{BASE}/images", query="repositoryName=local/team/zz"
        )
    )
    assert none == []
    page_one = await send(ocir, cloud_settings, "GET", f"{BASE}/images", query="limit=1")
    assert [item["id"] for item in items_of(page_one)] == [first]
    page_two = items_of(
        await send(
            ocir,
            cloud_settings,
            "GET",
            f"{BASE}/images",
            query=f"limit=1&page={page_one.headers['opc-next-page']}",
        )
    )
    assert [item["id"] for item in page_two] == [second]
    got = json_of(await send(ocir, cloud_settings, "GET", f"{BASE}/images/{first}"))
    assert got["digest"] == digest_a
    assert (await send(ocir, cloud_settings, "DELETE", f"{BASE}/images/{first}")).status_code == 204
    assert (await refused(ocir, cloud_settings, "GET", f"{BASE}/images/{first}")).status == 404
    assert (await refused(ocir, cloud_settings, "GET", f"{BASE}/images/nope")).status == 404
    assert (
        await refused(ocir, cloud_settings, "GET", f"{BASE}/images/{IMAGE_PREFIX}999999")
    ).status == 404


async def test_deleting_a_repository_takes_its_images(
    ocir: FastAPI, cloud_settings: Settings
) -> None:
    made = await make_repo(ocir, cloud_settings)
    image = await add_image(ocir, NAME, "sha256:" + "c" * 64, "v2")
    assert (await send(ocir, cloud_settings, "DELETE", f"{REPOS}/{made['id']}")).status_code == 204
    assert (await refused(ocir, cloud_settings, "GET", f"{BASE}/images/{image}")).status == 404


async def test_a_repository_or_image_of_another_key_is_not_found(
    ocir: FastAPI, cloud_settings: Settings
) -> None:
    async with ocir.state.sessions.begin() as session:
        theirs = RegistryRepository(
            name="local/team/theirs",
            cloud="oracle",
            key_id="tenancy-2/user-9",
            config={"id": "ocid1.containerrepo.oc1..theirs", "compartmentId": COMPARTMENT},
        )
        session.add(theirs)
        await session.flush()
        session.add(
            RegistryManifest(
                repository_id=theirs.id,
                image="",
                digest="sha256:" + "d" * 64,
                media_type="",
                body=b"{}",
                size=2,
            )
        )
        await session.flush()
        manifest = await session.scalar(
            select(RegistryManifest).where(RegistryManifest.repository_id == theirs.id)
        )
        assert manifest is not None
        image = f"{IMAGE_PREFIX}{manifest.id}"
    assert (
        await refused(ocir, cloud_settings, "GET", f"{REPOS}/ocid1.containerrepo.oc1..theirs")
    ).status == 404
    assert (await refused(ocir, cloud_settings, "GET", f"{BASE}/images/{image}")).status == 404


async def test_the_configuration_needs_a_compartment_and_refuses_a_create_on_first_push(
    ocir: FastAPI, cloud_settings: Settings
) -> None:
    assert (await refused(ocir, cloud_settings, "GET", f"{BASE}/configuration")).status == 400
    got = json_of(
        await send(
            ocir,
            cloud_settings,
            "GET",
            f"{BASE}/configuration",
            query=f"compartmentId={COMPARTMENT}",
        )
    )
    assert got == {"namespace": "local", "isRepositoryCreatedOnFirstPush": False}
    first_push = await refused(
        ocir,
        cloud_settings,
        "PUT",
        f"{BASE}/configuration",
        {"isRepositoryCreatedOnFirstPush": True},
    )
    assert first_push.status == 400
    unknown = await refused(ocir, cloud_settings, "PUT", f"{BASE}/configuration", {"other": True})
    assert unknown.status == 400


async def test_paths_that_name_nothing_or_are_not_built_are_refused(
    ocir: FastAPI, cloud_settings: Settings
) -> None:
    assert (await refused(ocir, cloud_settings, "GET", f"{REPOS}/x/extra")).status == 404
    assert (await refused(ocir, cloud_settings, "PATCH", REPOS)).status == 404
    not_built = await refused(ocir, cloud_settings, "GET", f"{BASE}/imageSignatures")
    assert (not_built.status, "Image signatures" in not_built.message) == (400, True)
    repeated = await refused(
        ocir, cloud_settings, "GET", REPOS, query=f"compartmentId={COMPARTMENT}&compartmentId=x"
    )
    assert repeated.status == 400


async def test_the_routes_refuse_the_methods_they_do_not_take(
    ocir: FastAPI, cloud_settings: Settings
) -> None:
    made = await make_repo(ocir, cloud_settings)
    assert (await refused(ocir, cloud_settings, "POST", f"{REPOS}/{made['id']}", {})).status == 404
    assert (
        await refused(ocir, cloud_settings, "PATCH", f"{BASE}/images/{IMAGE_PREFIX}1")
    ).status == 404
    assert (await refused(ocir, cloud_settings, "POST", f"{BASE}/configuration", {})).status == 404


async def test_a_first_push_setting_that_is_false_is_answered_with_the_configuration(
    ocir: FastAPI, cloud_settings: Settings
) -> None:
    answer = await send(
        ocir,
        cloud_settings,
        "PUT",
        f"{BASE}/configuration",
        {"isRepositoryCreatedOnFirstPush": False},
        query=f"compartmentId={COMPARTMENT}",
    )
    assert answer.status_code == 200
    assert json_of(answer) == {"namespace": "local", "isRepositoryCreatedOnFirstPush": False}


def test_the_settings_are_read_once_and_a_test_can_clear_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(registry_calls, "_SETTINGS", None)
    assert registry_calls.settings().oracle_registry_enabled is False
    assert registry_calls.settings() is registry_calls.settings()


def test_a_store_fault_of_another_kind_is_an_invalid_value() -> None:
    assert registry_calls._fault(Fault("repo_exists", "taken", 409)).status == 409
    assert registry_calls._fault(Fault("limit", "full", 429)).code == "LimitExceeded"
    other = registry_calls._fault(Fault("other", "bad value", 400))
    assert (other.code, other.status, other.message) == ("InvalidParameter", 400, "bad value")


def test_a_refusal_is_sent_with_its_status_and_request_id() -> None:
    response = oracle_registry.render(Refused("NotFound", "gone", 404), "rid-1")
    assert response.status_code == 404
    assert response.headers["opc-request-id"] == "rid-1"
    assert json.loads(bytes(response.body)) == {"code": "NotFound", "message": "gone"}
