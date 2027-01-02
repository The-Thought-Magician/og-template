"""Mail from other servers, for our own addresses (port 25). The SMTP dialogue is in smtpd.py.

Only addresses on domains this server serves are taken. A recipient elsewhere gets 554, so the
server is never an open relay. Greylisting runs at RCPT TO, and everything else runs after DATA:
the loop check, SPF, DKIM, DMARC, ARC, block lists and the spam score. Junk goes to the Junk
folder. A refused message gets 550. Storage of all recipients is one transaction, so a full
mailbox gives a temporary error and nothing is stored twice when the sender tries again.
An alias that points outside is a forward: the message is ARC-sealed with the alias domain's key
(when that domain has one) and queued to the outside address.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.mailserver import (
    accounts,
    arc,
    dkim,
    dmarc,
    domains,
    message,
    queue,
    sieve_run,
    sieve_store,
    spam,
    spf,
    storage,
)
from app.mailserver.resolver import Lookup
from app.mailserver.settings_mail import MailserverSettings

MAX_RECEIVED = 50
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Reply:
    code: int
    text: str


@dataclass(frozen=True)
class Envelope:
    ip: str
    helo: str
    sender: str
    recipients: tuple[str, ...]


@dataclass(frozen=True)
class Target:
    """Where one recipient's copy goes. `domain` is the domain of the address it was sent to."""

    resolved: accounts.Local | accounts.Forward
    domain: str
    # The address the message was sent to, which the Sieve script of a local recipient sees.
    address: str


def auth_results(
    hostname: str,
    envelope: Envelope,
    spf_result: spf.Result,
    dkim_outcomes: list[dkim.Outcome],
    dmarc_result: dmarc.Result,
    from_domain: str | None,
) -> str:
    """The text of an Authentication-Results field, after its name. ARC uses the same text.

    Every value that came from the mail (a DKIM domain, the sender, the From domain) is cleaned
    with message.word first. Otherwise a crafted value could add a word such as dmarc=pass.
    """
    dkim_text = "; ".join(
        f"dkim={outcome.status} header.d={message.word(outcome.domain or 'none')}"
        for outcome in dkim_outcomes
    )
    return (
        f"{message.word(hostname)}; spf={spf_result.status} "
        f"smtp.mailfrom={message.word(envelope.sender or '<>')}; "
        f"{dkim_text}; dmarc={dmarc_result.result} "
        f"header.from={message.word(from_domain or 'none')} "
        f"action={dmarc_result.disposition}"
    )


async def check_recipient(
    session: AsyncSession,
    settings: MailserverSettings,
    ip: str,
    sender: str,
    recipient: str,
    now: datetime,
) -> Reply | None:
    """Answer RCPT TO. Returns None when the address is accepted for now. Commits its own work."""
    try:
        domain = accounts.parse_address(recipient).domain
    except accounts.AccountError:
        return Reply(501, "5.1.3 the address is not valid")
    if not await accounts.served(session, domain):
        return Reply(
            554, "5.7.1 relaying is not allowed: this server takes mail only for its own addresses"
        )
    if await accounts.resolve(session, recipient) is None:
        return Reply(550, "5.1.1 no such user here")
    greylisted = await spam.greylisted(session, ip, sender, recipient, now, settings)
    await session.commit()
    if greylisted:
        return Reply(450, "4.7.1 greylisted, try again in a few minutes")
    return None


async def _seal_for_forward(
    session: AsyncSession,
    settings: MailserverSettings,
    raw: bytes,
    domain: str,
    authentication: str,
    chain: str,
    now: datetime,
) -> bytes:
    """ARC-seal a forwarded message with the key of the domain that forwards it.

    Without a key, or when the key cannot be read, the message goes on unsealed. That is logged by
    the caller as nothing more than a missing ARC set, so the next server can still judge it.
    """
    row = await accounts.domain_row(session, domain)
    if row is None or row.dkim_private is None:
        return raw
    secret = settings.key_secret.get_secret_value() if settings.key_secret else None
    try:
        selector, key = domains.signing_key(row, secret)
        return arc.seal(raw, domain, selector, key, authentication, chain, int(now.timestamp()))
    except (domains.DomainError, ValueError):
        return raw


def _chain(status: str) -> str:
    """The cv= value of the seal this server adds: none, pass or fail."""
    if status == "none":
        return "none"
    return "pass" if status == "pass" else "fail"


@dataclass
class Plan:
    """What one recipient gets. `copies` holds the folder and flags of each copy, `redirects` the
    addresses a script sends the message on to, and `reject` the text of a script's reject."""

    copies: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)
    redirects: list[str] = field(default_factory=list)
    reject: str | None = None


async def _folder_or_inbox(session: AsyncSession, account_id: UUID, name: str) -> str:
    """A folder the script names that does not exist gets the message in INBOX instead."""
    try:
        await storage.folder(session, account_id, name)
    except storage.StorageError:
        return "INBOX"
    return name


async def _plan(
    session: AsyncSession,
    target: Target,
    envelope: Envelope,
    stamped: bytes,
    folder: str,
) -> Plan:
    """Decide where a local copy goes, by the recipient's Sieve script. Without a script, or when
    the script cannot run, the copy goes where the checks put it: a broken script never loses
    mail."""
    if not isinstance(target.resolved, accounts.Local):
        return Plan([(folder, ())])
    script = await sieve_store.active_body(session, target.resolved.account.id)
    if script is None:
        return Plan([(folder, ())])
    try:
        outcome = sieve_run.evaluate(
            script, stamped, sieve_run.Envelope(envelope.sender, target.address)
        )
    except Exception as error:
        log.warning("sieve script skipped: %s", type(error).__name__)
        return Plan([(folder, ())])
    if outcome.reject is not None:
        return Plan(reject=outcome.reject)
    copies: dict[str, tuple[str, ...]] = {}
    for name, flags in outcome.stores:
        # Sieve's implicit keep is INBOX. A message the checks judged junk keeps the Junk folder.
        if name == "INBOX":
            name = folder
        name = await _folder_or_inbox(session, target.resolved.account.id, name)
        copies.setdefault(name, flags)
    return Plan(list(copies.items()), list(outcome.redirects))


