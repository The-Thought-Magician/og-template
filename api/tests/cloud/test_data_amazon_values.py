"""DynamoDB values, pure: the checks a value, a name and an item must pass, the sizes they count
to, and how two values compare or equal each other. No database and no server."""

import base64
from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.data import amazon_types as types


def refusal(value: object, check: Any = types.check_value) -> str:
    with pytest.raises(Refused) as caught:
        check(value)
    return caught.value.code


def b64(text: bytes) -> str:
    return base64.b64encode(text).decode()


def test_a_name_that_is_not_text_or_is_too_long_is_refused() -> None:
    assert refusal({"M": {5: {"S": "a"}}}) == "ValidationException"
    assert refusal({"M": {"x" * 70_000: {"S": "a"}}}) == "ValidationException"


@pytest.mark.parametrize(
    "value",
    [{"B": 5}, {"SS": [1]}, {"SS": ["a", 2]}, {"M": "text"}, {"L": "text"}, {"BOOL": 1}],
)
def test_a_value_of_the_wrong_body_is_refused(value: dict[str, Any]) -> None:
    assert refusal(value) == "ValidationException"


def test_an_item_must_be_a_map_and_fit_its_size() -> None:
    assert refusal("not a map", types.check_item) == "ValidationException"
    assert refusal({"a": {"S": "x" * 410_000}}, types.check_item) == "ValidationException"
    assert types.check_item({"a": {"S": "x"}}) == {"a": {"S": "x"}}


def test_sizes_count_every_member_of_a_set() -> None:
    assert types.value_size({"SS": ["ab", "c"]}) == 3
    assert types.value_size({"NS": ["12"]}) == 2
    assert types.value_size({"BS": [b64(b"abc")]}) == 3


def test_binary_values_compare_by_their_bytes() -> None:
    assert types.compare({"B": b64(b"a")}, {"B": b64(b"b")}) == -1
    assert types.compare({"B": b64(b"b")}, {"B": b64(b"a")}) == 1
    assert types.equal({"B": b64(b"a")}, {"B": b64(b"a")}) is True


def test_values_of_different_kinds_and_of_no_order_are_refused() -> None:
    with pytest.raises(TypeError):
        types.compare({"S": "a"}, {"N": "1"})
    with pytest.raises(TypeError):
        types.compare({"BOOL": True}, {"BOOL": False})


def test_binary_sets_are_equal_by_their_members() -> None:
    assert types.equal({"BS": [b64(b"a"), b64(b"b")]}, {"BS": [b64(b"b"), b64(b"a")]}) is True
    assert types.equal({"BS": [b64(b"a")]}, {"BS": [b64(b"c")]}) is False
