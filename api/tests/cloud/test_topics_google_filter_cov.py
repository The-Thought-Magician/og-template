"""Pub/Sub filters and Avro schemas: the malformed filters refused, and the Avro forms and cache
that the schema tests do not reach. No database and no cloud call."""

import json

import pytest

from app.cloud.topics import google_avro as avro
from app.cloud.topics import google_filter as flt


@pytest.mark.parametrize(
    "text",
    [
        "attributes:(",
        "attributes.(",
        "attributes x",
        'attributes.k "x"',
        'attributes.k = "x',
    ],
)
def test_a_filter_with_a_broken_attribute_or_comparison_is_refused(text: str) -> None:
    with pytest.raises(flt.FilterError):
        flt.check(text)


def test_an_attribute_must_be_followed_by_a_dot_or_a_colon_and_a_key() -> None:
    with pytest.raises(flt.FilterError, match="attributes.KEY or attributes:KEY"):
        flt.check("attributes x")
    with pytest.raises(flt.FilterError, match="needs a key"):
        flt.check("attributes:(")
    with pytest.raises(flt.FilterError, match="= or !="):
        flt.check('attributes.k "x"')


# Avro ---------------------------------------------------------------------------------------------


def test_a_primitive_written_as_an_object_is_checked_as_that_primitive() -> None:
    node = avro.parse(json.dumps({"type": "int"}))
    avro.check_json(node, b"5")
    with pytest.raises(avro.Invalid):
        avro.check_json(node, b'"five"')


def test_a_nested_type_written_as_an_object_is_checked_as_its_inner_type() -> None:
    node = avro.parse(json.dumps({"type": {"type": "array", "items": "long"}}))
    avro.check_json(node, b"[1, 2]")
    with pytest.raises(avro.Invalid):
        avro.check_json(node, b'["a"]')


def test_the_parsed_schema_cache_is_cleared_and_still_answers_right() -> None:
    first = json.dumps({"type": "array", "items": "long", "doc": "first"})
    before = avro.parse(first)
    for number in range(80):
        avro.parse(json.dumps({"type": "array", "items": "long", "doc": str(number)}))
    after = avro.parse(first)
    assert after == before
    avro.check_json(after, b"[7]")
    with pytest.raises(avro.Invalid):
        avro.check_json(after, b'["seven"]')
