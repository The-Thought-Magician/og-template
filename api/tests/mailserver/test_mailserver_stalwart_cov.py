"""Stalwart paths the other Stalwart tests do not reach: a server that cannot be reached (only the
error type is named, never the address), a server answer that is not success, a domain that
Stalwart refuses to create (its refusal type is named), a domain with no DKIM key yet, and a DKIM
key that is picked from several rows by domain, selector and stage. The fake JMAP server comes from
test_mailserver_stalwart.py."""

import httpx
import pytest
from pydantic import SecretStr

from app.mailserver.backend import DomainKey
from app.mailserver.settings_stalwart import StalwartSettings
from app.mailserver.stalwart import Stalwart, StalwartError
from tests.mailserver.test_mailserver_stalwart import KEY, FakeJmap, backend


class RefusingDomains(FakeJmap):
    def _method(self, name: str, args: dict, tag: str) -> list:
        if name == "x:Domain/set":
            return [name, {"notCreated": {"new": {"type": "invalidProperties"}}}, tag]
        return super()._method(name, args, tag)


async def test_unreachable_server_names_only_the_error_type() -> None:
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to 10.20.30.40")

    client = httpx.AsyncClient(transport=httpx.MockTransport(unreachable))
    settings = StalwartSettings(enabled=True, api_key=SecretStr(KEY))
    with pytest.raises(StalwartError, match=r"did not answer \(ConnectError\)") as error:
        await Stalwart(client, settings, quota_bytes=1).domain_key("example.com")
    assert "10.20.30.40" not in str(error.value)


async def test_server_answer_that_is_not_success_names_the_status() -> None:
    fake = FakeJmap()
    fake.status = 500
    with pytest.raises(StalwartError, match="status 500"):
        await backend(fake).domain_key("example.com")


async def test_domain_that_stalwart_refuses_to_create_names_the_refusal() -> None:
    with pytest.raises(StalwartError, match=r"did not create the domain \(invalidProperties\)"):
        await backend(RefusingDomains()).ensure_domain("example.com")


async def test_domain_without_a_dkim_key_has_no_public_key() -> None:
    fake = FakeJmap()
    fake.domains = {"d1": "example.com"}
    assert await backend(fake).domain_key("example.com") == DomainKey("example.com", "mail", None)


async def test_dkim_key_is_the_active_one_for_this_domain_and_selector() -> None:
    fake = FakeJmap()
    fake.domains = {"d1": "other.example", "d2": "example.com"}
    fake.dkim = [
        {"id": "k1", "domainId": "d2", "selector": "mail", "stage": "retired", "publicKey": "OLD"},
        {"id": "k2", "domainId": "d2", "selector": "other", "publicKey": "OTHER"},
        {"id": "k3", "domainId": "d1", "selector": "mail", "publicKey": "ELSEWHERE"},
    ]
    assert await backend(fake).domain_key("example.com") == DomainKey("example.com", "mail", None)
    fake.dkim.append(
        {"id": "k4", "domainId": "d2", "selector": "mail", "publicKey": "GOOD"},
    )
    assert await backend(fake).domain_key("Example.com") == DomainKey("example.com", "mail", "GOOD")
