"""Which addresses the assistant's browser may visit, which names may be added, and which fields
it never reads. Everything here is a plain check, except `public_host`, which asks the resolver."""

import asyncio
import re
import socket
import unicodedata
from collections.abc import Iterable
from urllib.parse import unquote, urlsplit

from app.automations.web import public

NOT_A_SITE = "Give a public site name, such as example.com."
NOT_PUBLIC = "That address is not a public one, so the browser did not go there."
# Words that may make a page change something. A plain substring check, so it errs on the side
# of asking the owner.
CHANGES = (
    "delete", "remove", "cancel", "pay", "buy", "order", "confirm", "unsubscribe", "accept",
    "approve", "log out", "sign out", "submit", "send", "transfer", "purchase", "checkout",
    "revoke", "deactivate", "refund", "erase", "wipe", "destroy", "withdraw",
)  # fmt: skip
# Words that mark a field as secret, in its autocomplete, name, label or placeholder.
SECRET = re.compile(
    r"passw|passcode|one.?time|\botp\b|card.?number|cc-number|security.?code|cc-csc|"
    r"\bcvc\b|\bcvv\b|\bpin\b|\bpwd\b|verification.?code",
    re.IGNORECASE,
)
NAME = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")


def allowed(url: str, sites: Iterable[str]) -> bool:
    """True only for https on port 443 with no user name, to a name that is one of the sites or
    under one. Names without a dot and IP addresses are never allowed."""
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        return False
    host = parts.hostname or ""
    if parts.scheme != "https" or port not in (None, 443):
        return False
    if parts.username is not None or parts.password is not None:
        return False
    # The name must be the one the browser will use. A backslash, a %-escape or a non-ASCII
    # letter can read as another name to the browser, so those are refused here.
    if not parts.netloc.isascii() or not NAME.fullmatch(host):
        return False
    return any(host == site or host.endswith(f".{site}") for site in sites)


def site_host(address: str) -> str:
    """The host name of an address or a bare name, in lower case without "www.". ValueError
    with the sentence to show when it is not a name that can be on the list."""
    text = address.strip()
    try:
        parts = urlsplit(text if "://" in text else f"https://{text}")
        host = (parts.hostname or "").removeprefix("www.")
    except ValueError:
        raise ValueError(NOT_A_SITE) from None
    if len(host) > 253 or not NAME.fullmatch(host):
        raise ValueError(NOT_A_SITE)
    return host


def masked(kind: str, *words: str) -> bool:
    """True for a password box, and for a field whose words say it holds a secret. Its value is
    then never read, shown or typed by the assistant."""
    return kind.lower() == "password" or bool(SECRET.search(" ".join(words)))


def changes(*texts: str) -> bool:
    """True when a name or an address may make a page change something. Escapes are undone and
    letters are folded, and spaces, dashes and other marks are dropped, so that "log-out",
    "de%6cete" and full-width letters are still seen. A letter that is not ASCII after that
    may be a look-alike, so it counts as a change."""
    plain = " ".join(texts)
    # Each round shortens the text when it undoes an escape, so this stops.
    while (again := unquote(plain)) != plain:
        plain = again
    folded = unicodedata.normalize("NFKC", plain).lower()
    if not folded.isascii():
        return True
    letters = re.sub(r"[^a-z]", "", folded)
    return any(word.replace(" ", "") in letters for word in CHANGES)


async def public_host(host: str) -> bool:
    """True only when every address the name resolves to is on the public internet."""
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        return False
    return bool(found) and all(public(str(info[4][0])) for info in found)
