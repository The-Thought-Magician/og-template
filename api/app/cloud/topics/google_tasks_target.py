"""Cloud Tasks' HTTP parts: a task's httpRequest, and a queue's httpTarget that is laid over each
task. Checks here refuse a URL the sender would not call, a header Cloud Tasks sets itself, and an
OAuth token, which needs Google's own token service.

Where the queue's target and the task both give a value, the queue's value is used: its method,
its header overrides, and its URI parts, as the enforce mode says. The target is applied when the
task is made, so a task keeps the target it was made with. These are our readings of the docs,
not run against Google; see the docs.
"""

from typing import Any
from urllib.parse import urlsplit, urlunsplit

from app.cloud.topics import google_values as v
from app.cloud.topics import push

OAUTH = "OAuth tokens are not built: they need Google's own token service."
BODY_METHODS = ("POST", "PUT", "PATCH")
MAX_URL = 2083
RESERVED = ("x-google-", "x-appengine-")
SET_BY_SERVER = ("host", "content-length")
SCHEME_URL = {"SCHEME_UNSPECIFIED": "", "HTTP": "http", "HTTPS": "https"}
MODES = ("URI_OVERRIDE_ENFORCE_MODE_UNSPECIFIED", "IF_NOT_EXISTS", "ALWAYS")


def user_headers(raw: Any) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > 100:
        raise v.bad("headers must be an object of at most 100 pairs.")
    out: dict[str, str] = {}
    for key, value in raw.items():
        v.text_of(key, "A header name")
        v.text_of(value, "A header value")
        if key.lower() in SET_BY_SERVER:
            raise v.bad("Host and Content-Length are set by Cloud Tasks.")
        if key.lower().startswith(RESERVED):
            raise v.bad("X-Google- and X-AppEngine- headers are reserved.")
        out[key] = value
    return out


def _overrides(raw: Any) -> dict[str, str]:
    """The queue's header overrides: a list of {header: {key, value}}, checked as headers."""
    if raw is None:
        return {}
    if not isinstance(raw, list) or len(raw) > 100:
        raise v.bad("headerOverrides must be a list of at most 100 headers.")
    pairs: dict[str, str] = {}
    for item in raw:
        header = item.get("header") if isinstance(item, dict) else None
        if not isinstance(header, dict):
            raise v.bad("Each header override needs a header with a key and a value.")
        pairs.update(user_headers({header.get("key"): header.get("value")}))
    return pairs


def oidc_of(token: Any) -> dict[str, str] | None:
    if not token:
        return None
    if not isinstance(token, dict):
        raise v.bad("oidcToken must be an object.")
    return {
        "email": v.text_of(token.get("serviceAccountEmail"), "serviceAccountEmail"),
        "audience": v.text_of(token.get("audience", ""), "audience"),
    }


def _sub(raw: dict[str, Any], key: str) -> dict[str, Any]:
    part = raw.get(key) or {}
    if not isinstance(part, dict):
        raise v.bad(f"{key} must be an object.")
    return part


def _int64(value: Any) -> Any:
    """An int64 is written as a string in JSON, as Google writes it. A number is taken as it is."""
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return value


def _enum_name(value: Any, names: tuple[str, ...]) -> Any:
    """An enum as its name. The official clients may send its number instead, which is its place
    in the list. Any other value is returned as it came, and the caller refuses it."""
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < len(names):
        return names[value]
    return value


