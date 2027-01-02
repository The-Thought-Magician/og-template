"""Vector functions of Firestore pipelines and the nearest-vector ordering of the find_nearest
stage.

A vector is an array of numbers. The three measures are euclidean, cosine and dot_product, named
as the client names them in its stage arguments. For nearest-first ordering a smaller distance is
nearer; the dot product is used as its negative, as google_query does. The functions here are
plain: the expression evaluator gives them the values of their arguments.
"""

import math
from collections.abc import Sequence
from typing import Any, TypeVar

from app.cloud.data import google_values as v
from app.cloud.data.google_pipeline_base import Stored, _body, _int, _kind, bad

T = TypeVar("T")
MEASURES = ("euclidean", "cosine", "dot_product")


def vector_of(value: Stored) -> list[float] | None:
    """The numbers of an array value, or None when the value is not an array of numbers."""
    if value is None or _kind(value) != "arrayValue":
        return None
    out = [v.number_of(item) for item in _body(value).get("values", [])]
    if any(number is None for number in out):
        return None
    return [float(number) for number in out]  # type: ignore[arg-type]


def _pair(args: list[Stored]) -> tuple[list[float], list[float]] | None:
    left, right = vector_of(args[0]), vector_of(args[1])
    if left is None or right is None:
        return None
    if len(left) != len(right):
        raise bad("Two vectors have different lengths, so they cannot be compared.")
    return left, right


def _dot(left: Sequence[float], right: Sequence[float]) -> float:
    return sum(a * b for a, b in zip(left, right, strict=True))


def distance(measure: str, left: Sequence[float], right: Sequence[float]) -> float:
    """The distance for the ordering of find_nearest: smaller is nearer."""
    if measure == "euclidean":
        return math.sqrt(sum((a - b) ** 2 for a, b in zip(left, right, strict=True)))
    if measure == "cosine":
        norms = math.sqrt(sum(a * a for a in left) * sum(b * b for b in right))
        return 1.0 if norms == 0 else 1.0 - _dot(left, right) / norms
    if measure == "dot_product":
        return -_dot(left, right)
    raise bad("A distance measure is euclidean, cosine or dot_product.")


def nearest[T](
    entries: list[tuple[T, Stored]], query: list[float], measure: str, limit: int | None
) -> list[tuple[float, T]]:
    """The entries whose vector has the query's length, nearest first, at most `limit` of them.
    An entry with no vector, or one of another length, is left out."""
    if measure not in MEASURES:
        raise bad("A distance measure is euclidean, cosine or dot_product.")
    scored = []
    for item, value in entries:
        vector = vector_of(value)
        if vector is None or len(vector) != len(query):
            continue
        scored.append((distance(measure, vector, query), item))
    scored.sort(key=lambda pair: pair[0])
    return scored if limit is None else scored[:limit]


def _cosine(args: list[Stored]) -> Stored:
    pair = _pair(args)
    if pair is None:
        return None
    return {"doubleValue": distance("cosine", *pair)}


def _euclidean(args: list[Stored]) -> Stored:
    pair = _pair(args)
    if pair is None:
        return None
    return {"doubleValue": distance("euclidean", *pair)}


def _dot_product(args: list[Stored]) -> Stored:
    pair = _pair(args)
    if pair is None:
        return None
    return {"doubleValue": _dot(*pair)}


def _length(args: list[Stored]) -> Stored:
    vector = vector_of(args[0])
    return None if vector is None else _int(len(vector))


VEC: dict[str, Any] = {
    "cosine_distance": _cosine,
    "euclidean_distance": _euclidean,
    "dot_product": _dot_product,
    "vector_length": _length,
}
