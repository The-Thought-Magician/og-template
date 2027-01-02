"""The wiring of ACME into the proxy, the DNS server, the gating, the certificate calls and the
refusal of a call, with the fake ACME server of acme_support.py."""

import asyncio
import struct
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from app.cloud.network import acme
from app.cloud.network.settings_acme import AcmeSettings

from .acme_support import DIR, NAMES, FakeCA, _nosleep, _settings


@pytest.fixture
def answers() -> acme.Answers:
    acme.ANSWERS.http.clear()
    acme.ANSWERS.dns.clear()
    return acme.ANSWERS


async def test_a_bad_nonce_is_retried_once(answers: acme.Answers) -> None:
    ca = FakeCA(offer=("http-01",))
    state = {"refused": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/acct" and not state["refused"]:
            state["refused"] = True
            fresh = ca._nonce()["Replay-Nonce"]
            return httpx.Response(
                400,
                json={"type": acme.BAD_NONCE, "detail": "used"},
                headers={"Replay-Nonce": fresh},
            )
        return ca.handle(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        issued = await acme.issue(
            http, _settings(), acme.new_account_key(), NAMES[:1], answers=answers, sleep=_nosleep
        )
    assert state["refused"]
    assert issued.cert_pem.startswith("-----BEGIN CERTIFICATE-----")


async def test_a_second_bad_nonce_is_refused() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/acct":
            return httpx.Response(
                400,
                json={"type": acme.BAD_NONCE, "detail": "again"},
                headers={"Replay-Nonce": "nonce-x"},
            )
        return FakeCA().handle(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(acme.AcmeError, match="refused the request"):
            await acme.issue(http, _settings(), acme.new_account_key(), NAMES[:1], sleep=_nosleep)


async def test_a_directory_that_is_not_json_is_refused() -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text="nope"))
    ) as http:
        with pytest.raises(acme.AcmeError, match="not JSON"):
            await acme.directory(http, DIR)


async def test_a_directory_that_is_a_list_is_refused() -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=[1, 2]))
    ) as http:
        with pytest.raises(acme.AcmeError, match="not a JSON object"):
            await acme.directory(http, DIR)


def _authz_handler(ca: FakeCA, body: dict[str, Any]) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/authz/"):
            return httpx.Response(200, json=body)
        return ca.handle(request)

    return handler


async def test_a_name_the_order_did_not_ask_for_gets_no_answer(answers: acme.Answers) -> None:
    ca = FakeCA(offer=("http-01",))
    body = {
        "identifier": {"type": "dns", "value": "evil.example.net"},
        "status": "pending",
        "challenges": [
            {"type": "http-01", "url": "https://ca.test/chal/x/http-01", "token": "tok"}
        ],
    }
    async with httpx.AsyncClient(transport=httpx.MockTransport(_authz_handler(ca, body))) as http:
        with pytest.raises(acme.AcmeError, match="did not ask for"):
            await acme.issue(
                http,
                _settings(),
                acme.new_account_key(),
                NAMES[:1],
                answers=answers,
                sleep=_nosleep,
            )
    assert answers.http == {}


async def test_a_challenge_token_that_is_not_a_plain_token_is_refused(
    answers: acme.Answers,
) -> None:
    ca = FakeCA(offer=("http-01",))
    body = {
        "identifier": {"type": "dns", "value": NAMES[0]},
        "status": "pending",
        "challenges": [
            {"type": "http-01", "url": "https://ca.test/chal/x/http-01", "token": "a/../b"}
        ],
    }
    async with httpx.AsyncClient(transport=httpx.MockTransport(_authz_handler(ca, body))) as http:
        with pytest.raises(acme.AcmeError, match="cannot be used"):
            await acme.issue(
                http,
                _settings(),
                acme.new_account_key(),
                NAMES[:1],
                answers=answers,
                sleep=_nosleep,
            )
    assert answers.http == {}


async def test_an_authorization_that_already_failed_is_refused_at_once(
    answers: acme.Answers,
) -> None:
    ca = FakeCA(offer=("http-01",))
    body = {"identifier": {"type": "dns", "value": NAMES[0]}, "status": "invalid", "challenges": []}
    async with httpx.AsyncClient(transport=httpx.MockTransport(_authz_handler(ca, body))) as http:
        with pytest.raises(acme.AcmeError, match="did not accept the name"):
            await acme.issue(
                http,
                _settings(),
                acme.new_account_key(),
                NAMES[:1],
                answers=answers,
                sleep=_nosleep,
            )


def test_answers_drop_a_name_with_no_values_left() -> None:
    answers = acme.Answers()

    async def run() -> None:
        await answers.publish("dns-01", "_acme-challenge.b.example.com", "t", "v1")
        await answers.remove("dns-01", "_acme-challenge.b.example.com", "t", "v1")

    asyncio.run(run())
    assert answers.dns == {}


