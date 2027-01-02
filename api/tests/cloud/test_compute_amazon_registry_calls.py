"""Amazon ECR's JSON calls over HTTP: repositories, their tags, the login token, and the images of a
repository. The data is kept in the database; the manifests here have no layers, so no blob is
needed.

The key may use the repository names that start with "r-".
"""

import base64
import hashlib
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI

from app.cloud.auth import add_key
from app.cloud.compute.settings_registry import registry_settings

from .conftest import SECRET, Aws

TARGET = "AmazonEC2ContainerRegistry_V20150921."
JSON_TYPE = "application/x-amz-json-1.1"
MANIFEST_TYPE = "application/vnd.oci.image.index.v1+json"
MANIFEST = json.dumps({"schemaVersion": 2, "mediaType": MANIFEST_TYPE, "manifests": []})
ARN = "arn:aws:ecr:us-east-1:000000000000:repository/"


@pytest.fixture
async def ecr(aws: Aws, cloud: FastAPI, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Aws]:
    monkeypatch.setenv("REGISTRY_ENABLED", "true")
    registry_settings.cache_clear()
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "ecr-key", "ecr-secret", registry_prefix="r-")
    yield Aws(aws.http, "ecr-key", "ecr-secret")
    registry_settings.cache_clear()


async def ecr_call(client: Aws, op: str, body: dict[str, Any] | None = None) -> Any:
    headers = {"content-type": JSON_TYPE, "x-amz-target": TARGET + op}
    payload = json.dumps(body or {}).encode()
    return await client.send("POST", "/", payload, headers, "ecr")


async def make_repo(client: Aws, name: str, **extra: Any) -> Any:
    return await ecr_call(client, "CreateRepository", {"repositoryName": name, **extra})


