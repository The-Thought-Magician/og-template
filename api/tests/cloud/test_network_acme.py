"""ACME client: one fake ACME server behind httpx.MockTransport. Each request's JWS is checked
(nonce used once, signature with the key in the header), so a wrong signing fails here."""

import asyncio
import base64
import hashlib
from collections.abc import Callable

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.cloud.network import acme

from .acme_support import DIR, NAMES, FakeCA, _nosleep, _settings, token_for


@pytest.fixture
def answers() -> acme.Answers:
    # The fake server reads the module's ANSWERS, so the tests use that object, cleared first.
    acme.ANSWERS.http.clear()
    acme.ANSWERS.dns.clear()
    return acme.ANSWERS


async def test_http_challenge_gets_a_certificate_and_its_answer(answers: acme.Answers) -> None:
    ca = FakeCA(offer=("http-01",))
    key_pem = acme.new_account_key()
    thumb = acme.thumbprint(acme.load_account_key(key_pem))
    async with httpx.AsyncClient(transport=ca.transport()) as http:
        issued = await acme.issue(
            http, _settings(), key_pem, NAMES, answers=answers, sleep=_nosleep
        )
    assert ca.csr_names == NAMES
    assert issued.cert_pem.startswith("-----BEGIN CERTIFICATE-----")
    assert issued.chain_pem.count("BEGIN CERTIFICATE") == 1
    assert ca.cert_accept == acme.CHAIN
    assert ca.seen["app.example.com"] == f"{token_for('app.example.com', 'http-01')}.{thumb}"
    assert answers.http == {}, "the answer is removed when the order ends"


async def test_dns_challenge_publishes_the_txt_value_and_removes_it(answers: acme.Answers) -> None:
    ca = FakeCA(offer=("dns-01",))
    key_pem = acme.new_account_key()
    thumb = acme.thumbprint(acme.load_account_key(key_pem))
    async with httpx.AsyncClient(transport=ca.transport()) as http:
        await acme.issue(
            http,
            _settings(network_acme_challenge="dns-01"),
            key_pem,
            NAMES[:1],
            answers=answers,
            sleep=_nosleep,
        )
    key_auth = f"{token_for('app.example.com', 'dns-01')}.{thumb}"
    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(key_auth.encode()).digest()).rstrip(b"=").decode()
    )
    assert ca.seen["app.example.com"] == expected
    assert answers.dns_values("_acme-challenge.app.example.com") == []


async def test_contact_is_sent_only_when_an_address_is_set(answers: acme.Answers) -> None:
    ca = FakeCA()
    async with httpx.AsyncClient(transport=ca.transport()) as http:
        await acme.issue(
            http,
            _settings(network_acme_email="owner@example.com"),
            acme.new_account_key(),
            NAMES[:1],
            answers=answers,
            sleep=_nosleep,
        )
    assert ca.contact == ["mailto:owner@example.com"]


async def test_no_address_is_refused(answers: acme.Answers) -> None:
    async with httpx.AsyncClient(transport=FakeCA().transport()) as http:
        with pytest.raises(acme.AcmeError, match="No ACME address"):
            await acme.issue(
                http, _settings(network_acme_directory=None), acme.new_account_key(), NAMES
            )


@pytest.mark.parametrize("address", ["http://ca.test/directory", "ftp://ca.test/x"])
async def test_directory_must_be_https(address: str) -> None:
    async with httpx.AsyncClient(transport=FakeCA().transport()) as http:
        with pytest.raises(acme.AcmeError, match="https"):
            await acme.directory(http, address)


async def test_directory_without_new_order_is_refused() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"newNonce": "https://ca.test/nonce", "newAccount": "https://ca.test/acct"}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(acme.AcmeError, match="newOrder"):
            await acme.directory(http, DIR)


async def test_directory_that_is_not_200_is_refused() -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(503))
    ) as http:
        with pytest.raises(acme.AcmeError, match="could not be read"):
            await acme.directory(http, DIR)


@pytest.mark.parametrize(
    "name", ["*.example.com", "Not A Name", "localhost", "a" * 70 + ".example.com"]
)
async def test_bad_names_are_refused(name: str) -> None:
    async with httpx.AsyncClient(transport=FakeCA().transport()) as http:
        with pytest.raises(acme.AcmeError):
            await acme.issue(http, _settings(), acme.new_account_key(), [name], sleep=_nosleep)


