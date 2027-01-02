"""The proxy's routing and forwarding, run through its ASGI app: gateway routes, listener rules,
the answers it writes itself, and the forwards to a target. Forwards go through an httpx mock
transport, so no real server is called; the targets are loopback addresses, which the proxy
allows only when it is local."""

from typing import Any

import httpx
import pytest

from app.cloud.network import proxy

HOST = "app.example.com"


def _scope(
    path: str, *, method: str = "GET", host: str = HOST, query: bytes = b""
) -> dict[str, Any]:
    return {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": query,
        "headers": [(b"host", host.encode("latin-1"))],
    }


async def _call(app: Any, scope: dict[str, Any], body: bytes = b"") -> list[dict[str, Any]]:
    """Runs the app once and returns what it sent."""
    incoming = [{"type": "http.request", "body": body, "more_body": False}]
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return incoming.pop(0)

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    await app(scope, receive, send)
    return sent


def _status(sent: list[dict[str, Any]]) -> int:
    return int(sent[0]["status"])


def _text(sent: list[dict[str, Any]]) -> bytes:
    return bytes(sent[1]["body"])


def _routing() -> proxy.Config:
    gateway = (
        proxy.Route("GET", "/pets/{id}", proxy.Fixed(200, b"pet")),
        proxy.Route("ANY", "/files/{rest+}", proxy.Fixed(201, b"file")),
    )
    listener = (
        proxy.Rule(1, proxy.Fixed(202, b"rule"), paths=("/x*",)),
        proxy.Rule(2, proxy.Fixed(203, b"default")),
    )
    return proxy.Config(gateways={"api1/prod": gateway}, listeners={f"{HOST}:80": listener})


@pytest.fixture
def routed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(proxy, "_config", _routing())


