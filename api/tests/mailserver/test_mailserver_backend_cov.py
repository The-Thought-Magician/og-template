"""The own mail backend against the test database: a domain this server does not serve has no key,
a new domain gets its DKIM key when it is ensured and keeps that key after, a domain that cannot be
added or keyed is refused with a plain BackendError, and an account with a bad address is refused
the same way. A key secret that is not a Fernet key is refused before any row is written."""

import secrets

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from pydantic import SecretStr

from app.mailserver import accounts
from app.mailserver.backend import BackendError, DomainKey, OwnBackend
from app.mailserver.settings_mail import MailserverSettings

PASSWORD = "correct horse battery"


def _settings(key_secret: str | None) -> MailserverSettings:
    return MailserverSettings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        hostname="mail.example.com",
        key_secret=None if key_secret is None else SecretStr(key_secret),
    )


def _domain() -> str:
    return f"{secrets.token_hex(4)}.example"


async def test_domain_this_server_does_not_serve_has_no_key(app: FastAPI) -> None:
    async with app.state.sessions() as session:
        own = OwnBackend(session=session, settings=_settings(None))
        assert await own.domain_key(_domain()) is None


async def test_new_domain_gets_a_key_that_is_read_back(app: FastAPI) -> None:
    domain = _domain()
    secret = Fernet.generate_key().decode("ascii")
    async with app.state.sessions() as session:
        own = OwnBackend(session=session, settings=_settings(secret))
        made = await own.ensure_domain(domain)
        await session.commit()
    assert made.domain == domain
    assert made.selector == "mail"
    assert made.public is not None and made.public.startswith("MIIB")
    async with app.state.sessions() as session:
        own = OwnBackend(session=session, settings=_settings(secret))
        read = await own.domain_key(domain)
    assert read == DomainKey(domain, "mail", made.public)


async def test_existing_key_is_kept_when_the_domain_is_ensured_again(app: FastAPI) -> None:
    domain = _domain()
    secret = Fernet.generate_key().decode("ascii")
    async with app.state.sessions() as session:
        first = await OwnBackend(session=session, settings=_settings(secret)).ensure_domain(domain)
        await session.commit()
    async with app.state.sessions() as session:
        again = await OwnBackend(session=session, settings=_settings(secret)).ensure_domain(domain)
        await session.commit()
    assert again.public == first.public


async def test_domain_that_cannot_be_added_is_a_backend_error(app: FastAPI) -> None:
    secret = Fernet.generate_key().decode("ascii")
    async with app.state.sessions() as session:
        own = OwnBackend(session=session, settings=_settings(secret))
        with pytest.raises(BackendError):
            await own.ensure_domain("not a domain")


async def test_secret_that_is_not_a_fernet_key_is_refused_and_nothing_is_added(
    app: FastAPI,
) -> None:
    domain = _domain()
    async with app.state.sessions() as session:
        own = OwnBackend(session=session, settings=_settings("not-a-fernet-key"))
        with pytest.raises(BackendError, match="not a valid Fernet key"):
            await own.ensure_domain(domain)
        await session.rollback()
    async with app.state.sessions() as session:
        assert await accounts.domain_row(session, domain) is None


async def test_account_with_a_bad_address_is_a_backend_error(app: FastAPI) -> None:
    async with app.state.sessions() as session:
        own = OwnBackend(session=session, settings=_settings(None))
        with pytest.raises(BackendError, match="not name@domain"):
            await own.create_account("no-at-sign", PASSWORD)
