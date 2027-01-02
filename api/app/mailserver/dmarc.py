"""DMARC (RFC 7489): a message passes when SPF or DKIM passes for a domain that matches From.

The policy comes from `_dmarc.<From domain>`, or from the organisational domain when that has
none. The organisational domain here is the last two labels. The public suffix list is not used,
so names under suffixes such as co.uk are aligned too loosely (not confirmed: how often this
matters for the owner's domains).
"""

import hashlib
from dataclasses import dataclass

from app.mailserver.dkim import parse_tags
from app.mailserver.resolver import DnsError, Lookup

POLICIES = ("none", "quarantine", "reject")


@dataclass(frozen=True)
class Policy:
    domain: str
    p: str
    sp: str
    adkim: str
    aspf: str
    pct: int
    rua: tuple[str, ...]
    ruf: tuple[str, ...]


@dataclass(frozen=True)
class Result:
    """result is pass, fail, none, permerror or temperror. disposition is what to do with the
    mail."""

    result: str
    disposition: str
    reason: str
    from_domain: str | None


class PolicyError(ValueError):
    """The DMARC record is present but not valid."""


def organizational(domain: str) -> str:
    """The last two labels of a domain. See the module note on the public suffix list."""
    labels = domain.lower().rstrip(".").split(".")
    return ".".join(labels[-2:])


def aligned(mode: str, identifier: str | None, from_domain: str) -> bool:
    """Strict alignment needs the same domain. Relaxed alignment needs the same organisation."""
    if not identifier:
        return False
    identifier = identifier.lower().rstrip(".")
    if mode == "s":
        return identifier == from_domain
    return organizational(identifier) == organizational(from_domain)


def parse(domain: str, record: str) -> Policy:
    """Read a DMARC record. The v=DMARC1 tag must come first, and p is required."""
    if not record.lower().startswith("v=dmarc1"):
        raise PolicyError("the record does not start with v=DMARC1")
    try:
        tags = parse_tags(record)
    except ValueError as error:
        raise PolicyError(str(error)) from error
    p = tags.get("p", "").lower()
    if p not in POLICIES:
        raise PolicyError("the policy p is missing or not known")
    sp = tags.get("sp", p).lower()
    if sp not in POLICIES:
        raise PolicyError("the policy sp is not known")
    adkim, aspf = tags.get("adkim", "r"), tags.get("aspf", "r")
    if adkim not in ("r", "s") or aspf not in ("r", "s"):
        raise PolicyError("adkim and aspf must be r or s")
    try:
        pct = int(tags.get("pct", "100"))
    except ValueError as error:
        raise PolicyError("pct is not a number") from error
    if not 0 <= pct <= 100:
        raise PolicyError("pct is out of range")

    def addresses(key: str) -> tuple[str, ...]:
        return tuple(part.strip() for part in tags.get(key, "").split(",") if part.strip())

    return Policy(domain, p, sp, adkim, aspf, pct, addresses("rua"), addresses("ruf"))


async def find(lookup: Lookup, from_domain: str) -> Policy | None:
    """The policy for the From domain, or for its organisational domain when that has none."""
    names = [from_domain]
    org = organizational(from_domain)
    if org != from_domain:
        names.append(org)
    for name in names:
        try:
            texts = await lookup.txt(f"_dmarc.{name}")
        except DnsError as error:
            raise _TempError(str(error)) from error
        records = [text for text in texts if text.lower().startswith("v=dmarc1")]
        if len(records) > 1:
            raise PolicyError("more than one DMARC record")
        if records:
            return parse(name, records[0])
    return None


class _TempError(Exception):
    pass


def sampled(seed: str, pct: int) -> bool:
    """Choose pct percent of messages, the same way each time for the same seed."""
    if pct >= 100:
        return True
    digest = hashlib.sha256(seed.encode("utf-8", "replace")).hexdigest()
    return int(digest[:8], 16) % 100 < pct


def _one_step_down(p: str) -> str:
    return {"reject": "quarantine", "quarantine": "none"}.get(p, "none")


async def evaluate(
    lookup: Lookup,
    from_domain: str | None,
    spf_status: str,
    spf_domain: str | None,
    dkim: list[tuple[str, str]],
    seed: str,
) -> Result:
    """The DMARC result. dkim is a list of (signing domain, status) pairs from DKIM checks."""
    if not from_domain:
        return Result("permerror", "none", "the From header is missing or repeated", None)
    try:
        policy = await find(lookup, from_domain)
    except _TempError as error:
        return Result("temperror", "none", str(error), from_domain)
    except PolicyError as error:
        return Result("permerror", "none", str(error), from_domain)
    if policy is None:
        return Result("none", "none", "no DMARC record", from_domain)

    spf_ok = spf_status == "pass" and aligned(policy.aspf, spf_domain, from_domain)
    dkim_ok = any(
        status == "pass" and aligned(policy.adkim, domain, from_domain) for domain, status in dkim
    )
    if spf_ok or dkim_ok:
        return Result("pass", "none", "aligned SPF or DKIM", from_domain)

    is_subdomain = from_domain != policy.domain
    disposition = policy.sp if is_subdomain else policy.p
    if disposition != "none" and not sampled(seed, policy.pct):
        disposition = _one_step_down(disposition)
    return Result("fail", disposition, "neither SPF nor DKIM is aligned", from_domain)
