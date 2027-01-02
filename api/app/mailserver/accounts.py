"""Domains, mailboxes, aliases, app passwords and sign-in for our mail server.

Passwords use the same hash as the rest of the app (pwdlib, recommended). Sign-in always hashes
once, even for an unknown address, so the time taken does not show whether a mailbox exists.
Wrong passwords lock a mailbox for a while after MAILSERVER_MAX_FAILED_LOGINS tries. Local parts
are compared in lower case, which is stricter than RFC 5321 allows, so two mailboxes that differ
only in case cannot exist (a choice, not a confirmed fact about every client).
"""

import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from pwdlib import PasswordHash
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.mailserver import storage
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.tables_mail import MailAccount, MailAlias, MailAppPassword, MailDomain

passwords = PasswordHash.recommended()
UNKNOWN_HASH = passwords.hash(secrets.token_urlsafe())
MIN_PASSWORD = 12
MAX_PASSWORD = 256
MAX_LABEL = 64
DOMAIN = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+")
LOCAL_FORBIDDEN = set(' "(),:;<>[]\\\r\n\t\x00')


class AccountError(Exception):
    """A mailbox action is refused. The text is safe to show to the person."""


@dataclass(frozen=True)
class Address:
    local: str
    domain: str

    @property
    def text(self) -> str:
        return f"{self.local}@{self.domain}"


@dataclass(frozen=True)
class Local:
    account: MailAccount


@dataclass(frozen=True)
class Forward:
    target: str


def parse_address(text: str) -> Address:
    """Read name@domain. The domain becomes lower case ASCII (punycode), the local part lower
    case."""
    text = text.strip()
    local, sep, domain = text.rpartition("@")
    if not sep or not local or not domain or len(text) > 254 or len(local) > 64:
        raise AccountError("the address is not name@domain")
    if any(ch in LOCAL_FORBIDDEN or ord(ch) < 32 or ord(ch) == 127 for ch in local):
        raise AccountError("the address has a character that is not allowed")
    if local.startswith(".") or local.endswith(".") or ".." in local:
        raise AccountError("the address has a dot in the wrong place")
    try:
        ascii_domain = domain.encode("idna").decode("ascii").lower()
    except UnicodeError as error:
        raise AccountError("the domain is not valid") from error
    if not DOMAIN.fullmatch(ascii_domain):
        raise AccountError("the domain is not valid")
    return Address(local.lower(), ascii_domain)


