"""Our own proxy for API gateways and load balancers, on its own port and on 127.0.0.1.

The cloud server builds a `Config` from its tables and gives it to `apply`, which replaces the
whole routing at once. Two kinds of site are served:

- a gateway, at `/gateway/<api id>/<stage>/...`, whose routes are templates such as `/pets/{id}`;
- a load balancer listener, chosen by the Host header as `<dns name>:<port>` (port 80 when none
  is given), whose rules are checked by priority with wildcard host and path patterns.

A forward goes to an address that push.py would send to (`split_url` and the public-address check),
with the name of the address kept for the certificate. Redirects are not followed, and the body is
limited to MAX_BODY in both directions. Other cloud parts call `apply`; the ASGI app is served by
the cloud process.
"""

import asyncio
import fnmatch
import itertools
import json
import re
import socket
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from ipaddress import ip_address
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.automations.web import public
from app.cloud.network import acme
from app.cloud.topics.push import PushRefused, split_url

MAX_BODY = 10 * 1024 * 1024
TIMEOUT = httpx.Timeout(30.0, connect=10.0)
DEFAULT_PRIORITY = 1 << 30
HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
    }
)
TEMPLATE_VAR = re.compile(r"\{([A-Za-z0-9_]+)(\+?)\}")
# The http-01 answers of ACME orders in progress are served here, for any host, as the CA asks.
ACME_PREFIX = "/.well-known/acme-challenge/"
Send = Callable[[dict[str, object]], Awaitable[None]]


class TargetRefused(Exception):
    """An address the proxy will not send to, with the sentence to show."""


class Clash(Exception):
    """Two parts of the routing give one name; the routing is not changed then."""


@dataclass(frozen=True)
class Fixed:
    """An answer the proxy writes itself: a mock, or a fixed response of a rule."""

    status: int
    body: bytes = b""
    content_type: str = "text/plain; charset=utf-8"


@dataclass(frozen=True)
class Forward:
    """Addresses to send to, one chosen each time in turn. `append` adds the request path (and
    its query) after the address, as a load balancer does; a gateway integration does not."""

    targets: tuple[str, ...]
    append: bool = False


Action = Fixed | Forward


@dataclass(frozen=True)
class Route:
    """A gateway route. `method` is a verb or ANY; `template` is a path such as `/pets/{id}`."""

    method: str
    template: str
    action: Action


@dataclass(frozen=True)
class Rule:
    """A listener rule. An empty tuple matches everything for that condition."""

    priority: int
    action: Action
    methods: tuple[str, ...] = ()
    hosts: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class Config:
    # Gateway key `<api id>/<stage>`; routes in the order they are tried, most specific first.
    gateways: Mapping[str, tuple[Route, ...]] = field(default_factory=dict)
    # Listener key `<host>:<port>`; rules in priority order, the default rule last.
    listeners: Mapping[str, tuple[Rule, ...]] = field(default_factory=dict)


def merge(*parts: Config) -> Config:
    """One routing from the routing of several parts. A key that two parts both give is refused,
    as the proxy would otherwise send one part's calls to the other part's routes."""
    gateways: dict[str, tuple[Route, ...]] = {}
    listeners: dict[str, tuple[Rule, ...]] = {}
    for part in parts:
        for key, routes in part.gateways.items():
            if key in gateways:
                raise Clash("Two network parts route one gateway name.")
            gateways[key] = tuple(routes)
        for key, rules in part.listeners.items():
            if key in listeners:
                raise Clash("Two network parts route one listener name.")
            listeners[key] = tuple(rules)
    return Config(gateways=gateways, listeners=listeners)


_config = Config()
_turns = itertools.count()
_client: httpx.AsyncClient | None = None


def apply(config: Config) -> None:
    """Replaces the routing. Requests that are under way keep the routing they started with."""
    global _config
    _config = config


def check_target(url: str, local: bool) -> None:
    """Raises TargetRefused when the address is one push.py would not send to."""
    try:
        split_url(url, local)
    except PushRefused as refused:
        raise TargetRefused(str(refused)) from None
    host = urlsplit(url).hostname or ""
    try:
        literal = ip_address(host)
    except ValueError:
        return
    if not local and not public(str(literal)):
        raise TargetRefused("That address is not a public one, so nothing was sent.")


