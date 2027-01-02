"""The forwarder's DSN rules and its failures, and the screens' DSN and search helpers. No network:
the HTTP client is a mock transport."""

import httpx
import pytest

from app.errors import forward
from app.errors.read import _like, dsn

KEY = "a" * 32
PROJECT = 42


def test_endpoint_of_a_plain_dsn() -> None:
    url, key = forward.endpoint(f"https://{KEY}@sentry.example.com/42")
    assert url == "https://sentry.example.com/api/42/envelope/"
    assert key == KEY


def test_endpoint_keeps_a_path_prefix_and_a_port() -> None:
    url, _ = forward.endpoint(f"https://{KEY}@host.example.com:8443/errors/42")
    assert url == "https://host.example.com:8443/errors/api/42/envelope/"


def test_local_http_is_allowed_for_development() -> None:
    url, _ = forward.endpoint(f"http://{KEY}@localhost:9000/1")
    assert url == "http://localhost:9000/api/1/envelope/"


@pytest.mark.parametrize(
    "dsn",
    [
        f"http://{KEY}@remote.example.com/1",
        "https://sentry.example.com/1",
        f"https://{KEY}@sentry.example.com/",
        f"https://{KEY}@sentry.example.com:99999/1",
        "not a dsn",
    ],
)
def test_bad_dsns_are_refused(dsn: str) -> None:
    with pytest.raises(forward.BadDsn):
        forward.endpoint(dsn)


async def test_send_posts_the_body_with_the_key() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "x"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await forward.send(http, f"https://{KEY}@sentry.example.com/42", b"{}\n")
    assert len(seen) == 1
    sent = seen[0]
    assert str(sent.url) == "https://sentry.example.com/api/42/envelope/"
    assert sent.content == b"{}\n"
    assert sent.headers["content-type"] == "application/x-sentry-envelope"
    assert f"sentry_key={KEY}" in sent.headers["x-sentry-auth"]


async def test_send_logs_a_refusal_and_does_not_raise(caplog: pytest.LogCaptureFixture) -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(429))
    ) as http:
        await forward.send(http, f"https://{KEY}@sentry.example.com/42", b"{}")
    assert "HTTP 429" in caplog.text


async def test_send_logs_a_network_failure_and_does_not_raise(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(broken)) as http:
        await forward.send(http, f"https://{KEY}@sentry.example.com/42", b"{}")
    assert "ConnectError" in caplog.text


async def test_send_logs_a_bad_dsn_and_does_not_call_out(caplog: pytest.LogCaptureFixture) -> None:
    def never(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no call expected")

    async with httpx.AsyncClient(transport=httpx.MockTransport(never)) as http:
        await forward.send(http, "http://remote.example.com/1", b"{}")
    assert "BadDsn" in caplog.text


def test_dsn_is_none_without_a_public_address() -> None:
    assert dsn(None, KEY, PROJECT) is None
    assert dsn("", KEY, PROJECT) is None


def test_dsn_from_the_public_address() -> None:
    assert (
        dsn("https://errors.example.com/", KEY, PROJECT)
        == f"https://{KEY}@errors.example.com/{PROJECT}"
    )


def test_dsn_last_part_is_digits_only() -> None:
    address = dsn("https://errors.example.com/", KEY, 7)
    assert address is not None
    last = address.rsplit("/", 1)[1]
    assert last == "7"
    assert last.isdigit()


def test_dsn_keeps_a_path_prefix() -> None:
    assert (
        dsn("https://host.example.com/errs/", KEY, PROJECT)
        == f"https://{KEY}@host.example.com/errs/{PROJECT}"
    )


def test_search_text_is_escaped() -> None:
    assert _like("50%_") == "%50\\%\\_%"
    assert _like("a\\b") == "%a\\\\b%"
