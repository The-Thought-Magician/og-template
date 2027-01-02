"""Whole numbers from the JSON form of a Bigtable request.

A number comes as a JSON number or as a string of digits (int64 fields do). Anything else, such as
a word or a fraction, is refused with the cloud's 400 error, and never raises a server error.
"""

from typing import Any

from app.cloud.data import google_names as n


def whole(value: Any, what: str) -> int:
    """The integer of one field. Booleans and fractions are not whole numbers here."""
    if isinstance(value, bool | float):
        raise n.bad(f"{what} is a whole number.")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise n.bad(f"{what} is a whole number.") from None
