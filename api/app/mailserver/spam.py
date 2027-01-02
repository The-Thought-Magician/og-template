"""Spam checks: block lists, greylisting, rate windows and a small score from the message's checks.

The score is a sum of plain rules, and each rule says its reason, so the owner can see why a
message went to Junk. A message at or above MAILSERVER_JUNK_SCORE goes to Junk, and one at or
above MAILSERVER_REJECT_SCORE is refused. The score is not a learned filter, and it is not a
replacement for a real spam service (not confirmed: how well these rules do on the owner's mail).

Greylisting and rate windows keep their counts in the database, so several workers agree. A race
between two first tries makes one of them defer, which is safe, because the sender tries again.
"""

import hashlib
import ipaddress
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Delete, and_, delete, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.mailserver import message
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.tables_mail import MailBlock, MailGreylist, MailRateWindow

MAX_LINKS = 20
MAX_RECEIVED = 50
LINK = re.compile(rb"https?://", re.IGNORECASE)
IP_LITERAL = re.compile(r"\[?[0-9a-fA-F:.]+\]?")


@dataclass(frozen=True)
class Evidence:
    """What the checks found about one message, from the SMTP dialogue and the message itself."""

    ip: str
    helo: str
    sender: str
    recipient: str
    from_domain: str | None
    spf: str
    dkim: tuple[str, ...]
    dmarc_disposition: str
    arc: str
    raw: bytes


@dataclass(frozen=True)
class Verdict:
    score: float
    reasons: tuple[str, ...]
    action: str


def content_rules(raw: bytes) -> list[tuple[float, str]]:
    """Rules that look only at the message text and its headers."""
    found: list[tuple[float, str]] = []
    _, body = message.split(raw)
    if not message.values(raw, "From"):
        found.append((5.0, "no From header"))
    if not message.values(raw, "Message-ID"):
        found.append((1.0, "no Message-ID header"))
    if not message.values(raw, "Date"):
        found.append((1.0, "no Date header"))
    subject = " ".join(message.values(raw, "Subject"))
    if not subject.strip():
        found.append((1.0, "empty subject"))
    letters = [ch for ch in subject if ch.isalpha()]
    if len(letters) >= 10 and all(ch.isupper() for ch in letters):
        found.append((1.5, "subject is all capitals"))
    if len(LINK.findall(body)) > MAX_LINKS:
        found.append((2.0, "many links in the body"))
    return found


def score(evidence: Evidence, settings: MailserverSettings) -> Verdict:
    """Add up the rules and choose accept, junk or reject."""
    found: list[tuple[float, str]] = []
    if evidence.spf == "fail":
        found.append((2.0, "SPF fails"))
    elif evidence.spf == "softfail":
        found.append((1.0, "SPF soft-fails"))
    if evidence.dmarc_disposition == "quarantine":
        found.append((3.0, "DMARC says quarantine"))
    elif evidence.dmarc_disposition == "reject":
        found.append((6.0, "DMARC says reject"))
    if evidence.dkim and all(status != "pass" for status in evidence.dkim):
        found.append((1.0, "no DKIM signature passes"))
    if evidence.arc == "fail":
        found.append((1.0, "ARC chain fails"))
    if not evidence.helo or "." not in evidence.helo or IP_LITERAL.fullmatch(evidence.helo):
        found.append((1.0, "HELO name is not a domain name"))
    found.extend(content_rules(evidence.raw))
    total = sum(weight for weight, _ in found)
    if total >= settings.reject_score:
        action = "reject"
    elif total >= settings.junk_score:
        action = "junk"
    else:
        action = "accept"
    return Verdict(total, tuple(reason for _, reason in found), action)


def _network(ip: str) -> str:
    """The network that greylisting treats as one sender: a /24 for IPv4, a /64 for IPv6."""
    address = ipaddress.ip_address(ip)
    prefix = 24 if address.version == 4 else 64
    return str(ipaddress.ip_network(f"{ip}/{prefix}", strict=False))


def greylist_key(ip: str, sender: str, recipient: str) -> str:
    text = f"{_network(ip)}|{sender.lower()}|{recipient.lower()}"
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


