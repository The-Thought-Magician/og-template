"""What the Amazon network operations share: the call they get, the services that are switched
on, names and ids, the signature check with a region of its own, page tokens and the refusals
that every protocol shows in its own shape.

A refusal is a `Refused` with the cloud's own error code and one plain sentence. The codes are
the ones the official client knows, so its errors keep their names."""

import re
import secrets
import string
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth, secret_store
from app.cloud.call import Call, Refused
from app.cloud.errors import CloudError
from app.cloud.network import settings_amazon
from app.cloud.network.settings_amazon import NetworkSettings
from app.config import Settings

CLOUD = "amazon"
PAGE_CLOUD = "amazon-network"
Params = dict[str, Any]
ALNUM_LOWER = string.ascii_lowercase + string.digits
ALNUM_UPPER = string.ascii_uppercase + string.digits
# Names the load balancers and the gateways take: letters, digits and hyphens.
ELB_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,30}[A-Za-z0-9])?")
INTERNAL = Refused("InternalFailure", "The server failed. Try again.", 500)
OFF_GATEWAYS = "API Gateway is off on this server: set NETWORK_GATEWAYS_ENABLED=true to turn it on."
OFF_BALANCERS = "Load balancers are off on this server: set NETWORK_BALANCERS_ENABLED=true."
OFF_DNS = "Route 53 is off on this server: set NETWORK_DNS_ENABLED=true to turn it on."
OFF_CERTIFICATES = "Certificates are off on this server: set NETWORK_CERTIFICATES_ENABLED=true."


@dataclass(frozen=True)
class Ask:
    """One operation's request: the call, the key that signed it, the parts of the path, the
    query and the parsed body."""

    call: Call
    caller: auth.Caller
    params: Params = field(default_factory=dict)
    path: Mapping[str, str] = field(default_factory=dict)
    # The first value of each query parameter, and all of them for a repeated one.
    query: Mapping[str, str] = field(default_factory=dict)
    query_all: Mapping[str, list[str]] = field(default_factory=dict)

    @property
    def session(self) -> AsyncSession:
        return self.call.session

    @property
    def now(self) -> datetime:
        return self.call.now

    @property
    def settings(self) -> Settings:
        return self.call.settings

    @property
    def server(self) -> str:
        return auth.server_secret(self.call.settings)


def net() -> NetworkSettings:
    """The network settings. Read through the module, so that a test can replace them."""
    return settings_amazon.network_settings()


def off(sentence: str) -> Refused:
    return Refused("UnsupportedOperation", sentence, 400)


def require(enabled: bool, sentence: str) -> None:
    """Refuses the call when its service is switched off."""
    if not enabled:
        raise off(sentence)


def random_id(alphabet: str, length: int) -> str:
    return "".join(secrets.choice(alphabet) for _ in range(length))


def may_use(caller: auth.Caller, name: str) -> bool:
    """Whether the key may use a named object, by the name prefix it was made with. A key with
    no prefix may use nothing here; an empty prefix means every name."""
    prefix = getattr(caller, "network_prefix", None)
    return prefix is not None and name.startswith(prefix)


def clean_text(value: object, label: str, high: int, *, low: int = 0) -> str:
    """A string within its length. A NUL character is refused: Postgres stores none."""
    if not isinstance(value, str) or not low <= len(value) <= high:
        raise Refused("ValidationError", f"{label} must be between {low} and {high} characters.")
    if "\x00" in value:
        raise Refused("ValidationError", f"{label} cannot hold a NUL character.")
    return value


async def signed(call: Call, service: str, region: str | None = None) -> auth.Caller:
    """Checks a call's signature for one service, with its own region when it has one. Raises
    Refused with the cloud's error when the signature is wrong."""
    request = call.request
    try:
        return await auth.authenticate(
            call.session,
            method=request.method,
            path=request.raw_path,
            query=request.query,
            headers=request.headers,
            body=request.body,
            service=service,
            region=region or call.settings.cloud_region,
            server_secret=auth.server_secret(call.settings),
            now=call.now,
        )
    except CloudError as error:
        raise Refused(error.code, error.message, error.status) from None


def page_token(ask: Ask, parts: tuple[object, ...], after: str) -> str:
    """An opaque token for the next page. `parts` name the list, so a token for another list is
    refused; it holds the last name read, not an offset, so a change between pages is safe."""
    digest = secret_store.digest(getattr(ask.caller, "network_prefix", None), *parts)
    return secret_store.seal_page(ask.server, PAGE_CLOUD, digest, {"after": after})


def page_after(ask: Ask, token: str, parts: tuple[object, ...]) -> str:
    digest = secret_store.digest(getattr(ask.caller, "network_prefix", None), *parts)
    try:
        position = secret_store.open_page(ask.server, token, PAGE_CLOUD, digest)
    except secret_store.PageError:
        raise Refused("InvalidNextTokenException", "The token is not valid.", 400) from None
    value = position.get("after", "")
    return value if isinstance(value, str) else ""


def items_after(items: list[Any], key: Any, after: str, limit: int) -> tuple[list[Any], str | None]:
    """A page of sorted items after the given key, and the token of the next page when there is
    one more."""
    rest = [item for item in items if key(item) > after]
    page = rest[:limit]
    more = len(rest) > limit
    return page, (key(page[-1]) if more and page else None)