async def test_more_authorizations_than_names_are_refused() -> None:
    ca = FakeCA()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/order":
            return httpx.Response(
                201,
                json={"authorizations": ["https://ca.test/authz/a", "https://ca.test/authz/b"]},
                headers={"Location": "https://ca.test/order/1", "Replay-Nonce": "n"},
            )
        return ca.handle(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(acme.AcmeError, match="more authorizations"):
            await acme.issue(http, _settings(), acme.new_account_key(), NAMES[:1], sleep=_nosleep)


async def test_the_proxy_serves_the_http_answer_of_a_token(answers: acme.Answers) -> None:
    from app.cloud.network import proxy

    await acme.ANSWERS.publish("http-01", "app.example.com", "tok-1", "tok-1.thumb")
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    def scope(path: str) -> dict[str, Any]:
        return {
            "type": "http",
            "method": "GET",
            "path": path,
            "query_string": b"",
            "headers": [(b"host", b"any.example.org")],
        }

    await proxy.asgi(local=False)(scope("/.well-known/acme-challenge/tok-1"), receive, send)
    assert sent[0]["status"] == 200
    assert sent[1]["body"] == b"tok-1.thumb"
    sent.clear()
    await proxy.asgi(local=False)(scope("/.well-known/acme-challenge/unknown"), receive, send)
    assert sent[0]["status"] == 404
    answers.http.clear()


def _query(name: str, qtype: int) -> bytes:
    header = struct.pack("!HHHHHH", 0x1234, 0x0100, 1, 0, 0, 0)
    labels = b"".join(bytes([len(part)]) + part.encode() for part in name.split(".")) + b"\x00"
    return header + labels + struct.pack("!HH", qtype, 1)


def test_the_dns_server_answers_the_dns_01_value(answers: acme.Answers) -> None:
    from app.cloud.network import dns_server

    asyncio.run(answers.publish("dns-01", "_acme-challenge.app.example.com", "t", "value-1"))
    zone = dns_server.Zone(name="example.com.", serial=1, nameservers=["ns1.local."])
    reply = dns_server.answer(_query("_acme-challenge.app.example.com", 16), [zone])
    assert reply[:2] == b"\x12\x34"
    assert reply[3] & 0x0F == 0, "NOERROR"
    assert struct.unpack("!H", reply[6:8])[0] == 1, "one answer"
    assert b"\x07value-1" in reply
    answers.dns.clear()


def test_the_dns_server_refuses_an_acme_name_with_no_answer_and_no_zone(
    answers: acme.Answers,
) -> None:
    from app.cloud.network import dns_server

    reply = dns_server.answer(_query("_acme-challenge.nothing.example.com", 16), [])
    assert reply[3] & 0x0F == dns_server.REFUSED


def test_acme_dns_challenge_turns_the_dns_server_on(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.cloud import network as network_pkg

    monkeypatch.setattr(
        network_pkg,
        "acme_settings",
        lambda: AcmeSettings(network_acme_directory=DIR, network_acme_challenge="dns-01"),
    )
    assert network_pkg.dns_enabled()
    monkeypatch.setattr(
        network_pkg,
        "acme_settings",
        lambda: AcmeSettings(network_acme_directory=DIR, network_acme_challenge="http-01"),
    )
    assert network_pkg.proxy_enabled()
    monkeypatch.setattr(
        network_pkg, "acme_settings", lambda: AcmeSettings(network_acme_directory=None)
    )
    assert not network_pkg._acme_challenge("dns-01")


async def test_an_acme_refusal_becomes_the_clouds_own_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from starlette.requests import Request
    from starlette.responses import JSONResponse

    from app.cloud import network as network_pkg
    from app.cloud.call import Refused

    async def answer(call: Any) -> None:
        raise acme.AcmeError("The ACME server refused the request (403). Terms not agreed.")

    def render(refused: Refused, request_id: str) -> JSONResponse:
        return JSONResponse(
            {"code": refused.code, "message": refused.message}, status_code=refused.status
        )

    fake = SimpleNamespace(
        STORE=Refused("InvalidParameter", "x", 400), answer=answer, render=render
    )
    monkeypatch.setattr(network_pkg, "_cloud", lambda *args: fake)

    class Begin:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *exc: object) -> bool:
            return False

    class Sessions:
        def begin(self) -> Begin:
            return Begin()

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    scope = {
        "type": "http",
        "method": "POST",
        "raw_path": b"/x",
        "query_string": b"",
        "headers": [],
    }
    fake_sessions: Any = Sessions()
    no_settings: Any = None
    response = await network_pkg.serve(Request(scope, receive), "rid", fake_sessions, no_settings)
    assert response.status_code == 400
    assert b"Terms not agreed" in response.body
    assert b"InvalidParameter" in response.body


async def test_authority_takes_the_acme_path_when_its_address_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.cloud.network import acme_account, authority

    ca = FakeCA(offer=("http-01",))
    key_pem = acme.new_account_key()
    real_client = httpx.AsyncClient

    async def account_key(session: Any, box: Any, settings: Any) -> str:
        return key_pem

    monkeypatch.setattr(authority, "_secret", "s" * 40)
    monkeypatch.setattr(authority, "acme_settings", lambda: _settings())
    monkeypatch.setattr(acme_account, "account_key", account_key)
    monkeypatch.setattr(
        acme_account.httpx, "AsyncClient", lambda **kw: real_client(transport=ca.transport(), **kw)
    )

    cert_pem, key_out, chain = await authority.issue_keyed(None, NAMES, 30)  # type: ignore[arg-type]
    assert cert_pem.startswith("-----BEGIN CERTIFICATE-----")
    assert key_out.startswith("-----BEGIN PRIVATE KEY-----")
    assert chain.count("BEGIN CERTIFICATE") == 1
    assert ca.csr_names == NAMES
