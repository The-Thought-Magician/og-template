"""Finds the public key an SDK sends: in X-Sentry-Auth, in the sentry_key query, or in the DSN of
an envelope header. Each way must agree with the others when more than one is given.
"""

import re
from urllib.parse import urlsplit

from fastapi import Request

from app.errors.envelope import Malformed

KEY = re.compile(r"^[0-9a-fA-F]{32}$")


class Refused(Exception):
    """No key, or keys that disagree. The text is safe to send back."""


def _header_key(value: str) -> str | None:
    """The sentry_key inside `Sentry sentry_version=7, sentry_key=..., sentry_client=...`."""
    prefix, _, rest = value.partition(" ")
    if prefix != "Sentry":
        return None
    for part in rest.split(","):
        name, _, text = part.strip().partition("=")
        if name == "sentry_key":
            return text
    return None


def dsn_key(dsn: str) -> str | None:
    """The public key in a DSN such as https://<key>@host/<project>."""
    try:
        return urlsplit(dsn).username
    except ValueError:
        return None


def found_keys(request: Request, envelope_dsn: str | None) -> set[str]:
    keys: set[str] = set()
    header = request.headers.get("x-sentry-auth")
    if header and (key := _header_key(header)):
        keys.add(key)
    if query := request.query_params.get("sentry_key"):
        keys.add(query)
    if envelope_dsn and (key := dsn_key(envelope_dsn)):
        keys.add(key)
    return keys


def one_key(request: Request, envelope_dsn: str | None = None) -> str:
    """The one key the request sends. Nothing, or two different keys, is refused."""
    keys = found_keys(request, envelope_dsn)
    if not keys:
        raise Refused("Send the project key in X-Sentry-Auth or sentry_key.")
    if len(keys) > 1:
        raise Refused("The project keys in the request do not match.")
    (key,) = keys
    if not KEY.match(key):
        raise Refused("The project key is not valid.")
    return key


def envelope_header_dsn(header: dict[str, object]) -> str | None:
    """The dsn field of an envelope header, when it is text, else nothing."""
    value = header.get("dsn")
    if value is None:
        return None
    if not isinstance(value, str):
        raise Malformed("The dsn in the envelope header is not text.")
    return value
