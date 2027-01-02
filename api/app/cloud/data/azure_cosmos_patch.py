"""The operations of a Cosmos patch: the JSON-pointer paths, the fields a patch may not touch, and
the operations applied to one document. The document is copied by the caller, so a refusal
leaves the stored row as it was.
"""

from typing import Any

from app.cloud.data import azure_cosmos_eval as evaluate
from app.cloud.data.azure_errors import Failure, cosmos

SYSTEM = frozenset({"_rid", "_self", "_etag", "_ts", "_attachments", "_lsn"})


def _refuse(message: str) -> Failure:
    return cosmos("BadRequest", message, 400)


def _path_steps(path: str) -> list[str]:
    if not path.startswith("/"):
        raise _refuse("A patch path starts with /.")
    steps = [part.replace("~1", "/").replace("~0", "~") for part in path.split("/")[1:]]
    if not steps or any(step == "" for step in steps):
        raise _refuse("A patch path names each field.")
    return steps


def protected_of(paths: list[str]) -> frozenset[tuple[str, ...]]:
    """The fields a patch may not touch: the id, the system fields and each partition key path."""
    keys = [tuple(path.strip("/").split("/")) for path in paths]
    return frozenset({("id",), *((name,) for name in SYSTEM), *keys})


def _related(steps: list[str], protected: frozenset[tuple[str, ...]]) -> bool:
    """True when a patch path is a protected path, or above one or below one: changing a parent of
    a partition key field changes the key too."""
    for path in protected:
        shared = min(len(path), len(steps))
        if tuple(steps[:shared]) == path[:shared]:
            return True
    return False


def _apply(doc: dict[str, Any], op: dict[str, Any], protected: frozenset[tuple[str, ...]]) -> None:
    kind = op.get("op")
    path = op.get("path")
    if not isinstance(path, str) or kind not in ("add", "set", "replace", "remove", "incr"):
        raise _refuse("A patch operation needs a known op and a path.")
    steps = _path_steps(path)
    if _related(steps, protected):
        raise _refuse("A patch cannot change the id, the partition key or a system field.")
    parent = doc
    for step in steps[:-1]:
        if not isinstance(parent.get(step), dict):
            if kind != "add" and kind != "set":
                raise _refuse("A patch path does not exist in the document.")
            parent[step] = {}
        parent = parent[step]
    last = steps[-1]
    if kind in ("replace", "remove", "incr") and last not in parent:
        raise _refuse("A patch path does not exist in the document.")
    if kind in ("add", "set", "replace"):
        parent[last] = op.get("value")
    elif kind == "remove":
        del parent[last]
    else:
        current, amount = parent[last], op.get("value")
        if not (evaluate._is_number(current) and evaluate._is_number(amount)):
            raise _refuse("An incr patch needs a number in the document and in the value.")
        parent[last] = current + amount
