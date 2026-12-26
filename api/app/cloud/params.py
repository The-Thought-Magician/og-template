"""Reads the values of a request, which anyone may fill with anything."""

from collections.abc import Mapping
from typing import Any, cast

from app.cloud.errors import CloudError, invalid

Params = Mapping[str, Any]


def text(params: Params, name: str) -> str:
    value = optional_text(params, name)
    if value is None:
        raise CloudError("MissingParameter", f"The request must contain the parameter {name}.")
    return value


def optional_text(params: Params, name: str) -> str | None:
    value = params.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise invalid(f"{name} must be a string.")
    return value


def number(params: Params, name: str, low: int, high: int, default: int | None) -> int | None:
    value = params.get(name)
    if value is None:
        return default
    try:
        # The query protocol sends every value as text.
        found = int(value) if isinstance(value, str | int) else None
    except ValueError:
        found = None
    if found is None or not low <= found <= high:
        raise invalid(f"{name} must be a whole number from {low} to {high}.")
    return found


def texts(params: Params, name: str) -> list[str]:
    value: object = params.get(name, [])
    if not isinstance(value, list):
        raise invalid(f"{name} must be a list of strings.")
    items = cast("list[object]", value)
    if not all(isinstance(item, str) for item in items):
        raise invalid(f"{name} must be a list of strings.")
    return cast("list[str]", items)


def mapping(params: Params, name: str) -> dict[str, Any]:
    value: object = params.get(name, {})
    if not isinstance(value, dict):
        raise invalid(f"{name} must be a map.")
    return cast("dict[str, Any]", value)


def text_map(params: Params, name: str) -> dict[str, str]:
    value = mapping(params, name)
    if not all(isinstance(item, str) for item in value.values()):
        raise invalid(f"{name} must be a map of strings.")
    return value