async def test_empty_or_too_many_names_are_refused() -> None:
    async with httpx.AsyncClient(transport=FakeCA().transport()) as http:
        with pytest.raises(acme.AcmeError, match="between 1"):
            await acme.issue(http, _settings(), acme.new_account_key(), [])
        many = [f"h{i}.example.com" for i in range(acme.MAX_NAMES + 1)]
        with pytest.raises(acme.AcmeError, match="between 1"):
            await acme.issue(http, _settings(), acme.new_account_key(), many)


async def test_missing_challenge_type_is_refused(answers: acme.Answers) -> None:
    ca = FakeCA(offer=("dns-01",))
    async with httpx.AsyncClient(transport=ca.transport()) as http:
        with pytest.raises(acme.AcmeError, match="no http-01 challenge"):
            await acme.issue(
                http,
                _settings(),
                acme.new_account_key(),
                NAMES[:1],
                answers=answers,
                sleep=_nosleep,
            )


async def test_invalid_authorization_is_refused(answers: acme.Answers) -> None:
    ca = FakeCA(authz="invalid")
    async with httpx.AsyncClient(transport=ca.transport()) as http:
        with pytest.raises(acme.AcmeError, match="did not accept"):
            await acme.issue(
                http,
                _settings(),
                acme.new_account_key(),
                NAMES[:1],
                answers=answers,
                sleep=_nosleep,
            )
    assert answers.http == {}


async def test_invalid_order_is_refused(answers: acme.Answers) -> None:
    ca = FakeCA(order="invalid")
    async with httpx.AsyncClient(transport=ca.transport()) as http:
        with pytest.raises(acme.AcmeError, match="did not accept"):
            await acme.issue(
                http,
                _settings(),
                acme.new_account_key(),
                NAMES[:1],
                answers=answers,
                sleep=_nosleep,
            )


async def test_pending_authorization_times_out(answers: acme.Answers) -> None:
    ca = FakeCA(authz="pending")
    async with httpx.AsyncClient(transport=ca.transport()) as http:
        with pytest.raises(acme.AcmeError, match="in time"):
            await acme.issue(
                http,
                _settings(),
                acme.new_account_key(),
                NAMES[:1],
                answers=answers,
                sleep=_nosleep,
            )


