"""The value checks of Pub/Sub and Cloud Tasks: what each helper accepts and what it refuses, and
the sentence and status it refuses with. No database and no network: these are plain calls."""

import base64
from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from app.cloud.call import Refused
from app.cloud.topics import google_values as v


def refused_with(call: Callable[..., object], *args: object) -> Refused:
    """The refusal the call raises."""
    with pytest.raises(Refused) as caught:
        call(*args)
    return caught.value


def test_a_body_that_is_not_json_is_refused_as_not_json() -> None:
    refusal = refused_with(v.parse, b"{not json")
    assert (refusal.code, refusal.status) == ("INVALID_ARGUMENT", 400)
    assert "not valid JSON" in refusal.message


def test_a_body_that_is_a_list_is_refused_as_not_an_object() -> None:
    refusal = refused_with(v.parse, b"[1, 2]")
    assert "not a JSON object" in refusal.message


def test_an_empty_body_is_an_empty_object() -> None:
    assert v.parse(b"") == {}
    assert v.parse(b'{"a": 1}') == {"a": 1}


def test_a_text_over_its_limit_is_refused_and_one_at_the_limit_passes() -> None:
    assert v.text_of("abcd", "name", 4) == "abcd"
    refusal = refused_with(v.text_of, "abcde", "name", 4)
    assert "name is too long" in refusal.message


def test_a_text_that_is_not_a_string_is_refused_and_a_nul_is_refused() -> None:
    assert "must be a string" in refused_with(v.text_of, 7, "name").message
    assert "cannot be stored" in refused_with(v.text_of, "a\x00b", "name").message


def test_an_instant_is_parsed_in_utc_and_a_zulu_time_is_accepted() -> None:
    assert v.instant(None, "time") is None
    assert v.instant("2027-01-01T12:00:00Z", "time") == datetime(2027, 1, 1, 12, tzinfo=UTC)
    assert v.instant("2027-01-01T13:00:00+01:00", "time") == datetime(2027, 1, 1, 12, tzinfo=UTC)


def test_an_instant_that_is_not_text_or_has_no_zone_is_refused() -> None:
    assert "must be a time" in refused_with(v.instant, 1700000000, "time").message
    assert "must be a time" in refused_with(v.instant, "yesterday", "time").message
    assert "must have a time zone" in refused_with(v.instant, "2027-01-01T12:00:00", "time").message


def test_bytes_that_are_not_text_or_not_base64_are_refused() -> None:
    assert v.decode(base64.b64encode(b"hi").decode()) == b"hi"
    assert "must be base64 text" in refused_with(v.decode, 12).message
    assert "must be base64 text" in refused_with(v.decode, "not*base64!").message


def test_attributes_must_be_an_object_of_at_most_a_hundred_pairs() -> None:
    assert v.attributes_of(None) == {}
    assert "at most 100 pairs" in refused_with(v.attributes_of, ["a"]).message
    too_many = {f"k{i}": "v" for i in range(101)}
    assert "at most 100 pairs" in refused_with(v.attributes_of, too_many).message


def test_an_attribute_key_that_is_empty_or_too_long_is_refused() -> None:
    assert "too long or empty" in refused_with(v.attributes_of, {"": "v"}).message
    long_key = "k" * 257
    assert "too long or empty" in refused_with(v.attributes_of, {long_key: "v"}).message


def test_an_attribute_value_over_1024_bytes_is_refused_and_1024_passes() -> None:
    assert v.attributes_of({"k": "v" * 1024}) == {"k": "v" * 1024}
    assert "too long or empty" in refused_with(v.attributes_of, {"k": "v" * 1025}).message


def test_labels_must_be_an_object_of_text() -> None:
    assert v.labels_of(None) == {}
    assert v.labels_of({"env": "prod"}) == {"env": "prod"}
    assert "Labels must be an object" in refused_with(v.labels_of, ["env"]).message


def test_an_update_mask_names_its_fields_and_an_empty_one_is_refused() -> None:
    assert v.mask_of(" name , labels ,") == {"name", "labels"}
    assert "updateMask must name" in refused_with(v.mask_of, "  ").message
    assert "updateMask must name" in refused_with(v.mask_of, None).message


@pytest.mark.parametrize(
    ("sent", "name"),
    [("POST", "POST"), (1, "POST"), (2, "GET"), (7, "OPTIONS"), ("PUT", "PUT")],
)
def test_an_http_method_is_its_name_or_its_number(sent: object, name: str) -> None:
    assert v.method_of(sent) == name


@pytest.mark.parametrize("sent", [None, 0, "", "HTTP_METHOD_UNSPECIFIED"])
def test_a_missing_or_unspecified_http_method_is_none(sent: object) -> None:
    assert v.method_of(sent) is None


@pytest.mark.parametrize("sent", [8, True, "TRACE", 1.5])
def test_an_http_method_that_is_not_a_method_is_refused(sent: object) -> None:
    assert "not one of the HTTP methods" in refused_with(v.method_of, sent).message
