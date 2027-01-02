"""One interface for our own mail server and for Stalwart.

The DNS step and the owner's commands use only this interface, so the same steps work on either
server. `domain_key` only reads. `ensure_domain` and `create_account` write, and the caller commits.
Errors are BackendError with a plain sentence that never holds a key or a password.
"""

from dataclasses import dataclass
from typing import ClassVar, Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.mailserver import accounts, domains
from app.mailserver.settings_mail import MailserverSettings

# The same default as the selector of a new domain in tables_mail.py.
DEFAULT_SELECTOR = "mail"


class BackendError(Exception):
    """The backend refused, or cannot be reached. The text is safe to show."""


@dataclass(frozen=True)
class DomainKey:
    domain: str
    selector: str
    # The p= value of the DKIM record, or None while the domain has no key.
    public: str | None


class MailBackend(Protocol):
    name: ClassVar[str]

    async def domain_key(self, domain: str) -> DomainKey | None:
        """The key of a domain this server serves, or None when it does not serve it."""
        ...

    async def ensure_domain(self, domain: str) -> DomainKey:
        """Add the domain and its DKIM key when they are missing. An existing key is kept."""
        ...

    async def create_account(self, address: str, password: str) -> None: ...


@dataclass
class OwnBackend:
    """Our own server: its tables and its DKIM keys, through the session the caller gives."""

    name: ClassVar[str] = "own"
    session: AsyncSession
    settings: MailserverSettings

    async def domain_key(self, domain: str) -> DomainKey | None:
        row = await accounts.domain_row(self.session, domain)
        if row is None:
            return None
        return DomainKey(domain, row.dkim_selector, row.dkim_public)

    async def ensure_domain(self, domain: str) -> DomainKey:
        # Checked first: without the key secret the domain could be added with no DKIM key.
        secret = self.settings.key_secret
        if secret is None:
            raise BackendError(
                "MAILSERVER_KEY_SECRET is not set, so no DKIM key can be kept. Nothing was added."
            )
        row = await accounts.domain_row(self.session, domain)
        try:
            if row is None:
                row = await accounts.add_domain(self.session, domain)
            row = await domains.ensure_key(self.session, row, secret.get_secret_value())
        except (accounts.AccountError, domains.DomainError) as error:
            raise BackendError(str(error)) from None
        return DomainKey(domain, row.dkim_selector, row.dkim_public)

    async def create_account(self, address: str, password: str) -> None:
        try:
            await accounts.create_account(self.session, address, password, self.settings)
        except accounts.AccountError as error:
            raise BackendError(str(error)) from None
