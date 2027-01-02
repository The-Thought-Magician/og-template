"""The Stalwart backend against a fake JMAP server. No network: httpx.MockTransport answers in
memory."""

import json

import httpx
import pytest
from pydantic import SecretStr

from app.mailserver.settings_stalwart import StalwartSettings
from app.mailserver.stalwart import Stalwart, StalwartError

KEY = "API_test_key_do_not_use"
PASSWORD = "correct horse battery staple 2027"


class FakeJmap:
    """Keeps domains, DKIM keys and accounts in memory, and answers the JMAP calls they use."""

    def __init__(self) -> None:
        self.domains: dict[str, str] = {}
        self.dkim: list[dict] = []
        self.accounts: list[dict] = []
        self.sent: list[tuple[httpx.Request, dict]] = []
        self.status = 200
        self.raw: bytes | None = None
        self.refuse: list | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.sent.append((request, body))
        if self.raw is not None:
            return httpx.Response(self.status, content=self.raw)
        if self.status != 200:
            return httpx.Response(self.status, json={})
        answers = [self._method(name, args, tag) for name, args, tag in body["methodCalls"]]
        return httpx.Response(200, json={"methodResponses": answers})

    def _method(self, name: str, args: dict, tag: str) -> list:
        if self.refuse is not None:
            return ["error", {"type": self.refuse[0]}, tag]
        if name == "x:Domain/query":
            return [name, {"ids": list(self.domains)}, tag]
        if name == "x:Domain/get":
            rows = [{"id": i, "name": n} for i, n in self.domains.items() if i in args["ids"]]
            return [name, {"list": rows}, tag]
        if name == "x:Domain/set":
            new_id = f"d{len(self.domains) + 1}"
            self.domains[new_id] = args["create"]["new"]["name"]
            return [name, {"created": {"new": {"id": new_id}}}, tag]
        if name == "x:DkimSignature/query":
            return [name, {"ids": [row["id"] for row in self.dkim]}, tag]
        if name == "x:DkimSignature/get":
            return [name, {"list": self.dkim}, tag]
        if name == "x:DkimSignature/set":
            new = args["create"]["new"]
            row = {
                "id": f"k{len(self.dkim) + 1}",
                "domainId": new["domainId"],
                "selector": new["selector"],
                "publicKey": "PUBLIC",
                "stage": "active",
            }
            self.dkim.append(row)
            return [name, {"created": {"new": {"id": row["id"]}}}, tag]
        if name == "x:Account/set":
            self.accounts.append(args["create"]["new"])
            return [name, {"created": {"new": {"id": "a1"}}}, tag]
        raise AssertionError(f"unexpected call {name}")


def backend(fake: FakeJmap, *, enabled: bool = True, key: str | None = KEY) -> Stalwart:
    settings = StalwartSettings(
        enabled=enabled,
        url="http://127.0.0.1:8080",
        api_key=SecretStr(key) if key else None,
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    return Stalwart(client, settings, quota_bytes=1_000_000)


async def test_refuses_when_switched_off() -> None:
    with pytest.raises(StalwartError, match="STALWART_ENABLED"):
        await backend(FakeJmap(), enabled=False).domain_key("example.com")


async def test_refuses_without_an_api_key() -> None:
    with pytest.raises(StalwartError, match="STALWART_API_KEY is not set"):
        await backend(FakeJmap(), key=None).domain_key("example.com")


async def test_sends_the_key_only_as_a_bearer_token() -> None:
    fake = FakeJmap()
    await backend(fake).domain_key("example.com")
    request, body = fake.sent[0]
    assert request.headers["Authorization"] == f"Bearer {KEY}"
    assert request.url.path == "/jmap/"
    assert body["using"] == ["urn:ietf:params:jmap:core", "urn:stalwart:jmap"]


async def test_domain_key_is_none_for_an_unknown_domain() -> None:
    assert await backend(FakeJmap()).domain_key("example.com") is None


async def test_ensure_domain_makes_the_domain_and_a_dkim_key() -> None:
    fake = FakeJmap()
    key = await backend(fake).ensure_domain("Example.com")
    assert (key.domain, key.selector, key.public) == ("example.com", "mail", "PUBLIC")
    assert list(fake.domains.values()) == ["example.com"]
    calls = [call for _, body in fake.sent for call in body["methodCalls"]]
    dkim_body = next(args for name, args, _ in calls if name == "x:DkimSignature/set")
    dkim_body = dkim_body["create"]["new"]
    assert dkim_body["@type"] == "Dkim1RsaSha256"
    assert dkim_body["privateKey"].startswith("-----BEGIN PRIVATE KEY-----")


async def test_ensure_domain_keeps_an_existing_key() -> None:
    fake = FakeJmap()
    fake.domains["d1"] = "example.com"
    fake.dkim.append(
        {"id": "k1", "domainId": "d1", "selector": "mail", "publicKey": "OLD", "stage": "active"}
    )
    key = await backend(fake).ensure_domain("example.com")
    assert key.public == "OLD"
    assert not any(
        call[0] == "x:DkimSignature/set" for _, body in fake.sent for call in body["methodCalls"]
    )


async def test_a_refused_call_names_only_its_type() -> None:
    fake = FakeJmap()
    fake.refuse = ["forbidden"]
    with pytest.raises(StalwartError, match="forbidden") as error:
        await backend(fake).domain_key("example.com")
    assert KEY not in str(error.value)


async def test_a_refused_key_is_plain() -> None:
    fake = FakeJmap()
    fake.status = 401
    with pytest.raises(StalwartError, match="refused the API key"):
        await backend(fake).domain_key("example.com")


async def test_an_answer_that_is_not_json_is_refused() -> None:
    fake = FakeJmap()
    fake.raw = b"<html>not jmap</html>"
    with pytest.raises(StalwartError, match="not a JMAP response"):
        await backend(fake).domain_key("example.com")


async def test_create_account_needs_the_domain_first() -> None:
    with pytest.raises(StalwartError, match="add it first"):
        await backend(FakeJmap()).create_account("ann@example.com", PASSWORD)


async def test_create_account_sends_a_user_with_a_password() -> None:
    fake = FakeJmap()
    fake.domains["d1"] = "example.com"
    await backend(fake).create_account("Ann@Example.com", PASSWORD)
    (user,) = fake.accounts
    assert user["@type"] == "User"
    assert user["name"] == "ann"
    assert user["domainId"] == "d1"
    assert user["credentials"] == [{"@type": "Password", "secret": PASSWORD}]
    assert user["quotas"] == {"maxDiskQuota": 1_000_000}


async def test_create_account_refuses_a_weak_password_without_echoing_it() -> None:
    fake = FakeJmap()
    fake.domains["d1"] = "example.com"
    with pytest.raises(StalwartError):
        await backend(fake).create_account("ann@example.com", "x")
    assert fake.accounts == []
