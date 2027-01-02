"""Stalwart as a mail backend, through its management API.

The API is JMAP at STALWART_URL/jmap/. Each call is one HTTP POST with a list of JMAP method calls.
The objects are Stalwart's own types: x:Domain, x:DkimSignature and x:Account.
The field and method names come from Stalwart's reference pages (stalw.art/docs/ref/object/).
They were read, not run against a server, so the first live run must confirm them.
The API key goes only in the Authorization header, and no error text carries it or a password.
"""

import asyncio
from dataclasses import dataclass
from typing import Any, ClassVar

import httpx
from cryptography.hazmat.primitives import serialization

from app.mailserver import domains
from app.mailserver.accounts import AccountError, check_password, parse_address
from app.mailserver.backend import DEFAULT_SELECTOR, BackendError, DomainKey
from app.mailserver.settings_stalwart import StalwartSettings

USING = ["urn:ietf:params:jmap:core", "urn:stalwart:jmap"]
# Stalwart's DKIM type with an RSA key and SHA-256. Our own keys are RSA too.
DKIM_TYPE = "Dkim1RsaSha256"
DKIM_FIELDS = ["domainId", "selector", "publicKey", "stage"]


class StalwartError(BackendError):
    """Stalwart refused the call, or did not answer. The text is a plain sentence."""


def _private_pem() -> str:
    """A PKCS8 PEM key. Blocking, so it runs in a thread."""
    key = domains.make_key()
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return pem.decode("ascii")


@dataclass
class Stalwart:
    name: ClassVar[str] = "stalwart"
    http: httpx.AsyncClient
    settings: StalwartSettings
    quota_bytes: int

    async def _call(self, calls: list[list[Any]]) -> dict[str, dict[str, Any]]:
        """Run the calls in one request. Returns each answer's arguments by its tag."""
        if not self.settings.enabled:
            raise StalwartError("Stalwart is switched off: set STALWART_ENABLED=true first.")
        if self.settings.api_key is None:
            raise StalwartError("STALWART_API_KEY is not set.")
        request = self.http.build_request(
            "POST",
            f"{self.settings.url}/jmap/",
            json={"using": USING, "methodCalls": calls},
            headers={"Authorization": f"Bearer {self.settings.api_key.get_secret_value()}"},
            timeout=self.settings.timeout_seconds,
        )
        try:
            response = await self.http.send(request)
        except httpx.HTTPError as error:
            # The error can hold the address, so only its type is kept.
            raise StalwartError(f"Stalwart did not answer ({type(error).__name__}).") from None
        if response.status_code in (401, 403):
            raise StalwartError("Stalwart refused the API key.")
        if not response.is_success:
            raise StalwartError(f"Stalwart answered with status {response.status_code}.")
        return _answers(response)

    async def _all(self, kind: str, properties: list[str]) -> list[dict[str, Any]]:
        """Every object of one type: a query for the ids, then a get for their properties."""
        ids = (await self._call([[f"{kind}/query", {}, "q"]]))["q"].get("ids") or []
        if not ids:
            return []
        got = await self._call([[f"{kind}/get", {"ids": ids, "properties": properties}, "g"]])
        return list(got["g"].get("list") or [])

    async def _create(self, kind: str, body: dict[str, Any], what: str) -> str:
        """Create one object and return its id. A refusal names only its type."""
        made = (await self._call([[f"{kind}/set", {"create": {"new": body}}, "s"]]))["s"]
        created = (made.get("created") or {}).get("new")
        if created is not None:
            return str(created.get("id", ""))
        refused = (made.get("notCreated") or {}).get("new") or {}
        raise StalwartError(f"Stalwart did not create {what} ({refused.get('type', 'unknown')}).")

    async def _domain_id(self, domain: str) -> str | None:
        for row in await self._all("x:Domain", ["name"]):
            if str(row.get("name", "")).lower() == domain:
                return str(row["id"])
        return None

    async def _dkim_row(self, domain_id: str) -> dict[str, Any] | None:
        for row in await self._all("x:DkimSignature", DKIM_FIELDS):
            if (
                row.get("domainId") == domain_id
                and row.get("selector") == DEFAULT_SELECTOR
                and row.get("stage", "active") == "active"
            ):
                return row
        return None

    async def domain_key(self, domain: str) -> DomainKey | None:
        domain = domain.lower()
        domain_id = await self._domain_id(domain)
        if domain_id is None:
            return None
        row = await self._dkim_row(domain_id)
        return DomainKey(domain, DEFAULT_SELECTOR, (row or {}).get("publicKey") or None)

    async def ensure_domain(self, domain: str) -> DomainKey:
        domain = domain.lower()
        domain_id = await self._domain_id(domain)
        if domain_id is None:
            domain_id = await self._create(
                "x:Domain", {"name": domain, "enable": True}, "the domain"
            )
        if await self._dkim_row(domain_id) is None:
            pem = await asyncio.to_thread(_private_pem)
            body = {
                "@type": DKIM_TYPE,
                "domainId": domain_id,
                "selector": DEFAULT_SELECTOR,
                "privateKey": pem,
            }
            await self._create("x:DkimSignature", body, "the DKIM key")
        row = await self._dkim_row(domain_id)
        return DomainKey(domain, DEFAULT_SELECTOR, (row or {}).get("publicKey") or None)

    async def create_account(self, address: str, password: str) -> None:
        try:
            parsed = parse_address(address)
            check_password(password)
        except AccountError as error:
            raise StalwartError(str(error)) from None
        local, domain = parsed.local, parsed.domain
        domain_id = await self._domain_id(domain)
        if domain_id is None:
            raise StalwartError("Stalwart does not serve that domain yet: add it first.")
        body = {
            "@type": "User",
            "name": local,
            "domainId": domain_id,
            "credentials": [{"@type": "Password", "secret": password}],
            "quotas": {"maxDiskQuota": self.quota_bytes},
        }
        await self._create("x:Account", body, "the account")


def _answers(response: httpx.Response) -> dict[str, dict[str, Any]]:
    """The arguments of each method response, by tag. A JMAP error raises with its short type."""
    try:
        by_tag: dict[str, dict[str, Any]] = {}
        for name, args, tag in response.json()["methodResponses"]:
            if name == "error":
                raise StalwartError(f"Stalwart refused the call ({args.get('type', 'unknown')}).")
            by_tag[tag] = args
    except StalwartError:
        raise
    except (ValueError, KeyError, TypeError, AttributeError):
        raise StalwartError("Stalwart gave an answer that is not a JMAP response.") from None
    return by_tag
