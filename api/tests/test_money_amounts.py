"""Amounts as whole smallest units: the decimals of a currency, and what a person may type."""

import pytest

from app.money.amounts import decimals_of, show, to_minor


@pytest.mark.parametrize(
    ("currency", "decimals"),
    [("JPY", 0), ("KRW", 0), ("INR", 2), ("USD", 2), ("KWD", 3), ("BHD", 3)],
)
def test_the_decimals_come_from_the_currency(currency: str, decimals: int) -> None:
    assert decimals_of(currency) == decimals


@pytest.mark.parametrize(
    ("text", "decimals", "minor"),
    [
        ("450", 0, 450),
        ("12.50", 2, 1250),
        (" 12.5 ", 2, 1250),
        ("1,234.5", 2, 123450),
        ("1,234,567", 0, 1234567),
        ("1.250", 3, 1250),
    ],
)
def test_a_typed_amount_becomes_smallest_units(text: str, decimals: int, minor: int) -> None:
    assert to_minor(text, decimals) == minor


@pytest.mark.parametrize(
    "text",
    ["", "abc", "1,5", "1,23", "0", "-3", "nan", "inf", "12.345", "1000000000000000"],
)
def test_a_typed_amount_is_refused_when_it_is_not_a_plain_positive_amount(text: str) -> None:
    with pytest.raises(ValueError):
        to_minor(text, 2)


def test_too_many_places_name_the_currency_places() -> None:
    with pytest.raises(ValueError, match="at most 0 decimal places"):
        to_minor("450.5", 0)


def test_an_amount_is_shown_with_its_places() -> None:
    assert show(1250, 2) == "12.50"
    assert show(450, 0) == "450"
    assert show(1, 3) == "0.001"
