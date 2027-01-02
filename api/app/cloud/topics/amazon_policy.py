"""Delivery policies (how a push is retried, and its content type) and filter policies (which
messages a subscription gets). Each is checked when it is set, and applied when a message goes
out. A delivery policy maps onto the push rule of app/cloud/topics/push.py; its backoff shape is
an approximation, as noted in the docs."""

import json
import math
import operator
from collections.abc import Callable
from typing import Any

from app.cloud.topics import amazon_refused, push
from app.cloud.topics.amazon_common import invalid, json_object

DEFAULT_TYPE = "text/plain; charset=UTF-8"
# An http answer is done when 2xx, tried again when 429 or 5xx, and dead for any other status.
ANSWERS = push.Answers(ok=((200, 299),), retry=((429, 429), (500, 599)))
SCOPES = ("MessageAttributes", "MessageBody")
BACKOFF = ("linear", "arithmetic", "geometric", "exponential")
HEALTHY = "healthyRetryPolicy"
# name: (lowest, highest, default), as SNS's delivery policy gives them.
LIMITS: dict[str, tuple[int, int, int]] = {
    "numRetries": (0, 100, 3),
    "numNoDelayRetries": (0, 100, 0),
    "numMinDelayRetries": (0, 100, 0),
    "numMaxDelayRetries": (0, 100, 0),
    "minDelayTarget": (1, 3600, 20),
    "maxDelayTarget": (1, 3600, 20),
}
OPS: dict[str, Callable[[float, float], bool]] = {
    "=": operator.eq,
    ">": operator.gt,
    "<": operator.lt,
    ">=": operator.ge,
    "<=": operator.le,
}
NOT_A_FILTER = "A filter policy is a JSON object of property names, each with a list of values."


def _healthy(policy: dict[str, Any]) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for key, value in policy.items():
        if key == "backoffFunction":
            if value not in BACKOFF:
                raise invalid(f"backoffFunction is one of {', '.join(BACKOFF)}.")
        elif key in LIMITS:
            low, high, _ = LIMITS[key]
            if isinstance(value, bool) or not isinstance(value, int):
                raise invalid(f"{key} must be a whole number from {low} to {high}.")
            if not low <= value <= high:
                raise invalid(f"{key} must be a whole number from {low} to {high}.")
        else:
            raise invalid(f"healthyRetryPolicy has no {key}.")
        found[key] = value
    numbers = {name: found.get(name, default) for name, (_, _, default) in LIMITS.items()}
    if numbers["minDelayTarget"] > numbers["maxDelayTarget"]:
        raise invalid("minDelayTarget is larger than maxDelayTarget.")
    without_backoff = (
        numbers["numNoDelayRetries"] + numbers["numMinDelayRetries"] + numbers["numMaxDelayRetries"]
    )
    if without_backoff > numbers["numRetries"]:
        raise invalid("The retries without backoff are more than numRetries.")
    return {**numbers, "backoffFunction": found.get("backoffFunction", "linear")}


def delivery_policy(raw: str) -> str:
    """Checks a delivery policy, and returns it as it was given."""
    policy = json_object(raw, "DeliveryPolicy")
    for key, value in policy.items():
        if key == "throttlePolicy":
            raise invalid(amazon_refused.THROTTLE)
        if key == HEALTHY:
            if not isinstance(value, dict):
                raise invalid("healthyRetryPolicy must be a JSON object.")
            _healthy(value)
        elif key == "requestPolicy":
            if not isinstance(value, dict) or set(value) - {"headerContentType"}:
                raise invalid("requestPolicy has only headerContentType.")
            content = value.get("headerContentType", DEFAULT_TYPE)
            if not isinstance(content, str) or not 1 <= len(content) <= 256:
                raise invalid("headerContentType is text of 1 to 256 characters.")
        else:
            raise invalid(f"DeliveryPolicy has no {key}.")
    return raw


def retry_of(raw: str | None) -> push.Retry:
    """The push rule of a delivery policy, or of the default policy when none is set."""
    policy = json_object(raw, "DeliveryPolicy") if raw is not None else {}
    healthy = _healthy(policy.get(HEALTHY, {}))
    linear = healthy["backoffFunction"] in ("linear", "arithmetic")
    return push.Retry(
        first=float(healthy["minDelayTarget"]),
        largest=float(healthy["maxDelayTarget"]),
        doublings=0 if linear else 100,
        attempts=int(healthy["numRetries"]) + 1,
        immediate=int(healthy["numNoDelayRetries"]),
    )


def content_type(raw: str | None) -> str:
    if raw is None:
        return DEFAULT_TYPE
    request = json_object(raw, "DeliveryPolicy").get("requestPolicy", {})
    return str(request.get("headerContentType", DEFAULT_TYPE))


