import asyncio
import socket
from collections.abc import AsyncIterator

import pytest

from app.assistant.browser.policy import allowed, changes, masked, public_host, site_host
from app.config import _browser

SITES = ["example.com", "shop.example.org"]


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/",
        "https://www.example.com/parcels?id=1",
        "https://a.b.example.com/x",
        "https://EXAMPLE.com/",
        "https://example.com:443/",
        "https://shop.example.org/cart",
    ],
)
def test_a_site_and_the_names_under_it_are_allowed(url: str) -> None:
    assert allowed(url, SITES)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/",
        "https://example.com:8443/",
        "https://example.com:99999/",
        "https://site@evil.example/",
        "https://example.com@evil.example/",
        "https://example.com.evil.example/",
        "https://example.com./",
        "https://evil.example/?next=example.com",
        "https://notexample.com/",
        "https://93.184.216.34/",
        "https://[2001:db8::1]/",
        "https://localhost/",
        "https:///path",
        "https://evil.example\\.example.com/",
        "https://example.com%2Eevil.example/",
        "https://example.com\\@evil.example/",
        "https://exam\u212ale.com/",
    ],
)
def test_anything_else_is_refused(url: str) -> None:
    assert not allowed(url, SITES)


def test_a_name_that_only_reads_as_a_site_in_lower_case_is_refused() -> None:
    # The Kelvin sign lower-cases to "k", so the name would read as examkle.com to Python.
    assert not allowed("https://exam\u212ale.com/", ["examkle.com"])


def test_no_site_means_nothing_is_allowed() -> None:
    assert not allowed("https://example.com/", [])


@pytest.mark.parametrize(
    ("address", "host"),
    [
        ("example.com", "example.com"),
        ("https://www.Example.com/path?x=1", "example.com"),
        ("  WWW.shop.example.org  ", "shop.example.org"),
        ("http://shop.example.org:8443/", "shop.example.org"),
    ],
)
def test_a_site_is_kept_as_a_lower_case_host(address: str, host: str) -> None:
    assert site_host(address) == host


@pytest.mark.parametrize(
    "address",
    [
        "",
        "localhost",
        "192.168.0.1",
        "http://[::1]/",
        "exa mple.com",
        "http://[bad",
        "a" * 300 + ".com",
        "-bad.example.com",
        "example..com",
    ],
)
def test_a_name_that_is_not_public_is_refused(address: str) -> None:
    with pytest.raises(ValueError, match="public site name"):
        site_host(address)


@pytest.mark.parametrize(
    ("kind", "words"),
    [
        ("password", ()),
        ("text", ("current-password",)),
        ("text", ("", "otp-code")),
        ("text", ("", "", "Card number")),
        ("text", ("cc-number",)),
        ("text", ("", "", "Security code")),
        ("text", ("cc-csc",)),
        ("text", ("", "", "CVV")),
        ("text", ("", "", "CVC")),
        ("text", ("", "", "Shipping pin")),
        ("text", ("", "", "One-time code")),
        ("text", ("", "", "Verification code")),
        ("text", ("", "", "Passwd")),
        ("text", ("pwd", "", "")),
        ("text", ("", "", "", "", "", "Enter your password")),
        ("text", ("", "", "", "", "pin-box")),
    ],
)
def test_a_secret_field_is_masked(kind: str, words: tuple[str, ...]) -> None:
    assert masked(kind, *words)


@pytest.mark.parametrize(
    ("kind", "words"),
    [("text", ("", "", "Search", "Find a parcel")), ("text", ("", "", "Shipping", ""))],
)
def test_an_ordinary_field_is_not_masked(kind: str, words: tuple[str, ...]) -> None:
    assert not masked(kind, *words)


@pytest.mark.parametrize(
    "texts",
    [
        ("Delete account",),
        ("Log out",),
        ("Sign Out",),
        ("", "https://example.com/de%6cete/9"),
        ("", "https://example.com/de%256cete/9"),
        ("Dele\uff54e",),
        ("Log-out",),
        ("logout",),
        ("Remove", ""),
        ("", "https://example.com/x?do=Submit"),
        ("Pay now",),
        ("Pay-now",),
        ("buyNow",),
        ("Checkout",),
        ("Purchase",),
        ("Transfer money",),
        ("Withdraw cash",),
        ("", "https://example.com/order?id=1"),
        ("", "https://example.com/pay"),
        ("", "https://example.com/accounts/42/unsubscribe"),
    ],
)
def test_a_word_that_may_change_something_is_seen(texts: tuple[str, ...]) -> None:
    assert changes(*texts)


@pytest.mark.parametrize(
    "texts",
    [
        ("Track parcel", "https://example.com/track"),
        ("", "https://example.com/orders/42"),
        ("", "https://example.com/payments"),
        ("", "https://example.com/display"),
        ("", "https://example.com/payments?view=list"),
        ("Orders", ""),
        # A letter that is not plain ASCII no longer counts by itself, as the owner decided.
        ("D\u0435lete",),
    ],
)
def test_a_plain_link_or_name_is_not_seen_as_a_change(texts: tuple[str, ...]) -> None:
    assert not changes(*texts)


@pytest.fixture
async def dns(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[dict[str, list[str]]]:
    table: dict[str, list[str]] = {}

    async def lookup(host: str, port: int, **kwargs: object) -> list[tuple[object, ...]]:
        if host not in table:
            raise socket.gaierror("no such name")
        return [(socket.AF_INET, 1, 6, "", (address, 443)) for address in table[host]]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", lookup)
    yield table


async def test_a_name_on_the_public_internet_is_public(dns: dict[str, list[str]]) -> None:
    dns["shop.example"] = ["93.184.216.34"]
    assert await public_host("shop.example")


@pytest.mark.parametrize(
    "addresses", [["127.0.0.1"], ["93.184.216.34", "10.0.0.5"], ["169.254.169.254"], []]
)
async def test_a_name_with_a_private_address_is_not_public(
    dns: dict[str, list[str]], addresses: list[str]
) -> None:
    dns["shop.example"] = addresses
    assert not await public_host("shop.example")


async def test_a_name_that_does_not_resolve_is_not_public(dns: dict[str, list[str]]) -> None:
    assert not await public_host("nowhere.example")


@pytest.mark.parametrize("url", ["", "http://127.0.0.1:9224", "http://[::1]:9224"])
def test_the_browser_address_is_a_loopback_address_with_a_port(url: str) -> None:
    assert _browser(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1:9224",
        "http://example.com:9224",
        "http://10.0.0.1:9224",
        "http://127.0.0.1",
        "http://127.0.0.1:abc",
        "http://",
    ],
)
def test_a_browser_address_elsewhere_is_refused(url: str) -> None:
    with pytest.raises(ValueError, match="loopback"):
        _browser(url)
