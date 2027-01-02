"""Reads a Google call's address, query and body for Cloud SQL and Memorystore.

An address is its words and values in turn: `projects/p/instances/i/users`. Words sit at even
places and values at odd ones, so the shape `projects/*/instances/*/users` names the call. A verb
comes after a colon on the last piece: `projects/p/instances/i:start`. Pieces are decoded one by
one, so an encoded slash stays inside its value.
"""

import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, unquote

from app.cloud import auth, secret_store
from app.cloud.call import Call, Refused, Request

# The query names every Google client sends, which are accepted and do nothing.
STANDARD_QUERY = frozenset(
    {
        "alt",
        "$alt",
        "prettyPrint",
        "fields",
        "key",
        "quotaUser",
        "userIp",
        "access_token",
        "oauth_token",
        "callback",
        "$.xgafv",
        "uploadType",
        "upload_protocol",
    }
)
MAX_PAGE = 1000


@dataclass(frozen=True)
class Route:
    method: str
    # The words with `*` for each value, and the verb after a colon if there is one.
    shape: str
    values: tuple[str, ...]
    query: dict[str, str]
    body: dict[str, Any]


def bad(message: str) -> Refused:
    return Refused("INVALID_ARGUMENT", message, 400)


def parse(request: Request, prefix: str) -> Route:
    """The route of the call. A path outside the prefix is not one of this server's calls."""
    if not request.raw_path.startswith(prefix):
        raise Refused("NOT_FOUND", "This address is not one of this server's calls.", 404)
    pieces = request.raw_path[len(prefix) :].split("/")
    name, _, verb = pieces[-1].partition(":")
    pieces[-1] = name
    words = [unquote(piece) for piece in pieces]
    shape = "/".join(piece if index % 2 == 0 else "*" for index, piece in enumerate(words))
    if verb:
        shape += f":{verb}"
    values = tuple(piece for index, piece in enumerate(words) if index % 2 == 1)
    return Route(
        method=request.method,
        shape=shape,
        values=values,
        query=dict(parse_qsl(request.query, keep_blank_values=True)),
        body=body_of(request),
    )


def body_of(request: Request) -> dict[str, Any]:
    """The JSON object in the body; an empty body is an empty object."""
    if not request.body:
        return {}
    try:
        data: object = json.loads(request.body)
    except (ValueError, RecursionError):
        raise bad("The request body is not valid JSON.") from None
    if not isinstance(data, dict):
        raise bad("The request body must be a JSON object.")
    return data


def only_keys(data: dict[str, Any], allowed: frozenset[str], what: str) -> None:
    """Refuses a field the resource does not have, as Google's parser does."""
    for key in data:
        if key not in allowed:
            raise bad(f"Unknown {what} {key!r}.")


def check_query(query: dict[str, str], allowed: frozenset[str]) -> None:
    """Refuses a query name this call does not take. Nothing is ignored silently."""
    for key in query:
        if key not in allowed and key not in STANDARD_QUERY:
            raise bad(f"The query name {key!r} is not built for this call.")


def page_window(
    call: Call, query: dict[str, str], size_key: str, digest: str
) -> tuple[int, str | None]:
    """The page size, and the name the page starts after. A token of another list is refused."""
    try:
        size = int(query.get(size_key, "0") or 0)
    except ValueError:
        raise bad(f"{size_key} must be a whole number.") from None
    if size < 0:
        raise bad(f"{size_key} cannot be negative.")
    size = min(size or 100, MAX_PAGE)
    token = query.get("pageToken")
    if not token:
        return size, None
    try:
        position = secret_store.open_page(
            auth.server_secret(call.settings), token, "google", digest
        )
    except secret_store.PageError:
        raise bad("The page token is not valid for this list.") from None
    after = position.get("after")
    if not isinstance(after, str):
        raise bad("The page token is not valid for this list.")
    return size, after


def next_page(call: Call, digest: str, last_name: str) -> str:
    return secret_store.seal_page(
        auth.server_secret(call.settings), "google", digest, {"after": last_name}
    )