async def greylisted(
    session: AsyncSession,
    ip: str,
    sender: str,
    recipient: str,
    now: datetime,
    settings: MailserverSettings,
) -> bool:
    """True when this triplet must wait, so the caller answers 451. Needs the caller to commit."""
    if not settings.greylisting:
        return False
    key = greylist_key(ip, sender, recipient)
    await session.execute(
        insert(MailGreylist)
        .values(key=key, first_seen=now)
        .on_conflict_do_nothing(index_elements=["key"])
    )
    row = await session.scalar(
        select(MailGreylist).where(MailGreylist.key == key).with_for_update()
    )
    if row is None:
        return True
    if row.passed_at is not None:
        return False
    age = now - row.first_seen
    if age < timedelta(seconds=settings.greylist_seconds):
        return True
    if age > timedelta(hours=settings.greylist_expire_hours):
        row.first_seen = now
        return True
    row.passed_at = now
    await session.flush()
    return False


async def add_block(session: AsyncSession, kind: str, value: str, reason: str) -> None:
    """Block an ip, a domain or an address. The value is kept in lower case."""
    if kind not in ("ip", "domain", "address"):
        raise ValueError("the block kind is not known")
    await session.execute(
        insert(MailBlock)
        .values(kind=kind, value=value.lower(), reason=reason[:200])
        .on_conflict_do_nothing(index_elements=["kind", "value"])
    )
    await session.flush()


async def remove_block(session: AsyncSession, kind: str, value: str) -> None:
    await session.execute(
        delete(MailBlock).where(MailBlock.kind == kind, MailBlock.value == value.lower())
    )
    await session.flush()


async def blocked(session: AsyncSession, evidence: Evidence) -> str | None:
    """The reason a block matches this message, or None."""
    sender = evidence.sender.lower()
    wanted = [("ip", evidence.ip.lower()), ("address", sender)]
    if evidence.from_domain:
        wanted.append(("domain", evidence.from_domain))
    if sender and "@" in sender:
        wanted.append(("domain", sender.rsplit("@", 1)[1]))
    clause = or_(
        *(and_(MailBlock.kind == kind, MailBlock.value == value) for kind, value in wanted if value)
    )
    row = await session.scalar(select(MailBlock.reason).where(clause).limit(1))
    if row is None:
        return None
    return row or "blocked by the owner"


async def take(
    session: AsyncSession, key: str, limit: int, now: datetime, window: timedelta
) -> bool:
    """Count one event for this key in the current window. False when the window is full."""
    bucket = int(now.timestamp() // window.total_seconds())
    name = f"{key}:{bucket}"
    stmt = (
        insert(MailRateWindow)
        .values(key=name, count=1, expires_at=now + window * 2)
        .on_conflict_do_update(index_elements=["key"], set_={"count": MailRateWindow.count + 1})
        .returning(MailRateWindow.count)
    )
    count = await session.scalar(stmt)
    await session.flush()
    return int(count or 0) <= limit


# A passed triplet is kept this long, so that a sender who comes back is not greylisted again at
# once.
PASSED_KEEP_DAYS = 30


def greylist_prune_query(now: datetime, settings: MailserverSettings) -> Delete:
    """Delete the greylist rows that no longer matter. Anyone can add a row before signing in, so
    without this the table would only grow. An unpassed row expires with its window, and a passed
    one after PASSED_KEEP_DAYS."""
    return delete(MailGreylist).where(
        or_(
            and_(
                MailGreylist.passed_at.is_(None),
                MailGreylist.first_seen < now - timedelta(hours=settings.greylist_expire_hours),
            ),
            and_(
                MailGreylist.passed_at.is_not(None),
                MailGreylist.passed_at < now - timedelta(days=PASSED_KEEP_DAYS),
            ),
        )
    )


async def prune_greylist(
    session: AsyncSession, now: datetime, settings: MailserverSettings
) -> None:
    await session.execute(greylist_prune_query(now, settings))


async def prune(session: AsyncSession, now: datetime) -> None:
    """Remove rate windows that have passed their window. Run it now and then."""
    await session.execute(delete(MailRateWindow).where(MailRateWindow.expires_at < now))