async def test_chain_without_a_certificate_is_refused(answers: acme.Answers) -> None:
    ca = FakeCA(cert=False)
    original = ca.handle

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/cert/1":
            return httpx.Response(200, text="no pem here")
        return original(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(acme.AcmeError, match="no certificate"):
            await acme.issue(
                http,
                _settings(),
                acme.new_account_key(),
                NAMES[:1],
                answers=answers,
                sleep=_nosleep,
            )


async def test_missing_nonce_is_refused() -> None:
    ca = FakeCA(nonces=False)
    async with httpx.AsyncClient(transport=ca.transport()) as http:
        with pytest.raises(acme.AcmeError, match="no nonce"):
            await acme.issue(http, _settings(), acme.new_account_key(), NAMES[:1], sleep=_nosleep)


async def test_a_refusal_from_the_server_shows_its_detail() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/acct":
            return httpx.Response(403, json={"type": "x", "detail": "Terms not agreed."})
        return FakeCA().handle(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(acme.AcmeError, match="Terms not agreed"):
            await acme.issue(http, _settings(), acme.new_account_key(), NAMES[:1], sleep=_nosleep)


async def test_oversized_document_is_refused() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/nonce":
            return httpx.Response(200, headers={"Replay-Nonce": "n"})
        return httpx.Response(
            201, content=b"x" * (acme.MAX_DOCUMENT + 1), headers={"Location": "u"}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        s = acme.Session(
            http,
            ec.generate_private_key(ec.SECP256R1()),
            {"newNonce": "https://ca.test/nonce"},
            _nosleep,
            0.0,
        )
        with pytest.raises(acme.AcmeError, match="too large"):
            await acme._post(s, "https://ca.test/acct", {})


def test_account_key_must_be_p256() -> None:
    key = ec.generate_private_key(ec.SECP384R1())
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    with pytest.raises(acme.AcmeError, match="P-256"):
        acme.load_account_key(pem.decode("ascii"))


def test_account_key_round_trips() -> None:
    pem = acme.new_account_key()
    assert acme.thumbprint(acme.load_account_key(pem)) == acme.thumbprint(
        acme.load_account_key(pem)
    )
    assert acme.thumbprint(acme.load_account_key(pem)) != acme.thumbprint(
        acme.load_account_key(acme.new_account_key())
    )


def test_unreadable_account_key_is_a_plain_refusal() -> None:
    with pytest.raises(acme.AcmeError, match="readable PEM"):
        acme.load_account_key("not a key")


def test_answers_dns_remove_keeps_other_values() -> None:
    answers = acme.Answers()

    async def run() -> None:
        await answers.publish("dns-01", "_acme-challenge.a.example.com", "t", "v1")
        await answers.publish("dns-01", "_acme-challenge.a.example.com", "t", "v2")
        await answers.remove("dns-01", "_acme-challenge.a.example.com", "t", "v1")
        await answers.remove("dns-01", "_acme-challenge.none.example.com", "t", "v1")
        await answers.remove("http-01", "a.example.com", "missing", "x")

    asyncio.run(run())
    assert answers.dns_values("_acme-challenge.a.example.com") == ["v2"]
    assert answers.http_answer("missing") is None


def _changed(
    response: httpx.Response, *, drop_header: str = "", drop_key: str = ""
) -> httpx.Response:
    """The same reply with one header or one field of its JSON taken away."""
    headers = {
        k: v
        for k, v in response.headers.items()
        if k.lower() not in ("content-length", drop_header.lower())
    }
    doc = response.json()
    doc.pop(drop_key, None)
    return httpx.Response(response.status_code, json=doc, headers=headers)


def _server_that_changes(
    ca: FakeCA, path: str, change: Callable[[httpx.Response], httpx.Response]
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        response = ca.handle(request)
        return change(response) if request.url.path == path else response

    return httpx.MockTransport(handler)


@pytest.mark.parametrize(
    ("path", "change", "message"),
    [
        ("/acct", lambda r: _changed(r, drop_header="Location"), "no account address"),
        ("/order", lambda r: _changed(r, drop_header="Location"), "no order address"),
        ("/order/1", lambda r: _changed(r, drop_key="finalize"), "no finalize address"),
        ("/order/1", lambda r: _changed(r, drop_key="certificate"), "no certificate address"),
    ],
)
async def test_a_reply_without_the_address_it_must_give_is_refused(
    answers: acme.Answers,
    path: str,
    change: Callable[[httpx.Response], httpx.Response],
    message: str,
) -> None:
    ca = FakeCA(offer=("http-01",))
    async with httpx.AsyncClient(transport=_server_that_changes(ca, path, change)) as http:
        with pytest.raises(acme.AcmeError, match=message):
            await acme.issue(
                http,
                _settings(),
                acme.new_account_key(),
                NAMES[:1],
                answers=answers,
                sleep=_nosleep,
            )


async def test_a_refusal_that_is_not_json_still_names_the_status(answers: acme.Answers) -> None:
    ca = FakeCA()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/acct":
            return httpx.Response(400, text="not json")
        return ca.handle(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(acme.AcmeError, match=r"refused the request \(400\)"):
            await acme.issue(
                http,
                _settings(),
                acme.new_account_key(),
                NAMES[:1],
                answers=answers,
                sleep=_nosleep,
            )


async def test_an_authorization_that_is_already_valid_needs_no_answer(
    answers: acme.Answers,
) -> None:
    ca = FakeCA(offer=("http-01",))

    def handler(request: httpx.Request) -> httpx.Response:
        response = ca.handle(request)
        if request.url.path.startswith("/authz/"):
            doc = response.json() | {"status": "valid"}
            return httpx.Response(200, json=doc, headers=response.headers)
        return response

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        issued = await acme.issue(
            http, _settings(), acme.new_account_key(), NAMES[:1], answers=answers, sleep=_nosleep
        )
    assert issued.cert_pem.startswith("-----BEGIN CERTIFICATE-----")
    assert ca.challenged == set(), "no challenge is answered for a valid authorization"
    assert "app.example.com" not in ca.seen
