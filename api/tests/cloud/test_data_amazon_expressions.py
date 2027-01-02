"""DynamoDB expressions, pure: condition, update, projection and key expressions are parsed and
applied to items here, with no database and no server. Each case is one rule of the expression
language as DynamoDB's documents give it."""

from collections.abc import Callable
from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.data import amazon_eval as ev
from app.cloud.data import amazon_expr as expr


def names(name_map: dict[str, str] | None = None, value_map: dict | None = None) -> expr.Names:
    return expr.Names(names=name_map or {}, values=value_map or {})


def refusal(work: Callable[[], object]) -> str:
    with pytest.raises(Refused) as caught:
        work()
    return caught.value.code


VALUES: dict[str, Any] = {
    ":one": {"N": "1"},
    ":b": {"B": "AQI="},
    ":s": {"S": "banana"},
    ":n": {"N": "2"},
    ":t": {"S": "S"},
    ":ss": {"SS": ["a", "b"]},
    ":ns": {"NS": ["1", "2"]},
    ":l": {"L": [{"N": "1"}]},
    ":lo": {"N": "1"},
    ":hi": {"N": "3"},
    ":p": {"S": "ban"},
    ":a": {"S": "a"},
    ":x": {"S": "x"},
}
ITEM: dict[str, Any] = {
    "s": {"S": "banana"},
    "n": {"N": "2"},
    "b": {"B": "AQI="},
    "ss": {"SS": ["a", "b", "c"]},
    "ns": {"NS": ["1", "2"]},
    "l": {"L": [{"N": "1"}, {"S": "x"}]},
    "m": {"M": {"k": {"S": "v"}, "deep": {"M": {"x": {"N": "5"}}}}},
    "bs": {"BS": ["AQI=", "AwQ="]},
    "nested": {"M": {"list": {"L": [{"M": {"name": {"S": "a"}}}]}}},
}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("attribute_exists(s)", True),
        ("attribute_exists(nope)", False),
        ("attribute_not_exists(nope)", True),
        ("attribute_type(s, :t)", True),
        ("begins_with(s, :p)", True),
        ("begins_with(b, :b)", True),
        ("begins_with(s, :n)", False),
        ("contains(s, :p)", True),
        ("contains(ss, :p)", False),
        ("contains(ns, :n)", True),
        ("contains(l, :n)", False),
        ("contains(l, :x)", True),
        ("contains(m, :n)", False),
        ("size(s) = :n", False),
        ("size(ss) = :n", False),
        ("size(l) = :n", True),
        ("size(m) = :n", True),
        ("n BETWEEN :lo AND :hi", True),
        ("n BETWEEN :hi AND :lo", False),
        ("s BETWEEN :s AND :s", True),
        ("n IN (:lo, :n)", True),
        ("NOT n = :lo", True),
        ("m.deep.x > :lo", True),
        ("m.k = :s", False),
        ("nested.list[0].name = :a", True),
        ("l[1] = :x", True),
        ("l[9] = :x", False),
        ("ss = :ss", False),
        ("ns = :ns", True),
        ("ns <> :ns", False),
        ("n < :hi AND s >= :s OR nope = :s", True),
        ("begins_with(n, :n)", False),
        ("contains(s, :n)", False),
        ("s[0] = :s", False),
        ("size(nope) = :n", False),
        ("size(b) = :n", True),
        ("contains(bs, :b)", True),
    ],
)
def test_condition_results(text: str, expected: bool) -> None:
    nm = names(value_map=VALUES)
    node = expr.condition(text, nm)
    assert ev.evaluate(node, ITEM, nm) is expected


@pytest.mark.parametrize(
    "text",
    [
        "size(n) = :n",
        "attribute_type(s, :nope)",
        "attribute_type(s, :n)",
        "unknown_fn(s)",
        "begins_with(s)",
        "size(s, n)",
        "n = ",
        "(n = :n",
        "n = :n extra",
        "n = :missing",
    ],
)
def test_condition_parts_that_are_refused(text: str) -> None:
    nm = names(value_map=VALUES)

    def work() -> None:
        ev.evaluate(expr.condition(text, nm), ITEM, nm)

    assert refusal(work) == "ValidationException"


def test_a_comparison_of_different_types_is_false_not_an_error() -> None:
    nm = names(value_map=VALUES)
    assert ev.evaluate(expr.condition("n = :s", nm), ITEM, nm) is False
    assert ev.evaluate(expr.condition("n <> :s", nm), ITEM, nm) is True


def test_set_add_and_delete_update_the_sets() -> None:
    nm = names(value_map={":add": {"SS": ["c", "d"]}, ":rm": {"SS": ["a"]}})
    added = ev.update_item(dict(ITEM), expr.update("ADD ss :add", nm), nm)
    assert sorted(added["ss"]["SS"]) == ["a", "b", "c", "d"]
    removed = ev.update_item(dict(ITEM), expr.update("DELETE ss :rm", nm), nm)
    assert sorted(removed["ss"]["SS"]) == ["b", "c"]


