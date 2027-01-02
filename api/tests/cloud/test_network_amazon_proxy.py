"""The proxy of the network part: template and wildcard matching, listener keys, the address
rule, and the ASGI app answering from a routing it was given. No socket is opened and no
address is looked up: every target here is a literal address or is refused before any lookup."""

from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from app.cloud.network import proxy


def test_template_matches_one_segment_and_a_greedy_rest() -> None:
    assert proxy.match_template("/pets/{id}", "/pets/7") == {"id": "7"}
    assert proxy.match_template("/pets/{id}", "/pets/7/x") is None
    assert proxy.match_template("/{proxy+}", "/a/b") == {"proxy": "a/b"}
    assert proxy.match_template("/{proxy+}", "/") is None
    assert proxy.match_template("/pets", "/pets") == {}


def test_wildcards_match_like_elb() -> None:
    assert proxy.glob_matches(["/static/*"], "/static/a.css")
    assert not proxy.glob_matches(["/static/*"], "/api/a")
    assert proxy.glob_matches(["a?c"], "abc")


def test_listener_key_uses_port_eighty_without_one() -> None:
    assert proxy._listener_key("Web.us-east-1.elb.local:8080") == "web.us-east-1.elb.local:8080"
    assert proxy._listener_key("web.us-east-1.elb.local") == "web.us-east-1.elb.local:80"


def test_first_matching_rule_by_priority_wins() -> None:
    fixed = proxy.Fixed(200, b"a")
    rules = (
        proxy.Rule(priority=5, action=fixed, paths=("/a/*",)),
        proxy.Rule(priority=proxy.DEFAULT_PRIORITY, action=proxy.Fixed(404, b"b")),
    )
    assert proxy.pick_rule(rules, "GET", "h", "/a/x") is rules[0]
    assert proxy.pick_rule(rules, "GET", "h", "/b") is rules[1]
    methods_only = (proxy.Rule(priority=1, action=fixed, methods=("POST",)),)
    assert proxy.pick_rule(methods_only, "GET", "h", "/") is None


@pytest.mark.parametrize(
    ("url", "local", "refused"),
    [
        ("http://example.com/x", False, True),  # plain http is for local targets only
        ("https://10.0.0.5/x", False, True),  # a private address
        ("https://user:pw@example.com/x", False, True),  # no login in an address
        ("http://127.0.0.1:8000/x", True, False),  # local mode lets loopback through
        ("https://8.8.8.8/x", False, False),  # a public literal address
    ],
)
def test_targets_follow_the_push_address_rule(url: str, local: bool, refused: bool) -> None:
    if refused:
        with pytest.raises(proxy.TargetRefused):
            proxy.check_target(url, local)
    else:
        proxy.check_target(url, local)


async def _drive(
    app: Callable[..., Awaitable[None]], method: str, path: str, body: bytes = b""
) -> tuple[int, bytes]:
    messages: list[dict[str, Any]] = []
    sent = {"done": False}

    async def receive() -> dict[str, Any]:
        if sent["done"]:
            return {"type": "http.disconnect"}
        sent["done"] = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        messages.append(message)

    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": b"",
        "headers": [(b"host", b"web.us-east-1.elb.local:8080")],
    }
    await app(scope, receive, send)
    start = messages[0]
    return int(start["status"]), b"".join(bytes(m.get("body", b"")) for m in messages[1:])


async def test_gateway_route_answers_from_the_routing_it_was_given() -> None:
    proxy.apply(
        proxy.Config(
            gateways={"abc/dev": (proxy.Route("GET", "/pets/{id}", proxy.Fixed(201, b"made")),)}
        )
    )
    app = proxy.asgi(local=False)
    assert await _drive(app, "GET", "/gateway/abc/dev/pets/7") == (201, b"made")
    assert (await _drive(app, "GET", "/gateway/abc/dev/other"))[0] == 403
    assert (await _drive(app, "GET", "/gateway/abc"))[0] == 404
    proxy.apply(proxy.Config())


async def test_listener_without_a_listener_answers_not_found() -> None:
    proxy.apply(proxy.Config())
    app = proxy.asgi(local=False)
    assert (await _drive(app, "GET", "/"))[0] == 404


async def test_a_body_over_the_limit_is_refused() -> None:
    proxy.apply(proxy.Config())
    app = proxy.asgi(local=False)
    big = b"x" * (proxy.MAX_BODY + 1)
    assert (await _drive(app, "POST", "/gateway/a/b/c", big))[0] == 413