def match_template(template: str, path: str) -> dict[str, str] | None:
    """The variables of a gateway template, or None. `{name}` is one segment and `{name+}` is
    the rest of the path, at least one segment, and it must be the last part."""
    names: list[str] = []
    pattern = ["^"]
    cursor = 0
    for found in TEMPLATE_VAR.finditer(template):
        pattern.append(re.escape(template[cursor : found.start()]))
        name, greedy = found.group(1), found.group(2)
        names.append(name)
        pattern.append("(.+)" if greedy else "([^/]+)")
        cursor = found.end()
    pattern.append(re.escape(template[cursor:]) + "$")
    found_all = re.fullmatch("".join(pattern), path)
    if found_all is None:
        return None
    return dict(zip(names, found_all.groups(), strict=True))


def glob_matches(patterns: Iterable[str], value: str) -> bool:
    """ELB's wildcards: `*` is any run of characters and `?` is one character."""
    return any(fnmatch.fnmatchcase(value, pattern) for pattern in patterns)


def _listener_key(host_header: str) -> str:
    """`name:port` from a Host header; the port is 80 when the header has none."""
    host, sep, port = host_header.rpartition(":")
    if sep and port.isdigit():
        return f"{host.lower()}:{int(port)}"
    return f"{host_header.lower()}:80"


def pick_rule(rules: tuple[Rule, ...], method: str, host: str, path: str) -> Rule | None:
    for rule in rules:
        if rule.methods and method not in rule.methods:
            continue
        if rule.hosts and not glob_matches(rule.hosts, host):
            continue
        if rule.paths and not glob_matches(rule.paths, path):
            continue
        return rule
    return None


def _target(forward: Forward) -> str:
    return forward.targets[next(_turns) % len(forward.targets)]


async def _address(host: str, port: int, local: bool) -> str:
    """The address to connect to now, checked again now so that a changed name is refused."""
    loop = asyncio.get_running_loop()
    try:
        found = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise TargetRefused("That address could not be found.") from None
    addresses = [str(info[4][0]) for info in found]
    if not local and not all(public(each) for each in addresses):
        raise TargetRefused("That address is not a public one, so nothing was sent.")
    return addresses[0]


def _client_now() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(follow_redirects=False, timeout=TIMEOUT)
    return _client


async def _send_forward(
    target: str,
    method: str,
    path: str,
    query: str,
    headers: list[tuple[str, str]],
    body: bytes,
    local: bool,
) -> tuple[int, list[tuple[str, str]], bytes]:
    """Sends one request to a target and returns the status, the headers and the body."""
    check_target(target, local)
    parts = urlsplit(target)
    host = parts.hostname or ""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    address = await _address(host, port, local)
    shown = f"[{address}]" if ":" in address else address
    url = f"{parts.scheme}://{shown}:{port}{parts.path.rstrip('/')}{path}"
    if query:
        url += f"?{query}"
    sent = [(k, v) for k, v in headers if k.lower() not in HOP]
    sent.append(("host", host if parts.port is None else f"{host}:{port}"))
    client = _client_now()
    request = client.build_request(
        method, url, headers=sent, content=body, extensions={"sni_hostname": host}
    )
    response = await client.send(request, stream=True)
    try:
        kept = bytearray()
        async for chunk in response.aiter_raw():
            kept += chunk
            if len(kept) > MAX_BODY:
                raise TargetRefused("The answer is too large.")
        out = [(k, v) for k, v in response.headers.multi_items() if k.lower() not in HOP]
        return response.status_code, out, bytes(kept)
    finally:
        await response.aclose()


async def _respond(
    send: Send, status: int, body: bytes, kind: str, extra: list[tuple[str, str]]
) -> None:
    headers = [(b"content-type", kind.encode("latin-1"))]
    headers.append((b"content-length", str(len(body)).encode()))
    headers += [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in extra]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