def digest_of(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


async def put(client: Aws, repo: str, tag: str | None = None, body: str = MANIFEST) -> Any:
    request: dict[str, Any] = {
        "repositoryName": repo,
        "imageManifest": body,
        "imageManifestMediaType": MANIFEST_TYPE,
    }
    if tag is not None:
        request["imageTag"] = tag
    return await ecr_call(client, "PutImage", request)


async def test_the_registry_is_off_until_the_switch_is_on(
    aws: Aws, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REGISTRY_ENABLED", "false")
    registry_settings.cache_clear()
    try:
        client = Aws(aws.http, "test-key", "test-key-secret")
        response = await ecr_call(client, "CreateRepository", {"repositoryName": "off-one"})
    finally:
        registry_settings.cache_clear()
    assert response.status_code == 400
    assert "REGISTRY_ENABLED" in response.json()["message"]


async def test_a_repository_is_made_described_and_deleted(ecr: Aws) -> None:
    made = await make_repo(ecr, "r-api", imageTagMutability="IMMUTABLE")
    assert made.status_code == 200
    repo = made.json()["repository"]
    assert repo["repositoryName"] == "r-api"
    assert repo["repositoryArn"] == ARN + "r-api"
    assert repo["repositoryUri"].endswith("/r-api")
    assert repo["imageTagMutability"] == "IMMUTABLE"
    assert repo["encryptionConfiguration"] == {"encryptionType": "AES256"}

    again = await make_repo(ecr, "r-api")
    assert again.json()["__type"] == "RepositoryAlreadyExistsException"

    described = await ecr_call(ecr, "DescribeRepositories", {"repositoryNames": ["r-api"]})
    assert described.json()["repositories"][0]["repositoryName"] == "r-api"

    deleted = await ecr_call(ecr, "DeleteRepository", {"repositoryName": "r-api"})
    assert deleted.status_code == 200
    missing = await ecr_call(ecr, "DescribeRepositories", {"repositoryNames": ["r-api"]})
    assert missing.json()["__type"] == "RepositoryNotFoundException"


async def test_a_repository_can_be_made_with_the_mutable_setting_and_tags(ecr: Aws) -> None:
    made = await make_repo(
        ecr,
        "r-tagged-one",
        imageTagMutability="MUTABLE",
        tags=[{"Key": "team", "Value": "ops"}],
    )
    assert made.status_code == 200
    assert made.json()["repository"]["imageTagMutability"] == "MUTABLE"


async def test_a_repository_is_refused_when_a_feature_is_not_run_here(ecr: Aws) -> None:
    cases: list[tuple[dict[str, Any], str]] = [
        ({"imageScanningConfiguration": {"scanOnPush": True}}, "Scan on push"),
        ({"encryptionConfiguration": {"encryptionType": "KMS"}}, "Only AES256"),
        ({"imageTagMutabilityExclusionFilters": [{"filter": "x"}]}, "Exclusion filters"),
        ({"imageTagMutability": "SOMETIMES"}, "MUTABLE or IMMUTABLE"),
    ]
    for extra, reason in cases:
        response = await make_repo(ecr, "r-refused-one", **extra)
        assert response.status_code == 400, extra
        assert reason in response.json()["message"], extra


async def test_a_repository_takes_at_most_fifty_tags(ecr: Aws) -> None:
    tags = [{"Key": f"k{i}", "Value": "v"} for i in range(51)]
    response = await make_repo(ecr, "r-many-tags", tags=tags)
    assert response.status_code == 400
    assert response.json()["__type"] == "TooManyTagsException"


async def test_a_key_makes_only_repositories_of_its_prefix(
    aws: Aws, cloud: FastAPI, ecr: Aws
) -> None:
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session, SECRET, None, None, "ecr-team", "ecr-team-secret", registry_prefix="team/"
        )
    team = Aws(aws.http, "ecr-team", "ecr-team-secret")
    refused = await make_repo(team, "other/api")
    assert refused.status_code == 400
    assert "starts with its prefix" in refused.json()["message"]
    assert (await make_repo(team, "team/api")).status_code == 200

    hidden = await ecr_call(team, "DescribeRepositories", {"repositoryNames": ["other/api"]})
    assert hidden.json()["__type"] == "RepositoryNotFoundException"
    listed = await ecr_call(team, "DescribeRepositories", {})
    assert [r["repositoryName"] for r in listed.json()["repositories"]] == ["team/api"]


async def test_repositories_are_listed_in_pages(ecr: Aws) -> None:
    for name in ("r-page-a", "r-page-b", "r-page-c"):
        await make_repo(ecr, name)
    first = await ecr_call(ecr, "DescribeRepositories", {"maxResults": 2})
    names = [r["repositoryName"] for r in first.json()["repositories"]]
    assert names == ["r-page-a", "r-page-b"]
    second = await ecr_call(
        ecr, "DescribeRepositories", {"maxResults": 2, "nextToken": first.json()["nextToken"]}
    )
    assert [r["repositoryName"] for r in second.json()["repositories"]] == ["r-page-c"]


async def test_a_repository_with_images_is_deleted_only_by_force(ecr: Aws) -> None:
    await make_repo(ecr, "r-busy-one")
    await put(ecr, "r-busy-one", "v1")
    refused = await ecr_call(ecr, "DeleteRepository", {"repositoryName": "r-busy-one"})
    assert refused.status_code == 400
    assert refused.json()["__type"] == "RepositoryNotEmptyException"
    forced = await ecr_call(
        ecr, "DeleteRepository", {"repositoryName": "r-busy-one", "force": True}
    )
    assert forced.status_code == 200


async def test_tags_of_a_repository_are_set_listed_and_removed(ecr: Aws) -> None:
    await make_repo(ecr, "r-tag-me")
    arn = ARN + "r-tag-me"
    set_tags = await ecr_call(
        ecr, "TagResource", {"resourceArn": arn, "tags": [{"Key": "env", "Value": "dev"}]}
    )
    assert set_tags.status_code == 200
    listed = await ecr_call(ecr, "ListTagsForResource", {"resourceArn": arn})
    assert listed.json()["tags"] == [{"Key": "env", "Value": "dev"}]
    removed = await ecr_call(ecr, "UntagResource", {"resourceArn": arn, "tagKeys": ["env"]})
    assert removed.status_code == 200
    assert (await ecr_call(ecr, "ListTagsForResource", {"resourceArn": arn})).json()["tags"] == []


async def test_the_mutability_of_tags_is_changed(ecr: Aws) -> None:
    await make_repo(ecr, "r-mutable-one")
    changed = await ecr_call(
        ecr,
        "PutImageTagMutability",
        {"repositoryName": "r-mutable-one", "imageTagMutability": "IMMUTABLE"},
    )
    assert changed.json()["repositoryName"] == "r-mutable-one"
    assert changed.json()["imageTagMutability"] == "IMMUTABLE"


async def test_the_login_token_is_a_base64_of_aws_and_a_token(ecr: Aws) -> None:
    response = await ecr_call(ecr, "GetAuthorizationToken", {})
    assert response.status_code == 200
    data = response.json()["authorizationData"][0]
    user, token = base64.b64decode(data["authorizationToken"]).decode().split(":", 1)
    assert user == "AWS"
    assert token
    assert data["expiresAt"] > 0
    assert data["proxyEndpoint"].startswith("http")


async def test_a_login_for_another_registry_id_is_refused(ecr: Aws) -> None:
    response = await ecr_call(ecr, "GetAuthorizationToken", {"registryIds": ["111111111111"]})
    assert response.status_code == 400
    assert "own registry id" in response.json()["message"]


async def test_the_registry_describes_its_own_settings(ecr: Aws) -> None:
    response = await ecr_call(ecr, "DescribeRegistry", {})
    assert response.status_code == 200
    assert response.json()["registryId"] == "000000000000"


async def test_a_refused_and_an_unknown_operation_say_why(ecr: Aws) -> None:
    lifecycle = await ecr_call(ecr, "PutLifecyclePolicy", {"repositoryName": "x"})
    assert lifecycle.status_code == 400
    assert lifecycle.json()["__type"] == "UnsupportedOperation"
    assert "Lifecycle rules" in lifecycle.json()["message"]
    unknown = await ecr_call(ecr, "NoSuchThing", {})
    assert unknown.json()["__type"] == "UnknownOperationException"


async def test_a_manifest_is_put_listed_and_described(ecr: Aws) -> None:
    await make_repo(ecr, "r-images-one")
    digest = digest_of(MANIFEST)
    put_back = await put(ecr, "r-images-one", "v1")
    assert put_back.status_code == 200
    assert put_back.json()["image"]["imageId"] == {"imageDigest": digest, "imageTag": "v1"}

    listed = await ecr_call(ecr, "ListImages", {"repositoryName": "r-images-one"})
    assert listed.json()["imageIds"] == [{"imageDigest": digest, "imageTag": "v1"}]

    described = await ecr_call(ecr, "DescribeImages", {"repositoryName": "r-images-one"})
    detail = described.json()["imageDetails"][0]
    assert detail["imageDigest"] == digest
    assert detail["imageTags"] == ["v1"]
    assert detail["imageManifestMediaType"] == MANIFEST_TYPE

    by_id = await ecr_call(
        ecr,
        "DescribeImages",
        {
            "repositoryName": "r-images-one",
            "imageIds": [{"imageTag": "v1"}, {"imageDigest": digest}],
        },
    )
    assert len(by_id.json()["imageDetails"]) == 2


async def test_a_manifest_with_the_wrong_digest_is_refused(ecr: Aws) -> None:
    await make_repo(ecr, "r-digest-one")
    response = await ecr_call(
        ecr,
        "PutImage",
        {
            "repositoryName": "r-digest-one",
            "imageManifest": MANIFEST,
            "imageDigest": digest_of("other"),
            "imageManifestMediaType": MANIFEST_TYPE,
        },
    )
    assert response.status_code == 400
    assert response.json()["__type"] == "ImageDigestDoesNotMatchException"


async def test_a_manifest_that_is_not_a_json_object_is_refused(ecr: Aws) -> None:
    await make_repo(ecr, "r-bad-manifest")
    for body in ("not json", "[1]", ""):
        response = await put(ecr, "r-bad-manifest", "v1", body)
        assert response.status_code == 400, body


async def test_a_manifest_needs_text_and_a_valid_tag(ecr: Aws) -> None:
    await make_repo(ecr, "r-rules-one")
    no_text = await ecr_call(ecr, "PutImage", {"repositoryName": "r-rules-one"})
    assert no_text.status_code == 400
    bad_tag = await put(ecr, "r-rules-one", "bad tag!")
    assert bad_tag.status_code == 400
    assert bad_tag.json()["__type"] == "InvalidTagParameterException"


async def test_an_immutable_tag_is_not_moved(ecr: Aws) -> None:
    await make_repo(ecr, "r-locked-one", imageTagMutability="IMMUTABLE")
    await put(ecr, "r-locked-one", "stable")
    other = MANIFEST.replace('"manifests"', '"annotations": {"x": "y"}, "manifests"')
    response = await put(ecr, "r-locked-one", "stable", other)
    assert response.json()["__type"] == "ImageTagAlreadyExistsException"


async def test_images_are_listed_in_pages(ecr: Aws) -> None:
    await make_repo(ecr, "r-paged-images")
    for index in range(3):
        body = MANIFEST.replace('"manifests"', f'"annotations": {{"n": "{index}"}}, "manifests"')
        await put(ecr, "r-paged-images", f"t{index}", body)
    first = await ecr_call(ecr, "ListImages", {"repositoryName": "r-paged-images", "maxResults": 2})
    assert len(first.json()["imageIds"]) == 2
    assert first.json()["nextToken"]
    second = await ecr_call(
        ecr,
        "ListImages",
        {"repositoryName": "r-paged-images", "nextToken": first.json()["nextToken"]},
    )
    assert second.status_code == 200


async def test_a_batch_get_answers_each_image_or_its_failure(ecr: Aws) -> None:
    await make_repo(ecr, "r-batch-get")
    await put(ecr, "r-batch-get", "here")
    digest = digest_of(MANIFEST)
    response = await ecr_call(
        ecr,
        "BatchGetImage",
        {
            "repositoryName": "r-batch-get",
            "imageIds": [
                {"imageTag": "here"},
                {"imageTag": "gone"},
                {"imageDigest": "sha256:" + "0" * 64},
                {"imageDigest": "not-a-digest"},
                {},
            ],
        },
    )
    assert response.status_code == 200
    images = response.json()["images"]
    assert images[0]["imageId"] == {"imageDigest": digest, "imageTag": "here"}
    assert images[0]["imageManifest"] == MANIFEST
    codes = [f["failureCode"] for f in response.json()["failures"]]
    assert codes == ["ImageNotFound", "ImageNotFound", "InvalidImageDigest", "MissingDigestAndTag"]


async def test_a_batch_get_refuses_converted_media_types(ecr: Aws) -> None:
    await make_repo(ecr, "r-convert-one")
    response = await ecr_call(
        ecr,
        "BatchGetImage",
        {"repositoryName": "r-convert-one", "imageIds": [], "acceptedMediaTypes": [MANIFEST_TYPE]},
    )
    assert response.status_code == 400
    assert "Media types are not converted" in response.json()["message"]


async def test_a_batch_delete_removes_images_and_reports_the_rest(ecr: Aws) -> None:
    await make_repo(ecr, "r-batch-del")
    await put(ecr, "r-batch-del", "bye")
    digest = digest_of(MANIFEST)
    response = await ecr_call(
        ecr,
        "BatchDeleteImage",
        {
            "repositoryName": "r-batch-del",
            "imageIds": [{"imageTag": "bye"}, {"imageTag": "nothing"}],
        },
    )
    assert response.status_code == 200
    assert response.json()["imageIds"] == [{"imageDigest": digest, "imageTag": "bye"}]
    assert response.json()["failures"][0]["failureCode"] == "ImageNotFound"
    assert (await ecr_call(ecr, "ListImages", {"repositoryName": "r-batch-del"})).json()[
        "imageIds"
    ] == []


async def test_a_repository_needs_a_name(ecr: Aws) -> None:
    response = await ecr_call(ecr, "CreateRepository", {})
    assert response.status_code == 400
    assert "required" in response.json()["message"]


async def test_an_untagged_manifest_is_put_and_listed_by_digest(ecr: Aws) -> None:
    await make_repo(ecr, "r-untagged")
    digest = digest_of(MANIFEST)
    put_back = await put(ecr, "r-untagged")
    assert put_back.json()["image"]["imageId"] == {"imageDigest": digest}
    listed = await ecr_call(ecr, "ListImages", {"repositoryName": "r-untagged"})
    assert listed.json()["imageIds"] == [{"imageDigest": digest}]


async def test_a_batch_get_by_digest_leaves_out_a_tag_the_image_does_not_have(ecr: Aws) -> None:
    await make_repo(ecr, "r-by-digest")
    await put(ecr, "r-by-digest")
    digest = digest_of(MANIFEST)
    response = await ecr_call(
        ecr,
        "BatchGetImage",
        {"repositoryName": "r-by-digest", "imageIds": [{"imageDigest": digest, "imageTag": "no"}]},
    )
    assert response.json()["images"][0]["imageId"] == {"imageDigest": digest}


async def test_a_describe_with_a_bad_digest_is_refused(ecr: Aws) -> None:
    await make_repo(ecr, "r-bad-digest")
    response = await ecr_call(
        ecr,
        "DescribeImages",
        {"repositoryName": "r-bad-digest", "imageIds": [{"imageDigest": "sha256:short"}]},
    )
    assert response.status_code == 400
    assert response.json()["__type"] == "ImageDigestDoesNotMatchException"


async def test_a_key_with_no_prefix_sees_and_makes_nothing(
    aws: Aws, cloud: FastAPI, ecr: Aws
) -> None:
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session, SECRET, None, None, "ecr-none", "ecr-none-secret", registry_prefix=""
        )
    nothing = Aws(aws.http, "ecr-none", "ecr-none-secret")
    listed = await ecr_call(nothing, "DescribeRepositories", {})
    assert listed.json()["repositories"] == []
    made = await make_repo(nothing, "r-none")
    assert made.status_code >= 400
    token = await ecr_call(nothing, "GetAuthorizationToken", {})
    assert token.status_code >= 400


async def test_a_tag_that_takes_a_repository_past_fifty_is_refused(ecr: Aws) -> None:
    tags = [{"Key": f"a{i}", "Value": "v"} for i in range(30)]
    await make_repo(ecr, "r-full", tags=tags)
    more = [{"Key": f"b{i}", "Value": "v"} for i in range(25)]
    response = await ecr_call(ecr, "TagResource", {"resourceArn": ARN + "r-full", "tags": more})
    assert response.status_code == 400
    assert response.json()["__type"] == "TooManyTagsException"


async def test_the_tag_mutability_is_one_of_two_values_with_no_filters(ecr: Aws) -> None:
    await make_repo(ecr, "r-mut")
    unknown = await ecr_call(
        ecr,
        "PutImageTagMutability",
        {"repositoryName": "r-mut", "imageTagMutability": "SOMETIMES"},
    )
    assert unknown.json()["__type"] == "InvalidParameterException"
    filtered = await ecr_call(
        ecr,
        "PutImageTagMutability",
        {
            "repositoryName": "r-mut",
            "imageTagMutability": "IMMUTABLE",
            "imageTagMutabilityExclusionFilters": [{"filterType": "WILDCARD"}],
        },
    )
    assert filtered.json()["__type"] == "InvalidParameterException"