def _uri(raw: Any) -> dict[str, Any] | None:
    """The queue's URI override, kept with the enum names Google uses, so it reads back the same."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise v.bad("uriOverride must be an object.")
    scheme = _enum_name(raw.get("scheme", "SCHEME_UNSPECIFIED"), tuple(SCHEME_URL))
    mode = _enum_name(raw.get("uriOverrideEnforceMode", MODES[0]), MODES)
    if scheme not in SCHEME_URL:
        raise v.bad("scheme must be HTTP, HTTPS or unspecified.")
    if mode not in MODES:
        raise v.bad("uriOverrideEnforceMode is not one of the modes.")
    path = v.text_of(_sub(raw, "pathOverride").get("path", "") or "", "path", MAX_URL)
    if path and not path.startswith("/"):
        raise v.bad("The path override must start with /.")
    query = v.text_of(
        _sub(raw, "queryOverride").get("queryParams", "") or "", "queryParams", MAX_URL
    )
    host = v.text_of(raw["host"], "host", 253) if raw.get("host") else ""
    port = v.whole(_int64(raw.get("port", 0)), "port", 0, 65535, 0)
    return {
        "scheme": scheme,
        "host": host,
        "port": port,
        "path": path,
        "query": query.lstrip("?"),
        "mode": mode,
    }


def target_of(raw: Any) -> dict[str, Any] | None:
    """The queue's httpTarget, checked and kept in the queue's settings. None when it is empty."""
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise v.bad("httpTarget must be an object.")
    if "oauthToken" in raw:
        raise v.later(OAUTH)
    return {
        "method": v.method_of(raw.get("httpMethod")) or "",
        "headers": _overrides(raw.get("headerOverrides")),
        "uri": _uri(raw.get("uriOverride")),
        "oidc": oidc_of(raw.get("oidcToken")),
    }


def target_json(target: dict[str, Any] | None) -> dict[str, Any] | None:
    """The queue's target as Google's HttpTarget reads, for a queue's get and list."""
    if target is None:
        return None
    out: dict[str, Any] = {
        "headerOverrides": [
            {"header": {"key": key, "value": value}} for key, value in target["headers"].items()
        ]
    }
    if target["method"]:
        out["httpMethod"] = target["method"]
    uri = target["uri"]
    if uri is not None:
        out["uriOverride"] = {
            "scheme": uri["scheme"],
            "host": uri["host"],
            "port": uri["port"],
            "pathOverride": {"path": uri["path"]},
            "queryOverride": {"queryParams": uri["query"]},
            "uriOverrideEnforceMode": uri["mode"],
        }
    if target["oidc"] is not None:
        out["oidcToken"] = {
            "serviceAccountEmail": target["oidc"]["email"],
            "audience": target["oidc"]["audience"],
        }
    return out


def merged_url(url: str | None, uri: dict[str, Any] | None) -> str | None:
    """The task's URL with the queue's URI parts laid over it, by the enforce mode. ALWAYS and
    unspecified replace the parts given; IF_NOT_EXISTS fills only the parts the task lacks.
    None when no scheme or host is left, so the caller can refuse the task."""
    parts = urlsplit(url or "")
    try:
        port = parts.port or 0
    except ValueError:
        raise v.bad("The url's port is not right.") from None
    have = {
        "scheme": parts.scheme,
        "host": parts.hostname or "",
        "port": port,
        "path": parts.path,
        "query": parts.query,
    }
    if uri is None:
        return url or None
    given = {
        "scheme": SCHEME_URL[uri["scheme"]],
        "host": uri["host"],
        "port": uri["port"],
        "path": uri["path"],
        "query": uri["query"],
    }
    for key, value in given.items():
        if not value or (uri["mode"] == "IF_NOT_EXISTS" and have[key]):
            continue
        have[key] = value
    if not have["scheme"] or not have["host"]:
        return None
    netloc = have["host"] + (f":{have['port']}" if have["port"] else "")
    return urlunsplit((have["scheme"], netloc, have["path"], have["query"], ""))


def http_request(http: Any, local: bool, target: dict[str, Any] | None) -> dict[str, Any]:
    """The checked request of a task, with the queue's target laid over it. A task with no
    httpRequest is allowed only when the queue's target gives the URL."""
    if http is None and target is not None:
        http = {}
    if not isinstance(http, dict):
        raise v.bad("httpRequest is required.")
    if "oauthToken" in http:
        raise v.later(OAUTH)
    url = v.text_of(http["url"], "url", MAX_URL) if http.get("url") else None
    method = (target or {}).get("method") or v.method_of(http.get("httpMethod")) or "POST"
    if http.get("body") and method not in BODY_METHODS:
        raise v.bad("A body is sent only with POST, PUT or PATCH.")
    headers = user_headers(http.get("headers"))
    if target and target["headers"]:
        names = {key.lower() for key in target["headers"]}
        headers = {key: val for key, val in headers.items() if key.lower() not in names}
        headers |= target["headers"]
    url = merged_url(url, (target or {}).get("uri"))
    if url is None:
        raise v.bad("A task needs a URL: send httpRequest.url, or set the queue's URI override.")
    try:
        push.split_url(url, local)
    except push.PushRefused as refused:
        raise v.bad(str(refused)) from None
    return {
        "url": url,
        "method": method,
        "headers": headers,
        "body": v.decode(http["body"]) if http.get("body") else b"",
        "oidc": oidc_of(http.get("oidcToken")) or (target or {}).get("oidc"),
    }