async def _run(
    action: Action,
    method: str,
    path: str,
    query: str,
    headers: list[tuple[str, str]],
    body: bytes,
    send: Send,
    local: bool,
) -> None:
    if isinstance(action, Fixed):
        await _respond(send, action.status, action.body, action.content_type, [])
        return
    if not action.targets:
        await _respond(send, 503, b'{"message": "No target is up."}', "application/json", [])
        return
    target = _target(action)
    if action.append:
        target = target.rstrip("/")
    try:
        status, out, data = await _send_forward(
            target,
            method,
            path if action.append else "",
            query if action.append else "",
            headers,
            body,
            local,
        )
    except (TargetRefused, httpx.HTTPError) as failure:
        message = "The target did not answer."
        if isinstance(failure, TargetRefused):
            message = failure.args[0]
        text = json.dumps({"message": message}).encode()
        await _respond(send, 502, text, "application/json", [])
        return
    headers_out = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in out]
    await send({"type": "http.response.start", "status": status, "headers": headers_out})
    await send({"type": "http.response.body", "body": data})


async def _read(receive: Callable[[], Awaitable[dict[str, Any]]]) -> bytes | None:
    body = bytearray()
    while True:
        message = await receive()
        body += bytes(message.get("body", b""))
        if len(body) > MAX_BODY:
            return None
        if not message.get("more_body"):
            return bytes(body)


def asgi(local: bool) -> Callable[..., Awaitable[None]]:
    """The ASGI app of the proxy. `local` is the cloud's push_local setting: it lets plain http
    and private addresses through, as for pushes."""

    async def app(
        scope: dict[str, Any], receive: Callable[[], Awaitable[dict[str, Any]]], send: Send
    ) -> None:
        if scope["type"] != "http":
            return
        method = str(scope["method"]).upper()
        path = str(scope["path"])
        query = str(scope.get("query_string", b""), "latin-1")
        raw_headers = [
            (k.decode("latin-1").lower(), v.decode("latin-1")) for k, v in scope["headers"]
        ]
        body = await _read(receive)
        if body is None:
            await _respond(
                send, 413, b'{"message": "The request is too large."}', "application/json", []
            )
            return
        if method == "GET" and path.startswith(ACME_PREFIX):
            await _acme_answer(path[len(ACME_PREFIX) :], send)
            return
        config = _config
        if path.startswith("/gateway/"):
            await _gateway(config, method, path, query, raw_headers, body, send, local)
            return
        host = dict(raw_headers).get("host", "")
        rules = config.listeners.get(_listener_key(host))
        name = (host.rpartition(":")[0] or host).lower()
        rule = pick_rule(rules, method, name, path) if rules else None
        if rule is None:
            await _respond(send, 404, b"No listener answers this address.", "text/plain", [])
            return
        await _run(rule.action, method, path, query, raw_headers, body, send, local)

    return app


async def _acme_answer(token: str, send: Send) -> None:
    """The key authorization of a token of an order in progress, as plain text; 404 for any
    other."""
    answer = acme.ANSWERS.http_answer(token)
    if answer is None:
        await _respond(send, 404, b"No answer for this token.", "text/plain", [])
        return
    await _respond(send, 200, answer.encode("ascii"), "text/plain", [])


async def _gateway(
    config: Config,
    method: str,
    path: str,
    query: str,
    headers: list[tuple[str, str]],
    body: bytes,
    send: Send,
    local: bool,
) -> None:
    parts = path.split("/", 4)
    if len(parts) < 4:
        await _respond(send, 404, b'{"message": "Not Found"}', "application/json", [])
        return
    key = f"{parts[2]}/{parts[3]}"
    rest = "/" + (parts[4] if len(parts) == 5 else "")
    for route in config.gateways.get(key, ()):
        if route.method not in ("ANY", method):
            continue
        if match_template(route.template, rest) is None:
            continue
        await _run(route.action, method, rest, query, headers, body, send, local)
        return
    await _respond(
        send, 403, b'{"message": "Missing Authentication Token"}', "application/json", []
    )


__all__ = [
    "Clash",
    "Config",
    "Fixed",
    "Forward",
    "Route",
    "Rule",
    "TargetRefused",
    "apply",
    "asgi",
    "check_target",
    "glob_matches",
    "merge",
    "match_template",
    "pick_rule",
]
