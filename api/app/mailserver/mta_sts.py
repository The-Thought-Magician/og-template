"""MTA-STS (RFC 8461): a domain asks senders to reach its mail servers only over verified TLS.

The sender reads `_mta-sts.<domain>` for the policy id, then the policy file from
`https://mta-sts.<domain>/.well-known/mta-sts.txt`. The policy is cached until its max_age runs out,
and a new id makes the cache stale at once. In `enforce` mode delivery needs a verified TLS
connection to an MX that matches the policy. In `testing` mode the sender delivers as usual.
A DNS error while reading the id raises `DnsError`, so the caller defers and does not fall back to
plain text. A failed policy fetch means no policy, as RFC 8461 section 3.3 says for a first fetch.
"""

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx

from app.mailserver.resolver import Lookup

MAX_POLICY_BYTES = 64 * 1024
MAX_AGE_CAP = 31_557_600
MODES = ("enforce", "testing", "none")
FETCH_TIMEOUT = 10.0

Fetch = Callable[[str], Awaitable[str]]


class PolicyError(ValueError):
    """The policy file is not valid."""


@dataclass(frozen=True)
class Policy:
    mode: str
    mx: tuple[str, ...]
    max_age: int


def parse_policy(text: str) -> Policy:
    """Read a policy file. It needs version STSv1, a mode and (unless the mode is none) an mx
    line."""
    if len(text.encode("utf-8")) > MAX_POLICY_BYTES:
        raise PolicyError("the policy file is too large")
    values: dict[str, list[str]] = {}
    for line in text.splitlines():
        key, sep, value = line.partition(":")
        if sep:
            values.setdefault(key.strip().lower(), []).append(value.strip())
    if values.get("version") != ["STSv1"]:
        raise PolicyError("the version is not STSv1")
    modes = values.get("mode", [])
    if len(modes) != 1 or modes[0].lower() not in MODES:
        raise PolicyError("the mode is missing or not known")
    mode = modes[0].lower()
    try:
        max_age = int(values.get("max_age", ["0"])[0])
    except ValueError as error:
        raise PolicyError("max_age is not a number") from error
    if not 0 <= max_age <= MAX_AGE_CAP:
        raise PolicyError("max_age is out of range")
    hosts = tuple(value.lower() for value in values.get("mx", []) if value)
    if mode != "none" and not hosts:
        raise PolicyError("the policy has no mx line")
    return Policy(mode, hosts, max_age)


def record_id(texts: list[str]) -> str | None:
    """The id from the `_mta-sts` TXT record. One record with v=STSv1 is needed; several is none."""
    found = [text for text in texts if text.lower().startswith("v=stsv1")]
    if len(found) != 1:
        return None
    for part in found[0].split(";"):
        key, _, value = part.strip().partition("=")
        if key == "id" and value:
            return value
    return None


def mx_allowed(policy: Policy, host: str) -> bool:
    """True when the MX host matches one of the policy's mx patterns. A `*.` pattern covers one
    label."""
    host = host.lower().rstrip(".")
    for pattern in policy.mx:
        if pattern.startswith("*."):
            suffix = pattern[1:]
            head = host[: -len(suffix)] if host.endswith(suffix) else ""
            if head and "." not in head:
                return True
        elif host == pattern:
            return True
    return False


async def http_get(url: str) -> str:
    """Fetch the policy file over HTTPS. Redirects are not followed, as RFC 8461 asks."""
    async with httpx.AsyncClient(timeout=FETCH_TIMEOUT, follow_redirects=False) as client:
        response = await client.get(url)
    if response.status_code != 200:
        raise PolicyError("the policy is not served with status 200")
    if not response.headers.get("content-type", "").lower().startswith("text/plain"):
        raise PolicyError("the policy is not text/plain")
    if len(response.content) > MAX_POLICY_BYTES:
        raise PolicyError("the policy file is too large")
    return response.text


class Sts:
    """Reads and caches policies. One instance is kept for the sending process."""

    def __init__(
        self, lookup: Lookup, fetch: Fetch = http_get, clock: Callable[[], float] = time.time
    ) -> None:
        self.lookup = lookup
        self.fetch = fetch
        self.clock = clock
        self._cache: dict[str, tuple[str, Policy, float]] = {}

    async def policy(self, domain: str) -> Policy | None:
        """The policy for the recipient domain, or None when it has none. Raises DnsError."""
        texts = await self.lookup.txt(f"_mta-sts.{domain.lower().rstrip('.')}")
        current = record_id(texts)
        if current is None:
            return None
        cached = self._cache.get(domain)
        now = self.clock()
        if cached and cached[0] == current and cached[2] > now:
            return cached[1]
        try:
            policy = parse_policy(
                await self.fetch(f"https://mta-sts.{domain}/.well-known/mta-sts.txt")
            )
        except (PolicyError, httpx.HTTPError, ValueError):
            return None
        if policy.mode == "none" or policy.max_age == 0:
            self._cache.pop(domain, None)
            return None
        self._cache[domain] = (current, policy, now + policy.max_age)
        return policy
