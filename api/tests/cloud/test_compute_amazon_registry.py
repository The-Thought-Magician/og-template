"""Units of Amazon ECR's registry part: the target names, the refusals before any database call, the
bodies, the
ARNs, the error names, and the tags. No database and no network are used here."""

import json
from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.compute import amazon_registry, amazon_registry_images, amazon_registry_ops
from app.cloud.compute.registry_errors import Fault
from app.cloud.compute.settings_registry import RegistrySettings

TARGET = "AmazonEC2ContainerRegistry_V20150921."


def cfg(**values: Any) -> RegistrySettings:
    return RegistrySettings(**values)


def test_matches_only_the_ecr_target_on_the_root_path() -> None:
    assert amazon_registry.matches("/", "", {"x-amz-target": TARGET + "PutImage"})
    assert not amazon_registry.matches("/v2/", "", {"x-amz-target": TARGET + "PutImage"})
    assert not amazon_registry.matches("/", "", {"x-amz-target": "Secrets.GetSecretValue"})
    assert not amazon_registry.matches("/", "", {})


def test_every_refused_operation_has_a_plain_reason() -> None:
    assert amazon_registry.REFUSED, "the refusals are listed"
    for name, reason in amazon_registry.REFUSED.items():
        assert reason.endswith("."), f"{name} needs a sentence"
        assert name not in amazon_registry.OPERATIONS, f"{name} is both served and refused"


def test_body_must_be_a_json_object() -> None:
    assert amazon_registry._body(b"") == {}
    assert amazon_registry._body(b'{"repositoryName": "a"}') == {"repositoryName": "a"}
    for raw in (b"[1]", b"{broken", b'"text"'):
        with pytest.raises(Refused) as refused:
            amazon_registry._body(raw)
        assert refused.value.code == "SerializationException"


def test_render_is_the_json_error_shape_with_the_request_id() -> None:
    response = amazon_registry.render(
        Refused("RepositoryNotFoundException", "no repo", 400), "rq-1"
    )
    assert response.status_code == 400
    assert response.headers["x-amzn-RequestId"] == "rq-1"
    assert json.loads(bytes(response.body)) == {
        "__type": "RepositoryNotFoundException",
        "message": "no repo",
    }


def test_fault_codes_map_to_ecr_names_and_fall_back_to_the_server_error() -> None:
    assert amazon_registry_ops.CODES["repo_unknown"] == "RepositoryNotFoundException"
    assert amazon_registry_ops.CODES["digest_invalid"] == "ImageDigestDoesNotMatchException"
    refused = amazon_registry_ops._refuse(Fault("no_such_kind", "x", 400))
    assert refused.code == "ServerException"


def test_arn_is_this_machines_own_and_nothing_else() -> None:
    settings = cfg()
    assert amazon_registry_ops.arn(settings, "team/api") == (
        "arn:aws:ecr:us-east-1:000000000000:repository/team/api"
    )
    assert (
        amazon_registry_ops._arn_name(
            "arn:aws:ecr:us-east-1:000000000000:repository/team/api", settings
        )
        == "team/api"
    )
    with pytest.raises(Fault):
        amazon_registry_ops._arn_name("arn:aws:ecr:eu-west-1:111111111111:repository/x", settings)


def test_owned_names_hide_what_the_key_may_not_use() -> None:
    amazon_registry_ops.owned("team/", "team/api")
    for prefix, name in ((None, "team/api"), ("", "team/api"), ("team/", "other/api")):
        with pytest.raises(Fault) as hidden:
            amazon_registry_ops.owned(prefix, name)
        assert hidden.value.kind == "repo_unknown"


def test_tags_are_key_value_pairs_with_limits() -> None:
    assert amazon_registry_ops._tags([{"Key": "env", "Value": "dev"}]) == {"env": "dev"}
    with pytest.raises(Refused):
        amazon_registry_ops._tags([{"Key": "", "Value": "x"}])
    with pytest.raises(Refused):
        amazon_registry_ops._tags([{"Key": "k", "Value": "v" * 257}])
    with pytest.raises(Refused) as many:
        amazon_registry_ops._tags([{"Key": f"k{i}", "Value": "v"} for i in range(51)])
    assert many.value.code == "TooManyTagsException"


def test_failure_codes_of_a_batch_are_the_ecr_codes() -> None:
    assert amazon_registry_images.FAILURE["manifest_unknown"] == "ImageNotFound"
    assert amazon_registry_images.FAILURE["missing_id"] == "MissingDigestAndTag"
    item = {"imageTag": "x"}
    failure = amazon_registry_images._failure(item, Fault("manifest_unknown", "gone", 404))
    assert failure == {"imageId": item, "failureCode": "ImageNotFound", "failureReason": "gone"}


def test_an_image_id_needs_a_digest_or_a_tag() -> None:
    assert amazon_registry_images._id_of({"imageDigest": GOOD}) == (GOOD, "")
    with pytest.raises(Fault) as missing:
        amazon_registry_images._id_of({})
    assert missing.value.kind == "missing_id"


GOOD = "sha256:" + "b" * 64