def check_password(password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise AccountError(f"the password needs at least {MIN_PASSWORD} characters")
    if len(password) > MAX_PASSWORD:
        raise AccountError("the password is too long")


async def domain_row(session: AsyncSession, name: str) -> MailDomain | None:
    return await session.scalar(select(MailDomain).where(MailDomain.name == name.lower()))


async def served(session: AsyncSession, name: str) -> bool:
    """True when this server takes mail for the domain."""
    row = await domain_row(session, name)
    return row is not None and row.enabled


async def add_domain(session: AsyncSession, name: str) -> MailDomain:
    """Add a domain we take mail for. Its DKIM key is made later by domains.ensure_key."""
    address = parse_address(f"postmaster@{name}")
    if await domain_row(session, address.domain) is not None:
        raise AccountError("that domain is already here")
    row = MailDomain(name=address.domain)
    session.add(row)
    try:
        await session.flush()
    except IntegrityError as error:
        raise AccountError("that domain is already here") from error
    return row


async def account_for(session: AsyncSession, address: Address) -> MailAccount | None:
    row = await session.scalar(
        select(MailAccount)
        .join(MailDomain, MailDomain.id == MailAccount.domain_id)
        .where(MailDomain.name == address.domain, MailAccount.local_part == address.local)
    )
    return row


async def alias_for(session: AsyncSession, address: Address) -> MailAlias | None:
    return await session.scalar(
        select(MailAlias)
        .join(MailDomain, MailDomain.id == MailAlias.domain_id)
        .where(MailDomain.name == address.domain, MailAlias.local_part == address.local)
    )


async def create_account(
    session: AsyncSession, address_text: str, password: str, settings: MailserverSettings
) -> MailAccount:
    """Make a mailbox with its default folders. The domain must already be here."""
    address = parse_address(address_text)
    domain = await domain_row(session, address.domain)
    if domain is None or not domain.enabled:
        raise AccountError("this server does not take mail for that domain")
    if await account_for(session, address) is not None or await alias_for(session, address):
        raise AccountError("that address is already taken")
    check_password(password)
    account = MailAccount(
        domain_id=domain.id,
        local_part=address.local,
        password_hash=passwords.hash(password),
        quota_bytes=settings.account_quota_bytes,
    )
    session.add(account)
    try:
        await session.flush()
    except IntegrityError as error:
        raise AccountError("that address is already taken") from error
    await storage.ensure_folders(session, account)
    return account


async def set_password(session: AsyncSession, account: MailAccount, password: str) -> None:
    check_password(password)
    account.password_hash = passwords.hash(password)
    await session.flush()


async def create_alias(session: AsyncSession, address_text: str, target_text: str) -> MailAlias:
    """An address that passes mail on. The target may be a mailbox here or any other address."""
    address = parse_address(address_text)
    target = parse_address(target_text)
    domain = await domain_row(session, address.domain)
    if domain is None or not domain.enabled:
        raise AccountError("this server does not take mail for that domain")
    if await account_for(session, address) is not None or await alias_for(session, address):
        raise AccountError("that address is already taken")
    row = MailAlias(domain_id=domain.id, local_part=address.local, target=target.text)
    session.add(row)
    await session.flush()
    return row


async def create_app_password(session: AsyncSession, account: MailAccount, label: str) -> str:
    """Make a password for one app. It is shown once, and only its hash is kept."""
    clean = label.strip()
    if not clean or len(clean) > MAX_LABEL:
        raise AccountError("the app password needs a label of 1 to 64 characters")
    secret = secrets.token_urlsafe(18)
    session.add(
        MailAppPassword(account_id=account.id, label=clean, password_hash=passwords.hash(secret))
    )
    await session.flush()
    return secret


async def revoke_app_password(
    session: AsyncSession, account: MailAccount, app_id: str, now: datetime
) -> None:
    """Revoke one app password. The row stays, so the history of the mailbox is kept."""
    try:
        wanted = UUID(app_id)
    except ValueError as error:
        raise AccountError("there is no app password with that id") from error
    row = await session.scalar(
        select(MailAppPassword).where(
            MailAppPassword.account_id == account.id, MailAppPassword.id == wanted
        )
    )
    if row is None:
        raise AccountError("there is no app password with that id")
    if row.revoked_at is None:
        row.revoked_at = now
    await session.flush()


async def authenticate(
    session: AsyncSession,
    username: str,
    password: str,
    now: datetime,
    settings: MailserverSettings,
) -> MailAccount | None:
    """Sign in with the mailbox's password or one of its app passwords. Returns None when
    refused."""
    if len(password) > MAX_PASSWORD:
        passwords.verify(password[:MAX_PASSWORD], UNKNOWN_HASH)
        return None
    try:
        address = parse_address(username)
    except AccountError:
        passwords.verify(password, UNKNOWN_HASH)
        return None
    account = await session.scalar(
        select(MailAccount)
        .join(MailDomain, MailDomain.id == MailAccount.domain_id)
        .where(MailDomain.name == address.domain, MailAccount.local_part == address.local)
        .with_for_update()
    )
    if account is None or not account.enabled:
        passwords.verify(password, UNKNOWN_HASH)
        return None
    if account.locked_until is not None and account.locked_until > now:
        passwords.verify(password, UNKNOWN_HASH)
        return None
    matched = False
    if account.password_hash is not None and passwords.verify(password, account.password_hash):
        matched = True
    else:
        apps = await session.scalars(
            select(MailAppPassword).where(
                MailAppPassword.account_id == account.id, MailAppPassword.revoked_at.is_(None)
            )
        )
        for app in apps:
            if passwords.verify(password, app.password_hash):
                app.last_used_at = now
                matched = True
                break
    if matched:
        account.failed_logins = 0
        account.locked_until = None
        await session.flush()
        return account
    account.failed_logins += 1
    if account.failed_logins >= settings.max_failed_logins:
        account.locked_until = now + timedelta(minutes=settings.lockout_minutes)
        account.failed_logins = 0
    await session.flush()
    return None


async def resolve(session: AsyncSession, address_text: str) -> Local | Forward | None:
    """Where mail for this address goes: a mailbox here, an outside address, or nowhere.

    An alias is followed one step. An alias that points at another alias is not followed. An
    outside address is a forward. An address in a domain this server serves, with no mailbox,
    gives nothing: a forward there would come back to this server and loop.
    """
    try:
        address = parse_address(address_text)
    except AccountError:
        return None
    account = await account_for(session, address)
    if account is not None:
        return Local(account) if account.enabled else None
    alias = await alias_for(session, address)
    if alias is None:
        return None
    try:
        target = parse_address(alias.target)
    except AccountError:
        return None
    inner = await account_for(session, target)
    if inner is not None:
        return Local(inner) if inner.enabled else None
    if await served(session, target.domain):
        return None
    return Forward(target.text)


async def sender_allowed(session: AsyncSession, account: MailAccount, sender_text: str) -> bool:
    """True when the account may send as this address: its own, or an alias that points to it."""
    try:
        sender = parse_address(sender_text)
    except AccountError:
        return False
    own = await _domain_name(session, account.domain_id)
    if sender.domain == own and sender.local == account.local_part:
        return True
    alias = await alias_for(session, sender)
    if alias is None:
        return False
    try:
        target = parse_address(alias.target)
    except AccountError:
        return False
    return target.domain == own and target.local == account.local_part


async def _domain_name(session: AsyncSession, domain_id: object) -> str:
    name = await session.scalar(select(MailDomain.name).where(MailDomain.id == domain_id))
    return str(name or "")
