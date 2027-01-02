"""Vertex AI's addresses: which calls are claimed, how a name is read, and which are refused. No
database and no network."""

import pytest

from app.cloud.call import Refused, Request
from app.cloud.mailai import google_path as paths

BASE = "/v1/projects/p/locations/us-east-1/publishers/google/models/gemini-2.5-flash"


def request(raw_path: str, query: str = "") -> Request:
    return Request("POST", raw_path, query, {}, b"", "req")


def refusal(raw_path: str, query: str = "") -> tuple[str, int]:
    with pytest.raises(Refused) as caught:
        paths.read(request(raw_path, query))
    return caught.value.code, caught.value.status


def test_the_vertex_addresses_are_claimed_and_the_secret_addresses_are_not() -> None:
    assert paths.matches(f"{BASE}:generateContent")
    assert paths.matches("/v1beta1/projects/p/locations/l/publishers/google/models/m:x")
    assert not paths.matches("/v1/projects/p/secrets")
    assert not paths.matches("/v1/projects/p/locations/l/secrets/s")
    assert not paths.matches("/v1/projects/p/topics/t")


def test_a_generate_address_is_read_into_its_parts() -> None:
    route = paths.read(request(f"{BASE}:generateContent"))
    assert route == paths.Route(
        version="v1",
        project="p",
        location="us-east-1",
        publisher="google",
        model="gemini-2.5-flash",
        method="generateContent",
        alt=None,
    )


def test_v1beta1_and_the_alt_query_are_read() -> None:
    raw = "/v1beta1/projects/p/locations/l/publishers/google/models/m:streamGenerateContent"
    route = paths.read(request(raw, "alt=sse"))
    assert route.version == "v1beta1"
    assert route.method == "streamGenerateContent"
    assert route.alt == "sse"


def test_a_resource_address_has_no_method() -> None:
    route = paths.read(request("/v1/projects/p/locations/l/publishers/google/models/m"))
    assert route.method == ""


def test_an_encoded_slash_cannot_move_a_name() -> None:
    raw = "/v1/projects/p%2Fq/locations/l/publishers/google/models/m:generateContent"
    assert refusal(raw) == ("INVALID_ARGUMENT", 400)


def test_a_name_with_a_bad_character_is_refused() -> None:
    raw = "/v1/projects/p/locations/l/publishers/google/models/m%20x:generateContent"
    assert refusal(raw) == ("INVALID_ARGUMENT", 400)


def test_an_address_of_another_shape_is_not_known() -> None:
    assert refusal("/v1/projects/p/locations/l/publishers/google") == ("NOT_FOUND", 404)
    assert refusal("/v2/projects/p/locations/l/publishers/google/models/m:x") == ("NOT_FOUND", 404)


def test_a_name_that_is_too_long_is_refused() -> None:
    long_model = "m" * 129
    raw = f"/v1/projects/p/locations/l/publishers/google/models/{long_model}:generateContent"
    assert refusal(raw) == ("INVALID_ARGUMENT", 400)