@pytest.fixture
def mock_client(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    """Every forward goes to this mock; the requests it saw are returned in a list."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            stream=httpx.ByteStream(b"hi"),
            headers={"x-kept": "1", "transfer-encoding": "chunked", "connection": "close"},
        )

    monkeypatch.setattr(proxy, "_client", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return seen


def test_listener_key_takes_the_port_and_lowers_the_name() -> None:
    assert proxy._listener_key("App.Example.com:08080") == "app.example.com:8080"
    assert proxy._listener_key("App.Example.com") == "app.example.com:80"


def test_a_rule_is_skipped_unless_every_condition_matches() -> None:
    rules = (
        proxy.Rule(1, proxy.Fixed(200), methods=("POST",)),
        proxy.Rule(2, proxy.Fixed(200), hosts=("*.other.com",)),
        proxy.Rule(3, proxy.Fixed(200), paths=("/a/*",)),
        proxy.Rule(4, proxy.Fixed(200), methods=("GET",), hosts=(HOST,), paths=("/ok",)),
    )
    assert proxy.pick_rule(rules, "GET", HOST, "/ok") is rules[3]
    assert proxy.pick_rule(rules, "GET", HOST, "/no") is None


async def test_a_non_http_scope_gets_no_answer() -> None:
    assert await _call(proxy.asgi(local=False), {"type": "websocket"}) == []


async def test_a_body_over_the_limit_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(proxy, "MAX_BODY", 4)
    sent = await _call(proxy.asgi(local=False), _scope("/x"), body=b"12345")
    assert _status(sent) == 413


async def test_a_gateway_route_answers_itself(routed: None) -> None:
    app = proxy.asgi(local=False)
    assert _text(await _call(app, _scope("/gateway/api1/prod/pets/7"))) == b"pet"
    assert _text(await _call(app, _scope("/gateway/api1/prod/files/a/b"))) == b"file"


async def test_a_gateway_path_without_a_route_is_forbidden(routed: None) -> None:
    app = proxy.asgi(local=False)
    assert _status(await _call(app, _scope("/gateway/api1/prod/other"))) == 403
    assert _status(await _call(app, _scope("/gateway/api1/prod/pets"))) == 403
    assert _status(await _call(app, _scope("/gateway/api1/prod/pets/7", method="POST"))) == 403


async def test_a_gateway_path_without_a_stage_is_not_found(routed: None) -> None:
    assert _status(await _call(proxy.asgi(local=False), _scope("/gateway/api1"))) == 404


async def test_a_listener_rule_answers_by_path(routed: None) -> None:
    app = proxy.asgi(local=False)
    assert _text(await _call(app, _scope("/x/y"))) == b"rule"
    assert _text(await _call(app, _scope("/other"))) == b"default"


async def test_a_host_without_a_listener_is_not_found(routed: None) -> None:
    sent = await _call(proxy.asgi(local=False), _scope("/x", host="nobody.example.com"))
    assert _status(sent) == 404


async def test_a_forward_sends_the_path_and_query_and_keeps_the_answer(
    monkeypatch: pytest.MonkeyPatch, mock_client: list[httpx.Request]
) -> None:
    config = proxy.Config(
        listeners={
            f"{HOST}:80": (proxy.Rule(1, proxy.Forward(("http://127.0.0.1:9/base/",), True)),)
        }
    )
    monkeypatch.setattr(proxy, "_config", config)
    sent = await _call(proxy.asgi(local=True), _scope("/x", query=b"q=1"))
    assert _status(sent) == 200 and _text(sent) == b"hi"
    names = [name for name, _ in sent[0]["headers"]]
    assert b"x-kept" in names and b"transfer-encoding" not in names
    (request,) = mock_client
    assert str(request.url) == "http://127.0.0.1:9/base/x?q=1"
    assert request.headers["host"] == "127.0.0.1:9"


async def test_a_gateway_integration_sends_no_path(
    monkeypatch: pytest.MonkeyPatch, mock_client: list[httpx.Request]
) -> None:
    config = proxy.Config(
        gateways={
            "api1/prod": (proxy.Route("ANY", "/x", proxy.Forward(("http://127.0.0.1:9/fixed",))),)
        }
    )
    monkeypatch.setattr(proxy, "_config", config)
    assert _text(await _call(proxy.asgi(local=True), _scope("/gateway/api1/prod/x"))) == b"hi"
    assert [str(request.url) for request in mock_client] == ["http://127.0.0.1:9/fixed"]


async def test_targets_take_turns(
    monkeypatch: pytest.MonkeyPatch, mock_client: list[httpx.Request]
) -> None:
    forward = proxy.Forward(("http://127.0.0.1:9/a", "http://127.0.0.1:9/b"))
    monkeypatch.setattr(
        proxy, "_config", proxy.Config(listeners={f"{HOST}:80": (proxy.Rule(1, forward),)})
    )
    app = proxy.asgi(local=True)
    for _ in range(2):
        await _call(app, _scope("/"))
    assert {str(request.url) for request in mock_client} == {
        "http://127.0.0.1:9/a",
        "http://127.0.0.1:9/b",
    }


async def test_a_forward_with_no_target_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    config = proxy.Config(listeners={f"{HOST}:80": (proxy.Rule(1, proxy.Forward(())),)})
    monkeypatch.setattr(proxy, "_config", config)
    sent = await _call(proxy.asgi(local=True), _scope("/"))
    assert _status(sent) == 503


@pytest.mark.parametrize(
    ("url", "local", "message"),
    [
        ("http://127.0.0.1:9/x", False, "https"),
        ("https://10.0.0.5/x", False, "not a public one"),
        ("https://user:pw@example.com/x", False, "user or a password"),
        ("https://localhost/x", False, "not a public one"),
        ("https://no-such-name.invalid/x", True, "could not be found"),
    ],
)
async def test_a_target_the_proxy_will_not_send_to_gets_a_bad_gateway(
    monkeypatch: pytest.MonkeyPatch, url: str, local: bool, message: str
) -> None:
    config = proxy.Config(listeners={f"{HOST}:80": (proxy.Rule(1, proxy.Forward((url,))),)})
    monkeypatch.setattr(proxy, "_config", config)
    sent = await _call(proxy.asgi(local=local), _scope("/"))
    assert _status(sent) == 502
    assert message in _text(sent).decode()


async def test_a_target_that_does_not_answer_is_a_bad_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    monkeypatch.setattr(proxy, "_client", httpx.AsyncClient(transport=httpx.MockTransport(down)))
    config = proxy.Config(
        listeners={f"{HOST}:80": (proxy.Rule(1, proxy.Forward(("http://127.0.0.1:9/",))),)}
    )
    monkeypatch.setattr(proxy, "_config", config)
    sent = await _call(proxy.asgi(local=True), _scope("/"))
    assert _status(sent) == 502
    assert b"did not answer" in _text(sent)


async def test_an_answer_over_the_limit_is_a_bad_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(proxy, "MAX_BODY", 4)

    def big(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=httpx.ByteStream(b"0123456789"))

    monkeypatch.setattr(proxy, "_client", httpx.AsyncClient(transport=httpx.MockTransport(big)))
    config = proxy.Config(
        listeners={f"{HOST}:80": (proxy.Rule(1, proxy.Forward(("http://127.0.0.1:9/",))),)}
    )
    monkeypatch.setattr(proxy, "_config", config)
    sent = await _call(proxy.asgi(local=True), _scope("/"))
    assert _status(sent) == 502
    assert b"too large" in _text(sent)


async def test_the_client_is_made_on_first_use(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(proxy, "_client", None)
    client = proxy._client_now()
    assert client is proxy._client_now()
    await client.aclose()


async def test_a_name_that_resolves_to_a_private_address_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(proxy.TargetRefused, match="not a public one"):
        await proxy._address("localhost", 80, local=False)
    assert await proxy._address("127.0.0.1", 80, local=True) == "127.0.0.1"


async def test_a_body_that_comes_in_parts_is_read_whole(routed: None) -> None:
    parts = [
        {"type": "http.request", "body": b"ab", "more_body": True},
        {"type": "http.request", "body": b"cd", "more_body": False},
    ]
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return parts.pop(0)

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    await proxy.asgi(local=False)(_scope("/other"), receive, send)
    assert _status(sent) == 203 and not parts
