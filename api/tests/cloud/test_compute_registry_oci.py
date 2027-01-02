"""Units of the registries' shared pieces: names, digests, the routes that are ours, the error list,
and the limits of the
settings. No database and no network are used here; the store is tested with the database in its own
file."""

import hashlib

import pytest
from pydantic import ValidationError

from app.cloud.compute import registry_oci, registry_serve
from app.cloud.compute.registry_errors import Fault, oci_error, to_refused
from app.cloud.compute.registry_names import (
    check_digest,
    check_name,
    check_tag,
    check_upload_id,
    is_digest,
    prefixes,
)
from app.cloud.compute.registry_oci_base import digest_of
from app.cloud.compute.registry_tokens import Grant, allows, need, password_of
from app.cloud.compute.settings_registry import RegistrySettings, registry_settings

GOOD_DIGEST = "sha256:" + "a" * 64
UPLOAD = "0123abcd-0123-4abc-8def-0123456789ab"


def test_names_accept_the_spec_forms_and_refuse_the_rest() -> None:
    assert check_name("team/api") == "team/api"
    assert check_name("a.b_c-d/e__f") == "a.b_c-d/e__f"
    for bad in ["", "Team/api", "a//b", "-a", "a" * 256, "a/"]:
        with pytest.raises(Fault) as refused:
            check_name(bad)
        assert refused.value.kind == "name_invalid"


def test_tags_and_digests_are_checked() -> None:
    assert check_tag("v1.2_rc-3") == "v1.2_rc-3"
    for bad in ["", ".hidden", "-x", "a" * 129, "a b"]:
        with pytest.raises(Fault) as refused:
            check_tag(bad)
        assert refused.value.kind == "tag_invalid"
    assert check_digest(GOOD_DIGEST) == GOOD_DIGEST
    with pytest.raises(Fault):
        check_digest("sha256:" + "A" * 64)
    assert is_digest(GOOD_DIGEST) and not is_digest("v1")


def test_upload_ids_must_be_uuids() -> None:
    assert check_upload_id(UPLOAD) == UPLOAD
    with pytest.raises(Fault) as refused:
        check_upload_id("../etc")
    assert refused.value.status == 404


def test_prefixes_cut_a_name_from_the_longest_to_the_shortest() -> None:
    assert prefixes("a/b/c") == ["a/b/c", "a/b", "a"]
    assert prefixes("solo") == ["solo"]


def test_digest_of_is_the_sha256_of_the_bytes() -> None:
    data = b"layer"
    assert digest_of(data) == "sha256:" + hashlib.sha256(data).hexdigest()


def test_claims_are_only_the_data_plane_and_registry_calls() -> None:
    assert registry_oci.claims("/v2/", "", {})
    assert registry_oci.claims("/v2/_catalog", "", {})
    assert registry_oci.claims("/v2/team/api/blobs/uploads/", "", {})
    assert registry_oci.claims("/v2/team/api/manifests/v1", "", {})
    assert registry_oci.claims("/v2/team/api/tags/list", "", {})
    # Cloud Tasks uses /v2/projects/... and has none of the marks.
    assert not registry_oci.claims("/v2/projects/p/locations/l/queues/q/tasks", "", {})
    assert registry_serve.claims(
        "/", "", {"x-amz-target": "AmazonEC2ContainerRegistry_V20150921.GetAuthorizationToken"}
    )
    assert not registry_serve.claims("/", "", {"x-amz-target": "Secrets.GetSecretValue"})
    assert registry_serve.claims("/v1/projects/p/locations/l/repositories", "", {})
    assert not registry_serve.claims("/v1/projects/p/locations/l/secrets", "", {})


def test_errors_are_the_spec_list_and_unknown_kinds_fall_back() -> None:
    assert oci_error("NAME_UNKNOWN", "no", detail={"name": "x"}) == {
        "errors": [{"code": "NAME_UNKNOWN", "message": "no", "detail": {"name": "x"}}]
    }
    assert "detail" not in oci_error("DENIED", "no")["errors"][0]
    rendered = registry_oci.render(Fault("unauthorized", "log in", 401), "req-1")
    assert rendered.status_code == 401
    assert rendered.headers["WWW-Authenticate"] == 'Basic realm="registry"'
    other = registry_oci.render(Fault("something_new", "x", 400), "req-2")
    assert other.status_code == 400


def test_to_refused_uses_the_kind_or_the_cloud_fallback() -> None:
    codes = {"repo_unknown": "Gone", "other": "Server"}
    assert to_refused(Fault("repo_unknown", "no", 404), codes).code == "Gone"
    assert to_refused(Fault("odd", "no", 400), codes).code == "Server"


def test_grants_allow_only_their_prefix_and_actions() -> None:
    grant = Grant("key", "amazon", "team/", frozenset({"pull"}))
    assert allows(grant, "team/api", "pull")
    assert not allows(grant, "team/api", "push")
    assert not allows(grant, "other/api", "pull")
    assert not allows(Grant("key", "amazon", "", frozenset({"pull"})), "team/api", "pull")
    with pytest.raises(Fault) as denied:
        need(grant, "other/api", "pull")
    assert denied.value.status == 403


def test_password_of_reads_basic_and_bearer_only() -> None:
    import base64

    basic = "Basic " + base64.b64encode(b"AWS:token-1").decode()
    assert password_of({"authorization": basic}) == "token-1"
    assert password_of({"authorization": "Bearer token-2"}) == "token-2"
    assert password_of({"authorization": "Basic !!!"}) is None
    assert password_of({"authorization": "Digest x"}) is None
    assert password_of({}) is None


def test_settings_are_off_and_refuse_bad_values() -> None:
    assert RegistrySettings().registry_enabled is False
    assert registry_settings() is registry_settings()
    with pytest.raises(ValidationError):
        RegistrySettings(registry_base_url="http://127.0.0.1:8000/")
    with pytest.raises(ValidationError):
        RegistrySettings(registry_base_url="ftp://x")
    with pytest.raises(ValidationError):
        RegistrySettings(registry_account_id="12")
    with pytest.raises(ValidationError):
        RegistrySettings(registry_region="nowhere")
