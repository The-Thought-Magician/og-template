"""Units of Google Artifact Registry's REST part: the routes it claims, the names of its resources,
the page sizes, the
version names, the error body, and the refusal of other formats. No database and no network are used
here."""

import json

import pytest

from app.cloud.call import Refused
from app.cloud.compute import google_registry, google_registry_images
from app.cloud.compute.google_registry_images import Where
from app.cloud.compute.registry_errors import Fault

DIGEST = "sha256:" + "c" * 64


def test_matches_the_repository_image_and_tag_paths_only() -> None:
    base = "/v1/projects/p1/locations/us/repositories"
    assert google_registry.matches(base, "", {})
    assert google_registry.matches(base + "/r1", "", {})
    assert google_registry.matches(base + "/r1/dockerImages", "", {})
    assert google_registry.matches(base + "/r1/packages/img%2Fsub/tags/v1", "", {})
    assert not google_registry.matches("/v1/projects/p1/locations/us/secrets", "", {})
    assert not google_registry.matches("/v1/projects/p1/locations/us/queues", "", {})


def test_page_size_is_capped_and_a_bad_token_is_refused() -> None:
    assert google_registry_images._size({}) == google_registry_images.PAGE
    assert google_registry_images._size({"pageSize": "5"}) == 5
    assert google_registry_images._size({"pageSize": "99999"}) == google_registry_images.PAGE
    for bad in ({"pageSize": "0"}, {"pageSize": "x"}):
        with pytest.raises(Fault):
            google_registry_images._size(bad)
    with pytest.raises(Fault):
        google_registry_images._page({"pageToken": "abc"})
    assert google_registry_images._page({"pageToken": "7"}) == (google_registry_images.PAGE, 7)


def test_version_names_end_in_a_checked_digest() -> None:
    name = f"projects/p1/locations/us/repositories/r1/packages/img/versions/{DIGEST}"
    assert google_registry_images._version_digest(name) == DIGEST
    with pytest.raises(Fault):
        google_registry_images._version_digest("projects/p1/tags/v1")
    with pytest.raises(Fault):
        google_registry_images._version_digest("x/versions/sha256:short")


def test_package_names_escape_the_slashes_of_the_image() -> None:
    where = Where("p1", "us", "r1")
    assert google_registry_images._escape("team/api") == "team%2Fapi"
    assert google_registry_images._package(where, "team/api") == {
        "name": "projects/p1/locations/us/repositories/r1/packages/team%2Fapi",
        "displayName": "team/api",
    }
    assert where.name == "p1/r1"


def test_render_is_the_google_error_body() -> None:
    response = google_registry.render(Refused("NOT_FOUND", "no repo", 404), "rq-9")
    assert response.status_code == 404
    assert json.loads(bytes(response.body)) == {
        "error": {"code": 404, "message": "no repo", "status": "NOT_FOUND"}
    }


def test_statuses_map_to_google_names() -> None:
    refused = google_registry._refusal(Fault("repo_unknown", "gone", 404))
    assert refused.code == "NOT_FOUND"
    assert google_registry._refusal(Fault("odd", "x", 418)).code == "INTERNAL"


def test_bodies_must_be_json_objects() -> None:
    assert google_registry._body(b"") == {}
    with pytest.raises(Fault):
        google_registry._body(b"[1]")
    with pytest.raises(Fault):
        google_registry._body(b"{nope")


def test_query_keeps_the_first_value_of_each_key() -> None:
    assert google_registry._query("repositoryId=r1&pageSize=5&pageSize=9") == {
        "repositoryId": "r1",
        "pageSize": "5",
    }