async def _queue_copy(
    session: AsyncSession,
    settings: MailserverSettings,
    stamped: bytes,
    envelope: Envelope,
    target: Target,
    address: str,
    authentication: str,
    chain: str,
    now: datetime,
) -> None:
    """Queue one copy for an address outside this server, sealed the way a forward is."""
    sealed = await _seal_for_forward(
        session, settings, stamped, target.domain, authentication, chain, now
    )
    await queue.enqueue(
        session,
        account_id=None,
        sender=envelope.sender,
        recipients=[queue.Recipient(address)],
        raw=sealed,
        ret=None,
        envid=None,
        now=now,
    )


async def _store(
    session: AsyncSession,
    settings: MailserverSettings,
    stamped: bytes,
    envelope: Envelope,
    targets: list[Target],
    plans: list[Plan],
    authentication: str,
    chain: str,
    now: datetime,
) -> None:
    """Store or queue the copies of every target, all in the caller's transaction."""
    for target, plan in zip(targets, plans, strict=True):
        if not isinstance(target.resolved, accounts.Local):
            await _queue_copy(
                session,
                settings,
                stamped,
                envelope,
                target,
                target.resolved.target,
                authentication,
                chain,
                now,
            )
            continue
        for name, flags in plan.copies:
            await storage.append(session, target.resolved.account.id, name, stamped, flags, now)
        for address in plan.redirects:
            await _queue_copy(
                session, settings, stamped, envelope, target, address, authentication, chain, now
            )


async def accept_data(
    session: AsyncSession,
    settings: MailserverSettings,
    lookup: Lookup,
    envelope: Envelope,
    raw: bytes,
    now: datetime,
) -> Reply:
    """Run the checks on a whole message and store it. The caller commits the session."""
    if message.received_count(raw) > MAX_RECEIVED:
        return Reply(554, "5.4.6 the message has passed through too many servers")
    stamp = int(now.timestamp())
    spf_result = await spf.check(lookup, envelope.ip, envelope.helo, envelope.sender)
    spf_domain = (envelope.sender.rpartition("@")[2] or envelope.helo).lower()
    dkim_outcomes = await dkim.verify(raw, lookup, stamp)
    from_domain = message.from_domain(raw)
    seed = (message.values(raw, "Message-ID") or [envelope.sender])[0]
    dmarc_result = await dmarc.evaluate(
        lookup,
        from_domain,
        spf_result.status,
        spf_domain,
        [(outcome.domain or "", outcome.status) for outcome in dkim_outcomes],
        seed,
    )
    arc_outcome = await arc.verify(raw, lookup, stamp)
    evidence = spam.Evidence(
        ip=envelope.ip,
        helo=envelope.helo,
        sender=envelope.sender,
        recipient=envelope.recipients[0] if envelope.recipients else "",
        from_domain=from_domain,
        spf=spf_result.status,
        dkim=tuple(outcome.status for outcome in dkim_outcomes),
        dmarc_disposition=dmarc_result.disposition,
        arc=arc_outcome.status,
        raw=raw,
    )
    reason = await spam.blocked(session, evidence)
    if reason is not None:
        return Reply(550, f"5.7.1 refused: {reason}")
    verdict = spam.score(evidence, settings)
    if verdict.action == "reject":
        return Reply(550, "5.7.1 refused as spam: " + "; ".join(verdict.reasons))
    folder = "Junk" if verdict.action == "junk" else "INBOX"
    authentication = auth_results(
        settings.hostname, envelope, spf_result, dkim_outcomes, dmarc_result, from_domain
    )
    # The trace of this hop goes on top, after the checks, so that a mail loop through this server
    # adds one Received field each time and the count above stops it.
    traced = message.prepend(
        raw, message.received_line(settings.hostname, envelope.helo, envelope.ip, now)
    )
    stamped = message.prepend(traced, f"Authentication-Results: {authentication}\r\n".encode())
    targets: list[Target] = []
    seen: set[str] = set()
    for address in envelope.recipients:
        resolved = await accounts.resolve(session, address)
        if resolved is None:
            continue
        key = str(resolved.account.id) if isinstance(resolved, accounts.Local) else resolved.target
        if key in seen:
            continue
        seen.add(key)
        targets.append(Target(resolved, accounts.parse_address(address).domain, address))
    if not targets:
        return Reply(550, "5.1.1 no such user here")
    plans: list[Plan] = []
    for target in targets:
        plan = await _plan(session, target, envelope, stamped, folder)
        if plan.reject is not None:
            # The checks run after DATA, so a script's reject refuses the whole message.
            return Reply(550, f"5.7.1 {plan.reject}")
        plans.append(plan)
    try:
        await _store(
            session,
            settings,
            stamped,
            envelope,
            targets,
            plans,
            authentication,
            _chain(arc_outcome.status),
            now,
        )
    except storage.StorageError as error:
        await session.rollback()
        return Reply(452, f"4.2.2 {error}")
    return Reply(250, "2.0.0 accepted")
