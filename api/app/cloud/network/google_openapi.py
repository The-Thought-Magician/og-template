"""Reads the OpenAPI 2.0 document of an API config into the routes the proxy serves. Each
operation goes to the address of its `x-google-backend`, which the operation, its path or the
document may set, nearest first. The document is read as JSON only: a YAML document is refused,
because no YAML reader is in the app. Only the backend settings that the proxy can keep are
accepted; the others are refused with a plain sentence, and never ignored."""

import base64
import binascii
import json
from typing import Any

from app.cloud.network import google_targets as targets
from app.cloud.network import proxy
from app.cloud.network.google_values import invalid, not_built

METHODS = ("get", "put", "post", "delete", "options", "head", "patch")
BACKEND_KEYS = {"address", "deadline", "path_translation", "protocol"}
MAX_PATHS = 2000


def document_of(contents: str, limit: int) -> dict[str, Any]:
    """The document from its base64 `contents`, as JSON."""
    try:
        raw = base64.b64decode(contents, validate=True)
    except (binascii.Error, ValueError):
        raise invalid("The contents of the OpenAPI document must be base64.") from None
    if len(raw) > limit:
        raise invalid("The OpenAPI document is too large for this machine.")
    try:
        value = json.loads(raw)
    except ValueError:
        if raw.lstrip().startswith(b"{"):
            raise invalid("The OpenAPI document is not valid JSON.") from None
        raise not_built(
            "An OpenAPI document must be JSON here; YAML is not read by this machine."
        ) from None
    if not isinstance(value, dict):
        raise invalid("The OpenAPI document must be a JSON object.")
    return value


def _backend(*levels: Any) -> dict[str, Any] | None:
    for level in levels:
        if isinstance(level, dict) and "x-google-backend" in level:
            backend = level["x-google-backend"]
            if not isinstance(backend, dict):
                raise invalid("x-google-backend must be an object with an address.")
            return backend
    return None


def _check_backend(backend: dict[str, Any]) -> str:
    unknown = set(backend) - BACKEND_KEYS
    if unknown:
        raise not_built(f"The backend setting {sorted(unknown)[0]} is not run here.")
    if backend.get("path_translation") not in (None, "APPEND_PATH_TO_ADDRESS"):
        raise not_built("Only APPEND_PATH_TO_ADDRESS is run here; the path of the request is sent.")
    if backend.get("protocol") not in (None, "http/1.1", "h2", "h2c"):
        raise invalid("The backend protocol must be http/1.1, h2 or h2c.")
    if backend.get("protocol") in ("h2", "h2c"):
        raise not_built("HTTP/2 to a backend is not run here; use http/1.1.")
    if "address" not in backend:
        raise invalid("An x-google-backend needs an address.")
    return targets.address(str(backend["address"]))


def _security(document: dict[str, Any]) -> None:
    for definition in (document.get("securityDefinitions") or {}).values():
        if isinstance(definition, dict) and "x-google-issuer" in definition:
            raise not_built("Tokens from Google's issuers are not checked here; remove the issuer.")


def routes(document: dict[str, Any]) -> list[proxy.Route]:
    """The proxy routes of one document: one per method, path and backend address. The request
    path is appended to the address, as Google's default path translation does."""
    if str(document.get("swagger")) != "2.0":
        raise invalid('The OpenAPI document must be version 2.0, as `swagger: "2.0"`.')
    _security(document)
    paths = document.get("paths")
    if not isinstance(paths, dict) or not paths:
        raise invalid("The OpenAPI document has no paths.")
    if len(paths) > MAX_PATHS:
        raise not_built("The document has more paths than this machine runs.")
    base = str(document.get("basePath") or "").rstrip("/")
    root = _backend(document)
    out: list[proxy.Route] = []
    for path, item in paths.items():
        if not isinstance(path, str) or not path.startswith("/") or not isinstance(item, dict):
            raise invalid(f"The path {path} is not valid.")
        if "?" in path or "#" in path:
            raise invalid(f"The path {path} holds a query or a fragment, which is not allowed.")
        nearest = _backend(item) or root
        for method, operation in item.items():
            if method not in METHODS:
                continue
            if not isinstance(operation, dict):
                raise invalid(f"The operation {method} of {path} is not valid.")
            chosen = _backend(operation) or nearest
            if chosen is None:
                raise invalid(f"The operation {method.upper()} {path} has no x-google-backend.")
            target = _check_backend(chosen)
            forward = proxy.Forward(targets=(target,), append=True)
            out.append(proxy.Route(method.upper(), base + path, forward))
    return out
