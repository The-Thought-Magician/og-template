"""The typed sort columns of an item's sort key, pure: a string goes to the string column, a number
to the number column, a binary to the binary column, and a missing key or any other kind leaves
all three empty, so the database never sorts a value as the wrong type."""

from app.cloud.data import amazon_types as types


def test_a_string_sort_key_fills_only_the_string_column() -> None:
    assert types.typed_sort_columns({"S": "b"}) == {"rk_s": "b", "rk_n": None, "rk_b": None}


def test_a_number_sort_key_fills_only_the_number_column() -> None:
    cols = types.typed_sort_columns({"N": "2.5"})
    assert cols["rk_n"] == types.decode_number("2.5")
    assert cols["rk_s"] is None and cols["rk_b"] is None


def test_a_binary_sort_key_fills_only_the_binary_column() -> None:
    assert types.typed_sort_columns({"B": "AQI="}) == {
        "rk_s": None,
        "rk_n": None,
        "rk_b": b"\x01\x02",
    }


def test_a_missing_sort_key_fills_no_column() -> None:
    assert types.typed_sort_columns(None) == {"rk_s": None, "rk_n": None, "rk_b": None}


def test_a_kind_that_is_not_a_sort_type_fills_no_column() -> None:
    assert types.typed_sort_columns({"SS": ["a"]}) == {"rk_s": None, "rk_n": None, "rk_b": None}
