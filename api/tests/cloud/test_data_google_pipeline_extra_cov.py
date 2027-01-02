"""The array functions that take a count or a position, checked in expressions: a negative count or
length gives no array, so the stage that uses it sees an absent value."""

from .test_data_google_pipeline_units import call, ev, num

ARRAY = {"arrayValue": {"values": [num(1), num(2), num(3)]}}


def test_a_negative_count_gives_no_first_or_last_items() -> None:
    assert ev(call("array_first_n", ARRAY, num(-1))) is None
    assert ev(call("array_last_n", ARRAY, num(-1))) is None


def test_a_negative_length_gives_no_slice() -> None:
    assert ev(call("array_slice", ARRAY, num(0), num(-2))) is None
    assert ev(call("array_slice", ARRAY, num(1), num(2))) == {
        "arrayValue": {"values": [num(2), num(3)]}
    }


def test_a_count_that_is_not_an_integer_gives_no_array() -> None:
    text = {"stringValue": "2"}
    assert ev(call("array_first_n", ARRAY, text)) is None
    assert ev(call("array_slice", ARRAY, num(0), text)) is None
