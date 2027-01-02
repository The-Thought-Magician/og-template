"""DynamoDB expression evaluation, pure, for the cases the other expression tests leave out: a SET
into an element of a list inside a map, a SET below a list index that is not there or below a map
index, a SET or an ADD of an attribute the item lacks, the not-equal comparison with a missing
side, an ordering between two kinds, a binary value inside a binary, a function over a missing
attribute, and a projection of a path two maps deep."""

from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.data import amazon_eval as ev
from app.cloud.data import amazon_expr as expr

VALUES: dict[str, Any] = {
    ":one": {"N": "1"},
    ":n": {"N": "2"},
    ":b": {"B": "AQI="},
    ":p": {"S": "ban"},
}


def names() -> expr.Names:
    return expr.Names(names={}, values=VALUES)


def refusal(work: Any) -> str:
    with pytest.raises(Refused) as caught:
        work()
    return caught.value.code


def update(item: dict[str, Any], text: str) -> dict[str, Any]:
    actions = expr.update(text, names())
    return ev.update_item(item, actions, names())


def test_a_set_into_a_map_inside_a_list_element_changes_that_map() -> None:
    item: dict[str, Any] = {"l": {"L": [{"M": {"k": {"S": "a"}}}]}}
    result = update(item, "SET l[0].x = :one")
    assert result["l"] == {"L": [{"M": {"k": {"S": "a"}, "x": {"N": "1"}}}]}
    assert item["l"] == {"L": [{"M": {"k": {"S": "a"}}}]}, "the item read is left alone"


def test_a_set_below_a_list_index_that_is_not_there_is_refused() -> None:
    item: dict[str, Any] = {"l": {"L": [{"M": {}}]}}
    code = refusal(lambda: update(item, "SET l[5].x = :one"))
    assert code == "ValidationException"


def test_a_set_below_an_index_of_a_map_is_refused() -> None:
    item: dict[str, Any] = {"m": {"M": {"k": {"S": "a"}}}}
    assert refusal(lambda: update(item, "SET m[0] = :one")) == "ValidationException"


def test_a_set_from_an_attribute_the_item_lacks_is_refused() -> None:
    item: dict[str, Any] = {"s": {"S": "x"}}
    assert refusal(lambda: update(item, "SET s = nope")) == "ValidationException"


def test_an_add_creates_a_number_the_item_lacks() -> None:
    assert update({}, "ADD n :one") == {"n": {"N": "1"}}


def test_a_not_equal_with_one_side_missing_is_true_and_with_both_missing_is_false() -> None:
    item: dict[str, Any] = {"s": {"S": "x"}}
    assert ev.evaluate(expr.condition("s <> nope", names()), item, names()) is True
    assert ev.evaluate(expr.condition("nope <> nope2", names()), item, names()) is False


def test_an_ordering_between_two_kinds_is_false() -> None:
    item: dict[str, Any] = {"s": {"S": "x"}}
    assert ev.evaluate(expr.condition("s < :n", names()), item, names()) is False


def test_a_binary_value_is_found_inside_a_binary() -> None:
    item: dict[str, Any] = {"b": {"B": "AQID"}}
    assert ev.evaluate(expr.condition("contains(b, :b)", names()), item, names()) is True
    assert ev.evaluate(expr.condition("contains(b, :one)", names()), item, names()) is False


def test_a_function_over_a_missing_attribute_is_false() -> None:
    item: dict[str, Any] = {"s": {"S": "x"}}
    assert ev.evaluate(expr.condition("begins_with(nope, :p)", names()), item, names()) is False


def test_a_projection_of_a_path_two_maps_deep_keeps_its_parents() -> None:
    item: dict[str, Any] = {
        "a": {"M": {"b": {"M": {"c": {"N": "1"}, "d": {"N": "2"}}}}},
        "z": {"N": "9"},
    }
    shown = ev.project(item, expr.projection("a.b.c", names()))
    assert shown == {"a": {"M": {"b": {"M": {"c": {"N": "1"}}}}}}


def test_a_condition_on_a_path_whose_parent_is_missing_is_false() -> None:
    item: dict[str, Any] = {"s": {"S": "x"}}
    assert ev.evaluate(expr.condition("a.b = :one", names()), item, names()) is False


def test_two_paths_under_one_map_are_both_shown() -> None:
    item: dict[str, Any] = {"a": {"M": {"b": {"N": "1"}, "c": {"N": "2"}, "d": {"N": "3"}}}}
    shown = ev.project(item, expr.projection("a.b, a.c", names()))
    assert shown == {"a": {"M": {"b": {"N": "1"}, "c": {"N": "2"}}}}


def test_a_projection_through_a_list_element_keeps_the_element_in_a_one_item_list() -> None:
    item: dict[str, Any] = {"l": {"L": [{"M": {"x": {"N": "1"}, "y": {"N": "2"}}}]}}
    shown = ev.project(item, expr.projection("l[0].x", names()))
    assert shown == {"l": {"L": [{"M": {"x": {"N": "1"}}}]}}


def test_a_name_beneath_a_list_adds_nothing_and_the_list_stays() -> None:
    item: dict[str, Any] = {"l": {"L": [{"M": {"x": {"N": "1"}}}]}}
    shown = ev.project(item, expr.projection("l[0], l.x", names()))
    assert shown == {"l": {"L": [{"M": {"x": {"N": "1"}}}]}}
    deeper = ev.project(item, expr.projection("l[0], l.x.y", names()))
    assert deeper == {"l": {"L": [{"M": {"x": {"N": "1"}}}]}}
