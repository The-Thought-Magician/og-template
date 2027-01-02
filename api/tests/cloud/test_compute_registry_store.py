"""The registry store with the database: repositories, blobs and their links, upload sessions,
manifests, tags, and the tokens that log in. Each test calls the store's functions in one
transaction, as the routes do, and checks the rows that are left behind."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.compute import registry_store as store
from app.cloud.compute.registry_errors import Fault
from app.cloud.compute.registry_oci_base import digest_of
from app.cloud.compute.registry_tokens import find, issue
from app.cloud.compute.tables_registry import (
    RegistryBlob,
    RegistryBlobLink,
    RegistryManifest,
    RegistryRepository,
    RegistryTag,
)

KEY = "test-key"
NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
OCI_INDEX = "application/vnd.oci.image.index.v1+json"
CAP = 10 * 1024 * 1024


def image_doc(config: str, layers: list[str] | None = None) -> bytes:
    doc = {
        "schemaVersion": 2,
        "mediaType": OCI_MANIFEST,
        "config": {"digest": config, "size": 1},
        "layers": [{"digest": digest, "size": 1} for digest in layers or []],
    }
    return json.dumps(doc).encode()


async def make_repo(
    session: AsyncSession,
    name: str,
    cloud: str = "oracle",
    config: dict[str, object] | None = None,
    limit: int = 100,
) -> RegistryRepository:
    return await store.create_repo(session, name, cloud, KEY, config or {}, limit)


async def blob_exists(session: AsyncSession, digest: str) -> bool:
    found = await session.scalar(select(exists().where(RegistryBlob.digest == digest)))
    return bool(found)


async def link_count(session: AsyncSession, row: RegistryRepository) -> int:
    count = await session.scalar(
        select(func.count())
        .select_from(RegistryBlobLink)
        .where(RegistryBlobLink.repository_id == row.id)
    )
    return int(count or 0)


async def test_a_name_resolves_to_the_longest_repository_row(cloud: FastAPI) -> None:
    async with cloud.state.sessions.begin() as session:
        await make_repo(session, "team/app")
        row, image = await store.resolve(session, "team/app/web")
        assert (row.name, image) == ("team/app", "web")
        row, image = await store.resolve(session, "team/app")
        assert (row.name, image) == ("team/app", "")
        with pytest.raises(Fault) as missing:
            await store.resolve(session, "team/other")
        assert missing.value.kind == "repo_unknown" and missing.value.status == 404


async def test_a_repository_name_is_made_once_and_the_machine_limit_holds(cloud: FastAPI) -> None:
    async with cloud.state.sessions.begin() as session:
        made = await make_repo(session, "team/app", limit=1)
        assert made.created_at is not None
        with pytest.raises(Fault) as again:
            await make_repo(session, "team/app", limit=1)
        assert again.value.kind == "repo_exists" and again.value.status == 409
        with pytest.raises(Fault) as full:
            await make_repo(session, "team/other", limit=1)
        assert full.value.kind == "limit" and full.value.status == 429


async def test_a_repository_with_images_is_kept_unless_forced(cloud: FastAPI) -> None:
    shared = digest_of(b"shared layer")
    lonely = digest_of(b"lonely layer")
    config = digest_of(b"config")
    async with cloud.state.sessions.begin() as session:
        app = await make_repo(session, "team/app")
        other = await make_repo(session, "team/other")
        await store.link_blob(session, app, config, b"config")
        await store.link_blob(session, app, shared, b"shared layer")
        await store.link_blob(session, other, shared, b"shared layer")
        await store.link_blob(session, app, lonely, b"lonely layer")
        body = image_doc(config, [shared, lonely])
        await store.put_manifest(
            session, app, "", digest_of(body), OCI_MANIFEST, body, "v1", NOW, CAP
        )
    async with cloud.state.sessions.begin() as session:
        app = await store.repo_named(session, "team/app")
        assert app is not None
        with pytest.raises(Fault) as kept:
            await store.delete_repo(session, app, force=False)
        assert kept.value.kind == "repo_not_empty"
    async with cloud.state.sessions.begin() as session:
        app = await store.repo_named(session, "team/app")
        assert app is not None
        await store.delete_repo(session, app, force=True)
        assert await store.repo_named(session, "team/app") is None
        assert not await blob_exists(session, lonely)
        assert not await blob_exists(session, config)
        assert await blob_exists(session, shared)
        assert await store.repo_named(session, "team/other") is not None


async def test_a_repository_without_images_is_deleted_without_force(cloud: FastAPI) -> None:
    async with cloud.state.sessions.begin() as session:
        empty = await make_repo(session, "team/empty")
        await store.delete_repo(session, empty, force=False)
        assert await store.repo_named(session, "team/empty") is None


async def test_repositories_list_by_cloud_prefix_and_page(cloud: FastAPI) -> None:
    async with cloud.state.sessions.begin() as session:
        for name in ("team/a", "team/b", "team/c", "team/z", "other/x"):
            await make_repo(session, name)
        await make_repo(session, "team/amazon-only", cloud="amazon")
        names = [r.name for r in await store.list_repos(session, "oracle", "team/", "", 10)]
        assert names == ["team/a", "team/b", "team/c", "team/z"]
        page = await store.list_repos(session, "oracle", "team/", "team/a", 1)
        assert [r.name for r in page] == ["team/b"]


async def test_a_blob_is_read_only_by_a_repository_that_links_it(cloud: FastAPI) -> None:
    digest = digest_of(b"data")
    async with cloud.state.sessions.begin() as session:
        app = await make_repo(session, "team/app")
        other = await make_repo(session, "team/other")
        await store.link_blob(session, app, digest, b"data")
        await store.link_blob(session, app, digest, b"data")
        assert await link_count(session, app) == 1
        blob = await store.blob_of(session, app, digest)
        assert blob is not None and blob.data == b"data" and blob.size == 4
        assert await store.blob_of(session, other, digest) is None


async def test_unlinking_keeps_a_blob_another_repository_reads(cloud: FastAPI) -> None:
    digest = digest_of(b"data")
    async with cloud.state.sessions.begin() as session:
        app = await make_repo(session, "team/app")
        other = await make_repo(session, "team/other")
        await store.link_blob(session, app, digest, b"data")
        await store.link_blob(session, other, digest, b"data")
        await store.unlink_blob(session, app, digest)
        assert await store.blob_of(session, app, digest) is None
        assert await blob_exists(session, digest)
        await store.unlink_blob(session, other, digest)
        assert not await blob_exists(session, digest)


async def test_chunks_join_in_order_and_a_cap_is_checked_as_they_grow(cloud: FastAPI) -> None:
    now = datetime(2027, 1, 1, tzinfo=UTC)
    upload_id = "0123abcd-0123-4abc-8def-0123456789ab"
    async with cloud.state.sessions.begin() as session:
        row = await make_repo(session, "team/app")
        await store.start_upload(session, row, "", upload_id, now, timedelta(hours=1))
        up = await store.upload_of(session, row, "", upload_id)
        await store.append_upload(session, up, b"abc", 10, now)
        await store.append_upload(session, up, b"def", 10, now)
        assert up.size == 6
        assert await store.upload_bytes(session, up) == b"abcdef"
        with pytest.raises(Fault) as over:
            await store.append_upload(session, up, b"too long", 10, now)
        assert over.value.kind == "size_invalid" and over.value.status == 413
        assert up.size == 6


async def test_an_upload_is_known_only_under_its_own_repository_and_image(cloud: FastAPI) -> None:
    upload_id = "0123abcd-0123-4abc-8def-0123456789ab"
    now = datetime(2027, 1, 1, tzinfo=UTC)
    async with cloud.state.sessions.begin() as session:
        row = await make_repo(session, "team/app")
        other = await make_repo(session, "team/other")
        await store.start_upload(session, row, "web", upload_id, now, timedelta(hours=1))
        with pytest.raises(Fault) as wrong_image:
            await store.upload_of(session, row, "api", upload_id)
        assert wrong_image.value.kind == "upload_unknown"
        with pytest.raises(Fault):
            await store.upload_of(session, other, "web", upload_id)
        up = await store.upload_of(session, row, "web", upload_id)
        await store.drop_upload(session, up)
        with pytest.raises(Fault):
            await store.upload_of(session, row, "web", upload_id)


async def test_a_manifest_refers_only_to_blobs_and_manifests_the_repository_has(
    cloud: FastAPI,
) -> None:
    config = digest_of(b"config")
    layer = digest_of(b"layer")
    async with cloud.state.sessions.begin() as session:
        row = await make_repo(session, "team/app")
        with pytest.raises(Fault) as no_config:
            await store.check_refs(session, row, "", json.loads(image_doc(config, [layer])))
        assert no_config.value.kind == "manifest_blob_unknown"
        await store.link_blob(session, row, config, b"config")
        with pytest.raises(Fault):
            await store.check_refs(session, row, "", json.loads(image_doc(config, [layer])))
        await store.link_blob(session, row, layer, b"layer")
        await store.check_refs(session, row, "", json.loads(image_doc(config, [layer])))
        foreign = {"config": {"digest": config}, "layers": [{"digest": "", "urls": ["x"]}]}
        await store.check_refs(session, row, "", foreign)
        child = image_doc(config, [layer])
        child_digest = digest_of(child)
        await store.put_manifest(
            session, row, "", child_digest, OCI_MANIFEST, child, None, NOW, CAP
        )
        index = {"manifests": [{"digest": child_digest}, {"digest": child_digest}]}
        await store.check_refs(session, row, "", index)
        index = {"manifests": [{"digest": child_digest}, {"digest": digest_of(b"missing")}]}
        with pytest.raises(Fault) as missing_child:
            await store.check_refs(session, row, "", index)
        assert missing_child.value.kind == "manifest_blob_unknown"
        with pytest.raises(Fault):
            await store.check_refs(session, row, "", {"manifests": [{"digest": 5}]})


def test_a_manifest_must_be_a_json_object_of_a_known_shape_and_size() -> None:
    with pytest.raises(Fault) as too_big:
        store.parse_manifest(b"{}", OCI_MANIFEST, 1)
    assert too_big.value.status == 413
    for body, kind in (
        (b"{not json", "manifest_invalid"),
        (b"[]", "manifest_invalid"),
        (b'{"config": 5, "mediaType": "%s"}' % OCI_MANIFEST.encode(), "manifest_invalid"),
        (b'{"config": {}, "layers": "x"}', "manifest_invalid"),
        (b'{"config": {}, "layers": [1]}', "manifest_invalid"),
    ):
        with pytest.raises(Fault) as refused:
            store.parse_manifest(body, OCI_MANIFEST, 1000)
        assert refused.value.kind == kind


def test_a_manifest_of_an_unknown_type_is_kept_only_when_it_has_a_known_shape() -> None:
    assert store.parse_manifest(b'{"manifests": []}', "application/x-other", 1000) == {
        "manifests": []
    }
    doc = store.parse_manifest(b'{"config": {}, "layers": []}', "application/x-other", 1000)
    assert doc == {"config": {}, "layers": []}
    body = json.dumps({"mediaType": OCI_INDEX, "manifests": []}).encode()
    assert store.parse_manifest(body, "", 1000)["mediaType"] == OCI_INDEX
    with pytest.raises(Fault) as unknown:
        store.parse_manifest(b'{"schemaVersion": 1}', "application/x-other", 1000)
    assert unknown.value.kind == "manifest_invalid"


async def test_a_tag_moves_unless_the_repository_makes_tags_immutable(cloud: FastAPI) -> None:
    first = image_doc(digest_of(b"one"))
    second = image_doc(digest_of(b"two"))
    first_digest, second_digest = digest_of(first), digest_of(second)
    async with cloud.state.sessions.begin() as session:
        row = await make_repo(session, "team/app")
        await store.link_blob(session, row, digest_of(b"one"), b"one")
        await store.link_blob(session, row, digest_of(b"two"), b"two")
        await store.put_manifest(
            session, row, "", first_digest, OCI_MANIFEST, first, None, NOW, CAP
        )
        await store.put_manifest(
            session, row, "", first_digest, OCI_MANIFEST, first, "v1", NOW, CAP
        )
        await store.put_manifest(
            session, row, "", first_digest, OCI_MANIFEST, first, "v1", NOW, CAP
        )
        await store.put_manifest(
            session, row, "", second_digest, OCI_MANIFEST, second, "v1", NOW, CAP
        )
        moved = await store.manifest_of(session, row, "", "v1")
        assert moved.digest == second_digest
    async with cloud.state.sessions.begin() as session:
        locked = await make_repo(session, "team/locked", config={"immutable_tags": True})
        await store.link_blob(session, locked, digest_of(b"one"), b"one")
        await store.link_blob(session, locked, digest_of(b"two"), b"two")
        await store.put_manifest(
            session, locked, "", first_digest, OCI_MANIFEST, first, "v1", NOW, CAP
        )
        await store.put_manifest(
            session, locked, "", first_digest, OCI_MANIFEST, first, "v1", NOW, CAP
        )
        with pytest.raises(Fault) as immutable:
            await store.put_manifest(
                session, locked, "", second_digest, OCI_MANIFEST, second, "v1", NOW, CAP
            )
        assert immutable.value.kind == "tag_immutable" and immutable.value.status == 409


async def test_a_manifest_is_read_by_digest_or_through_its_tag(cloud: FastAPI) -> None:
    body = image_doc(digest_of(b"one"))
    digest = digest_of(body)
    async with cloud.state.sessions.begin() as session:
        row = await make_repo(session, "team/app")
        await store.link_blob(session, row, digest_of(b"one"), b"one")
        await store.put_manifest(session, row, "web", digest, OCI_MANIFEST, body, "v1", NOW, CAP)
        by_digest = await store.manifest_of(session, row, "web", digest)
        by_tag = await store.manifest_of(session, row, "web", "v1")
        assert by_digest.body == by_tag.body == body
        for reference in ("v2", digest_of(b"missing")):
            with pytest.raises(Fault) as unknown:
                await store.manifest_of(session, row, "web", reference)
            assert unknown.value.kind == "manifest_unknown" and unknown.value.status == 404


async def test_deleting_a_manifest_takes_the_tags_that_point_at_it(cloud: FastAPI) -> None:
    body = image_doc(digest_of(b"one"))
    digest = digest_of(body)
    async with cloud.state.sessions.begin() as session:
        row = await make_repo(session, "team/app")
        await store.link_blob(session, row, digest_of(b"one"), b"one")
        await store.put_manifest(session, row, "", digest, OCI_MANIFEST, body, "v1", NOW, CAP)
        await store.put_manifest(session, row, "", digest, OCI_MANIFEST, body, "v2", NOW, CAP)
        assert await store.tags_of(session, row, "", digest) == ["v1", "v2"]
        await store.delete_manifest(session, row, "", digest)
        assert await store.tags_of(session, row, "", digest) == []
        with pytest.raises(Fault):
            await store.manifest_of(session, row, "", digest)
        with pytest.raises(Fault) as gone:
            await store.delete_manifest(session, row, "", digest)
        assert gone.value.kind == "manifest_unknown"


async def test_a_tag_is_deleted_alone_and_an_unknown_one_is_refused(cloud: FastAPI) -> None:
    body = image_doc(digest_of(b"one"))
    digest = digest_of(body)
    async with cloud.state.sessions.begin() as session:
        row = await make_repo(session, "team/app")
        await store.link_blob(session, row, digest_of(b"one"), b"one")
        await store.put_manifest(session, row, "", digest, OCI_MANIFEST, body, "v1", NOW, CAP)
        assert (await store.tag_row(session, row, "", "v1")).digest == digest
        await store.delete_tag(session, row, "", "v1")
        assert (await store.manifest_of(session, row, "", digest)).digest == digest
        with pytest.raises(Fault) as unknown:
            await store.delete_tag(session, row, "", "v1")
        assert unknown.value.kind == "tag_unknown" and unknown.value.status == 404
        with pytest.raises(Fault):
            await store.tag_row(session, row, "", "v1")


async def test_tags_and_images_list_in_name_order_after_a_cursor(cloud: FastAPI) -> None:
    body = image_doc(digest_of(b"one"))
    digest = digest_of(body)
    async with cloud.state.sessions.begin() as session:
        row = await make_repo(session, "team/app")
        await store.link_blob(session, row, digest_of(b"one"), b"one")
        await store.put_manifest(session, row, "web", digest, OCI_MANIFEST, body, "b", NOW, CAP)
        await store.put_manifest(session, row, "web", digest, OCI_MANIFEST, body, "a", NOW, CAP)
        await store.put_manifest(session, row, "web", digest, OCI_MANIFEST, body, "c", NOW, CAP)
        await store.put_manifest(session, row, "api", digest, OCI_MANIFEST, body, "z", NOW, CAP)
        assert await store.list_tags(session, row, "web", "", 10) == ["a", "b", "c"]
        assert await store.list_tags(session, row, "web", "a", 1) == ["b"]
        assert [t.tag for t in await store.tag_rows(session, row, "web", "b", 10)] == ["c"]
        assert len(await store.tag_rows(session, row, "web", "", 10)) == 3
        assert await store.list_images_of(session, row, "", 10) == ["api", "web"]
        assert await store.list_images_of(session, row, "api", 10) == ["web"]
        manifests = await store.list_manifests(session, row, "web", "", 10)
        assert [m.digest for m in manifests] == [digest]
        assert await store.list_manifests(session, row, "web", digest, 10) == []
        everything = await store.list_row_manifests(session, row, 0, 10)
        assert [m.image for m in everything] == ["web", "api"]
        assert await store.list_row_manifests(session, row, everything[0].id, 10) == everything[1:]


async def test_deleting_an_image_takes_its_manifests_and_tags_and_no_other_image(
    cloud: FastAPI,
) -> None:
    body = image_doc(digest_of(b"one"))
    digest = digest_of(body)
    async with cloud.state.sessions.begin() as session:
        row = await make_repo(session, "team/app")
        await store.link_blob(session, row, digest_of(b"one"), b"one")
        await store.put_manifest(session, row, "web", digest, OCI_MANIFEST, body, "v1", NOW, CAP)
        await store.put_manifest(session, row, "api", digest, OCI_MANIFEST, body, "v1", NOW, CAP)
        await store.delete_image(session, row, "web")
        assert await store.list_images_of(session, row, "", 10) == ["api"]
        assert await store.list_tags(session, row, "web", "", 10) == []
        assert await store.list_tags(session, row, "api", "", 10) == ["v1"]
        with pytest.raises(Fault) as unknown:
            await store.delete_image(session, row, "web")
        assert unknown.value.kind == "manifest_unknown"
        rows = await session.scalars(
            select(RegistryManifest.image).where(RegistryManifest.repository_id == row.id)
        )
        assert list(rows) == ["api"]
        assert (await session.scalar(select(func.count()).select_from(RegistryTag))) == 1


async def test_a_token_needs_a_prefix_and_expires(cloud: FastAPI) -> None:
    async with cloud.state.sessions.begin() as session:
        with pytest.raises(Fault) as none:
            await issue(session, key_id=KEY, cloud="oracle", prefix="", now=NOW, hours=1)
        assert none.value.kind == "denied" and none.value.status == 403
        token, expires = await issue(
            session, key_id=KEY, cloud="oracle", prefix="team/", now=NOW, hours=1
        )
        assert expires == NOW + timedelta(hours=1)
        headers = {"authorization": f"Bearer {token}"}
        grant = await find(session, headers, NOW)
        assert grant is not None and grant.prefix == "team/" and grant.cloud == "oracle"
        assert await find(session, headers, expires) is None
        assert await find(session, {"authorization": "Bearer nope"}, NOW) is None
        assert await find(session, {}, NOW) is None
