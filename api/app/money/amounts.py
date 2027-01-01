"""Money as whole numbers: an amount is an integer in the smallest unit of its currency."""

import re
from decimal import Decimal, InvalidOperation

ZERO_DECIMALS = frozenset(
    {
        "BIF",
        "CLP",
        "DJF",
        "GNF",
        "ISK",
        "JPY",
        "KMF",
        "KRW",
        "PYG",
        "RWF",
        "UGX",
        "VND",
        "VUV",
        "XAF",
        "XOF",
        "XPF",
    }
)
THREE_DECIMALS = frozenset({"BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"})
# Larger amounts are refused, so that a sum of them always fits a 64 bit integer.
MAX_MINOR = 10**15
THOUSANDS = re.compile(r"[0-9]{1,3}(,[0-9]{3})+(\.[0-9]+)?")
NOT_AN_AMOUNT = "Use a number, such as 450 or 12.50."
NOT_POSITIVE = "Use an amount above zero."
TOO_MANY_PLACES = "Use at most {places} decimal places for this currency."
TOO_LARGE = "Use a smaller amount."


def decimals_of(currency: str) -> int:
    """The places after the point in the currency's smallest unit: JPY 0, INR 2, KWD 3."""
    if currency in ZERO_DECIMALS:
        return 0
    if currency in THREE_DECIMALS:
        return 3
    return 2


def to_minor(text: str, decimals: int) -> int:
    """The smallest units of a positive amount written as `text`, such as 12.50 at 2 places."""
    cleaned = text.strip()
    if "," in cleaned and THOUSANDS.fullmatch(cleaned) is None:
        raise ValueError(NOT_AN_AMOUNT)
    try:
        value = Decimal(cleaned.replace(",", ""))
    except InvalidOperation:
        raise ValueError(NOT_AN_AMOUNT) from None
    if not value.is_finite():
        raise ValueError(NOT_AN_AMOUNT)
    if value <= 0:
        raise ValueError(NOT_POSITIVE)
    minor = value.scaleb(decimals)
    if minor != minor.to_integral_value():
        raise ValueError(TOO_MANY_PLACES.format(places=decimals))
    if minor > MAX_MINOR:
        raise ValueError(TOO_LARGE)
    return int(minor)


def show(minor: int, decimals: int) -> str:
    """An amount in smallest units as the text a person reads, such as 1250 at 2 places: 12.50."""
    return f"{Decimal(minor).scaleb(-decimals):.{decimals}f}"