def test_add_makes_a_number_and_a_set_when_missing() -> None:
    nm = names(value_map={":one": {"N": "1"}, ":set": {"NS": ["7"]}})
    done = ev.update_item({}, expr.update("ADD counter :one, tags :set", nm), nm)
    assert done == {"counter": {"N": "1"}, "tags": {"NS": ["7"]}}


@pytest.mark.parametrize(
    "text",
    [
        "ADD s :n",
        "ADD ss :n",
        "DELETE n :n",
        "DELETE ss :n",
        "SET n = s + :n",
        "SET n = n + s",
        "SET n = n - :s",
        "SET l2 = list_append(n, :one)",
        "SET n = nope + :n",
    ],
)
def test_update_operands_of_the_wrong_type_are_refused(text: str) -> None:
    nm = names(value_map=VALUES)
    assert (
        refusal(lambda: ev.update_item(dict(ITEM), expr.update(text, nm), nm))
        == "ValidationException"
    )


def test_set_arithmetic_and_functions() -> None:
    nm = names(value_map={":one": {"N": "1"}, ":tail": {"L": [{"S": "z"}]}, ":v": {"S": "new"}})
    done = ev.update_item(
        dict(ITEM),
        expr.update(
            "SET n = n + :one, s2 = if_not_exists(s, :v), "
            "ns2 = if_not_exists(nope, :v), l = list_append(l, :tail), "
            "l2 = list_append(:tail, l)",
            nm,
        ),
        nm,
    )
    assert done["n"] == {"N": "3"}
    assert done["s2"] == {"S": "banana"}
    assert done["ns2"] == {"S": "new"}
    assert done["l"]["L"][-1] == {"S": "z"}
    assert done["l2"]["L"][0] == {"S": "z"}


def test_set_and_remove_reach_into_lists_and_maps() -> None:
    nm = names(value_map={":v": {"S": "y"}, ":w": {"N": "9"}})
    done = ev.update_item(
        dict(ITEM),
        expr.update("SET l[1] = :v, m.deep.y = :w REMOVE m.k", nm),
        nm,
    )
    assert done["l"] == {"L": [{"N": "1"}, {"S": "y"}]}
    assert done["m"]["M"]["deep"]["M"]["y"] == {"N": "9"}
    assert "k" not in done["m"]["M"]


def test_set_past_the_end_of_a_list_appends() -> None:
    nm = names(value_map={":v": {"S": "tail"}})
    done = ev.update_item(dict(ITEM), expr.update("SET l[9] = :v", nm), nm)
    assert done["l"]["L"][-1] == {"S": "tail"}


def test_set_into_a_missing_parent_is_refused() -> None:
    nm = names(value_map={":v": {"S": "x"}})
    text = "SET nowhere.deeper = :v"
    assert (
        refusal(lambda: ev.update_item(dict(ITEM), expr.update(text, nm), nm))
        == "ValidationException"
    )


def test_remove_of_a_missing_path_changes_nothing() -> None:
    nm = names()
    done = ev.update_item(dict(ITEM), expr.update("REMOVE nope, m.nope.x, l[7]", nm), nm)
    assert done == ITEM


def test_a_projection_shows_the_named_paths_only() -> None:
    nm = names({"#k": "k"})
    paths = expr.projection("s, m.#k, l[1], nope", nm)
    shown = ev.project(ITEM, paths)
    assert shown == {"s": {"S": "banana"}, "m": {"M": {"k": {"S": "v"}}}, "l": {"L": [{"S": "x"}]}}


def test_a_key_condition_splits_into_its_parts() -> None:
    nm = names({"#p": "pk"}, {":p": {"S": "p1"}, ":lo": {"N": "1"}, ":hi": {"N": "9"}})
    expr.key_condition("#p = :p AND sk BETWEEN :lo AND :hi", nm)
    assert nm.used == {"#p", ":p", ":lo", ":hi"}


@pytest.mark.parametrize(
    "text",
    ["SET", "SET n", "SET n =", "REMOVE", "FROB n = :v", "SET n = :v,", "ADD", "DELETE"],
)
def test_update_text_that_is_malformed_is_refused(text: str) -> None:
    nm = names(value_map={":v": {"S": "x"}})
    assert refusal(lambda: expr.update(text, nm)) == "ValidationException"


def test_a_value_placeholder_is_checked_when_it_is_read() -> None:
    nm = names(value_map={})
    assert refusal(lambda: expr.condition("n = :undefined", nm)) == "ValidationException"


def test_a_removed_set_member_and_a_list_element_leave_the_rest() -> None:
    nm = names(value_map={":a": {"SS": ["a"]}})
    without_a = ev.update_item({"ss": {"SS": ["a"]}}, expr.update("DELETE ss :a", nm), nm)
    assert "ss" not in without_a
    shorter = ev.update_item(dict(ITEM), expr.update("REMOVE l[0]", nm), nm)
    assert shorter["l"] == {"L": [{"S": "x"}]}
    assert ev.update_item({}, expr.update("DELETE ss :a", nm), nm) == {}


def test_a_set_difference_keeps_the_other_members() -> None:
    nm = names(value_map={":rm": {"SS": ["a", "z"]}})
    done = ev.update_item(dict(ITEM), expr.update("DELETE ss :rm", nm), nm)
    assert sorted(done["ss"]["SS"]) == ["b", "c"]