def filter_policy(raw: str) -> str:
    """Checks a filter policy, and returns it as it was given."""
    _level(json_object(raw, "FilterPolicy"))
    return raw


def _level(policy: dict[str, Any]) -> None:
    for key, conditions in policy.items():
        if key == "$or":
            if not isinstance(conditions, list) or not conditions:
                raise invalid(NOT_A_FILTER)
            for alternative in conditions:
                if not isinstance(alternative, dict):
                    raise invalid(NOT_A_FILTER)
                _level(alternative)
        elif isinstance(conditions, dict):
            _level(conditions)
        elif isinstance(conditions, list) and conditions:
            for condition in conditions:
                _condition(condition)
        else:
            raise invalid(NOT_A_FILTER)


def _condition(condition: Any) -> None:
    if isinstance(condition, str):
        return
    if isinstance(condition, int | float) and not isinstance(condition, bool):
        return
    if not isinstance(condition, dict) or len(condition) != 1:
        raise invalid(NOT_A_FILTER)
    ((name, arg),) = condition.items()
    if name == "ip-address":
        raise invalid(amazon_refused.IP)
    if name in ("prefix", "suffix", "equals-ignore-case"):
        if not isinstance(arg, str):
            raise invalid(NOT_A_FILTER)
    elif name == "anything-but":
        for option in arg if isinstance(arg, list) else [arg]:
            _condition(option)
    elif name == "numeric":
        _numeric_check(arg)
    elif name == "exists":
        if not isinstance(arg, bool):
            raise invalid(NOT_A_FILTER)
    else:
        raise invalid(NOT_A_FILTER)


def _numeric_check(arg: Any) -> None:
    if not isinstance(arg, list) or len(arg) not in (2, 4):
        raise invalid("numeric takes an operator and a number, twice at most.")
    for index in range(0, len(arg), 2):
        op, bound = arg[index], arg[index + 1]
        if op not in OPS or isinstance(bound, bool) or not isinstance(bound, int | float):
            raise invalid("numeric takes =, >, <, >= or <= and a number.")


def attribute_node(attributes: dict[str, dict[str, str]]) -> dict[str, Any]:
    """The message attributes as a filter reads them. A String.Array is its list of texts."""
    node: dict[str, Any] = {}
    for name, entry in attributes.items():
        value = entry.get("StringValue") or entry.get("BinaryValue") or ""
        node[name] = _array(value) if entry.get("DataType") == "String.Array" else value
    return node


def _array(text: str) -> list[Any]:
    try:
        data: object = json.loads(text)
    except (ValueError, RecursionError):
        return [text]
    return data if isinstance(data, list) else [text]


def body_node(text: str) -> dict[str, Any] | None:
    """The message body as a filter reads it, or None when it is not a JSON object."""
    try:
        data: object = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def matches(policy: dict[str, Any], node: dict[str, Any]) -> bool:
    return all(_key(key, conditions, node) for key, conditions in policy.items())


def _key(key: str, conditions: Any, node: dict[str, Any]) -> bool:
    if key == "$or":
        return any(matches(alternative, node) for alternative in conditions)
    if key not in node:
        return isinstance(conditions, list) and {"exists": False} in conditions
    value = node[key]
    if isinstance(conditions, dict):
        if isinstance(value, dict):
            return matches(conditions, value)
        return isinstance(value, list) and any(
            isinstance(item, dict) and matches(conditions, item) for item in value
        )
    if {"exists": True} in conditions:
        return True
    values = value if isinstance(value, list) else [value]
    return any(_one(condition, item) for condition in conditions for item in values)


def _one(condition: Any, value: Any) -> bool:
    if isinstance(value, dict | list):
        return False
    if isinstance(condition, dict):
        ((name, arg),) = condition.items()
        return _matcher(name, arg, value)
    if isinstance(condition, str):
        return isinstance(value, str) and value == condition
    number = _number(value)
    return number is not None and number == condition


def _matcher(name: str, arg: Any, value: Any) -> bool:
    if name == "exists":
        return bool(arg)
    if name == "anything-but":
        return not any(_one(option, value) for option in (arg if isinstance(arg, list) else [arg]))
    if name == "numeric":
        return _in_range(arg, value)
    if not isinstance(value, str):
        return False
    if name == "prefix":
        return value.startswith(arg)
    if name == "suffix":
        return value.endswith(arg)
    return value.lower() == arg.lower()


def _in_range(arg: list[Any], value: Any) -> bool:
    number = _number(value)
    if number is None:
        return False
    return all(OPS[op](number, bound) for op, bound in zip(arg[0::2], arg[1::2], strict=True))


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            return None
        return number if math.isfinite(number) else None
    return None
