"""Domains, mailboxes, aliases, app passwords and sign-in, against the test database.

Each test makes its own domain, so the tests do not depend on each other. Each test says in its
name what must hold.
"""

import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.mailserver import accounts
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.tables_mail import MailAccount, MailAlias, MailAppPassword

NOW = datetime(2027, 1, 1, tzinfo=UTC)
PASSWORD = "correct horse battery"
OTHER_PASSWORD = "another long password"


def _settings(**changes: object) -> MailserverSettings:
    # model_validate reads the given values only, so no .env file or environment variable leaks in.
    values: dict[str, object] = {
        "hostname": "mail.example.com",
        "max_failed_logins": 2,
        "lockout_minutes": 15,
    }
    values.update(changes)
    return MailserverSettings.model_validate(values)


def _new_domain() -> str:
    return f"{secrets.token_hex(4)}.example"


async def _mailbox(app: FastAPI, domain: str | None = None) -> tuple[UUID, str]:
    domain = domain or _new_domain()
    async with app.state.sessions() as session:
        await accounts.add_domain(session, domain)
        account = await accounts.create_account(session, f"ann@{domain}", PASSWORD, _settings())
        await session.commit()
        return account.id, domain


async def _only_app_password(session: AsyncSession, account_id: UUID) -> MailAppPassword:
    """The one app password that this mailbox has in this test."""
    rows = await session.scalars(
        select(MailAppPassword).where(MailAppPassword.account_id == account_id)
    )
    return rows.one()


# ---- addresses and passwords, without a database ----


def test_an_address_is_split_and_its_domain_is_lower_case_ascii() -> None:
    assert accounts.parse_address("  Ann@EXAMPLE.com ") == accounts.Address("ann", "example.com")
    assert accounts.parse_address("ann@m\u00fcnchen.de").domain == "xn--mnchen-3ya.de"


@pytest.mark.parametrize(
    "text",
    [
        "ann.example.com",  # no @
        "@example.com",  # no name
        "ann@",  # no domain
        "a" * 65 + "@example.com",  # the name is too long
        "a" * 64 + "@" + ("b" * 60 + ".") * 4 + "com",  # the whole address is too long
    ],
)
def test_a_text_that_is_not_name_at_domain_is_refused(text: str) -> None:
    with pytest.raises(accounts.AccountError, match="not name@domain"):
        accounts.parse_address(text)


@pytest.mark.parametrize("text", ["an n@example.com", "an(n@example.com", "ann\t@example.com"])
def test_a_name_with_a_space_or_a_special_character_is_refused(text: str) -> None:
    with pytest.raises(accounts.AccountError, match="character that is not allowed"):
        accounts.parse_address(text)


@pytest.mark.parametrize("text", [".ann@example.com", "ann.@example.com", "an..n@example.com"])
def test_a_name_with_a_dot_at_an_edge_or_two_dots_in_a_row_is_refused(text: str) -> None:
    with pytest.raises(accounts.AccountError, match="dot in the wrong place"):
        accounts.parse_address(text)


def test_a_name_with_a_dot_inside_is_kept() -> None:
    assert accounts.parse_address("ann.lee@example.com").local == "ann.lee"


@pytest.mark.parametrize("domain", ["a" * 64 + ".com", "localhost", "-bad.example", "exa_mple.com"])
def test_a_domain_that_is_not_a_valid_name_is_refused(domain: str) -> None:
    with pytest.raises(accounts.AccountError, match="domain is not valid"):
        accounts.parse_address(f"ann@{domain}")


def test_a_password_needs_twelve_to_256_characters() -> None:
    accounts.check_password("x" * 12)
    with pytest.raises(accounts.AccountError, match="at least 12"):
        accounts.check_password("x" * 11)
    with pytest.raises(accounts.AccountError, match="too long"):
        accounts.check_password("x" * 257)


# ---- domains and mailboxes ----


async def test_a_domain_is_added_in_lower_case_and_only_once(app: FastAPI) -> None:
    name = _new_domain().upper()
    async with app.state.sessions() as session:
        row = await accounts.add_domain(session, name)
        assert row.name == name.lower()
        with pytest.raises(accounts.AccountError, match="already here"):
            await accounts.add_domain(session, name)
        await session.commit()


async def test_a_domain_that_another_request_adds_at_the_same_moment_is_refused(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    domain = _new_domain()
    await _mailbox(app, domain)

    async def not_yet_here(session: object, name: str) -> None:
        return None

    # The check passed, and then the insert meets the row that the other request wrote.
    monkeypatch.setattr(accounts, "domain_row", not_yet_here)
    async with app.state.sessions() as session:
        with pytest.raises(accounts.AccountError, match="already here"):
            await accounts.add_domain(session, domain)


async def test_a_domain_we_do_not_serve_or_have_switched_off_gives_no_mailbox(app: FastAPI) -> None:
    domain = _new_domain()
    async with app.state.sessions() as session:
        with pytest.raises(accounts.AccountError, match="does not take mail"):
            await accounts.create_account(session, f"ann@{domain}", PASSWORD, _settings())
        row = await accounts.add_domain(session, domain)
        row.enabled = False
        with pytest.raises(accounts.AccountError, match="does not take mail"):
            await accounts.create_account(session, f"ann@{domain}", PASSWORD, _settings())


async def test_an_address_in_use_as_a_mailbox_or_an_alias_cannot_be_made_again(
    app: FastAPI,
) -> None:
    _, domain = await _mailbox(app)
    async with app.state.sessions() as session:
        with pytest.raises(accounts.AccountError, match="already taken"):
            await accounts.create_account(session, f"ann@{domain}", PASSWORD, _settings())
        with pytest.raises(accounts.AccountError, match="already taken"):
            await accounts.create_alias(session, f"ann@{domain}", f"ann@{domain}")
        await accounts.create_alias(session, f"sales@{domain}", f"ann@{domain}")
        with pytest.raises(accounts.AccountError, match="already taken"):
            await accounts.create_account(session, f"sales@{domain}", PASSWORD, _settings())
        with pytest.raises(accounts.AccountError, match="already taken"):
            await accounts.create_alias(session, f"sales@{domain}", f"ann@{domain}")


async def test_a_mailbox_that_another_request_makes_at_the_same_moment_is_refused(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, domain = await _mailbox(app)

    async def not_yet_taken(session: object, address: object) -> None:
        return None

    monkeypatch.setattr(accounts, "account_for", not_yet_taken)
    async with app.state.sessions() as session:
        with pytest.raises(accounts.AccountError, match="already taken"):
            await accounts.create_account(session, f"ann@{domain}", PASSWORD, _settings())


async def test_set_password_replaces_the_old_one_and_refuses_a_short_one(app: FastAPI) -> None:
    account_id, domain = await _mailbox(app)
    settings = _settings()
    async with app.state.sessions() as session:
        account = await session.get(MailAccount, account_id)
        assert account is not None
        with pytest.raises(accounts.AccountError, match="at least 12"):
            await accounts.set_password(session, account, "short")
        await accounts.set_password(session, account, OTHER_PASSWORD)
        await session.commit()
    async with app.state.sessions() as session:
        assert (
            await accounts.authenticate(session, f"ann@{domain}", PASSWORD, NOW, settings) is None
        )
        assert await accounts.authenticate(session, f"ann@{domain}", OTHER_PASSWORD, NOW, settings)


# ---- aliases ----


async def test_an_alias_on_a_domain_we_do_not_serve_or_a_bad_target_is_refused(
    app: FastAPI,
) -> None:
    _, domain = await _mailbox(app)
    async with app.state.sessions() as session:
        with pytest.raises(accounts.AccountError, match="does not take mail"):
            await accounts.create_alias(session, f"sales@{_new_domain()}", f"ann@{domain}")
        with pytest.raises(accounts.AccountError, match="not name@domain"):
            await accounts.create_alias(session, f"sales@{domain}", "nonsense")


# ---- app passwords ----


async def test_an_app_password_signs_in_once_made_and_records_when_it_was_used(
    app: FastAPI,
) -> None:
    account_id, domain = await _mailbox(app)
    settings = _settings()
    async with app.state.sessions() as session:
        account = await session.get(MailAccount, account_id)
        assert account is not None
        secret = await accounts.create_app_password(session, account, "  Phone  ")
        row = await _only_app_password(session, account_id)
        assert row.label == "Phone" and row.last_used_at is None
        await session.commit()
    async with app.state.sessions() as session:
        signed = await accounts.authenticate(session, f"ann@{domain}", secret, NOW, settings)
        assert signed is not None and signed.id == account_id
        row = await session.get(MailAppPassword, row.id)
        assert row is not None and row.last_used_at == NOW
        await session.commit()


async def test_an_app_password_label_needs_one_to_sixty_four_characters(app: FastAPI) -> None:
    account_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        account = await session.get(MailAccount, account_id)
        assert account is not None
        for label in ("", "   ", "x" * 65):
            with pytest.raises(accounts.AccountError, match="1 to 64"):
                await accounts.create_app_password(session, account, label)


async def test_a_revoked_app_password_stops_signing_in_and_keeps_its_first_revoke_time(
    app: FastAPI,
) -> None:
    account_id, domain = await _mailbox(app)
    settings = _settings()
    async with app.state.sessions() as session:
        account = await session.get(MailAccount, account_id)
        assert account is not None
        secret = await accounts.create_app_password(session, account, "Laptop")
        app_id = (await _only_app_password(session, account_id)).id
        await session.commit()
    async with app.state.sessions() as session:
        account = await session.get(MailAccount, account_id)
        assert account is not None
        await accounts.revoke_app_password(session, account, str(app_id), NOW)
        await accounts.revoke_app_password(session, account, str(app_id), NOW + timedelta(days=1))
        row = await session.get(MailAppPassword, app_id)
        assert row is not None and row.revoked_at == NOW
        await session.commit()
    async with app.state.sessions() as session:
        assert await accounts.authenticate(session, f"ann@{domain}", secret, NOW, settings) is None


async def test_revoking_a_password_id_that_is_not_ours_or_not_a_uuid_is_refused(
    app: FastAPI,
) -> None:
    account_id, _ = await _mailbox(app)
    other_id, _ = await _mailbox(app)
    async with app.state.sessions() as session:
        other = await session.get(MailAccount, other_id)
        assert other is not None
        await accounts.create_app_password(session, other, "Theirs")
        theirs = (await _only_app_password(session, other_id)).id
        account = await session.get(MailAccount, account_id)
        assert account is not None
        for app_id in ("not-a-uuid", str(uuid4()), str(theirs)):
            with pytest.raises(accounts.AccountError, match="no app password"):
                await accounts.revoke_app_password(session, account, app_id, NOW)


# ---- sign-in ----


async def test_sign_in_with_the_right_password_gives_the_mailbox(app: FastAPI) -> None:
    account_id, domain = await _mailbox(app)
    async with app.state.sessions() as session:
        signed = await accounts.authenticate(session, f"Ann@{domain}", PASSWORD, NOW, _settings())
        assert signed is not None and signed.id == account_id


@pytest.mark.parametrize("username", ["nobody", "nobody@nowhere.example"])
async def test_sign_in_with_an_address_that_is_not_a_mailbox_is_refused(
    app: FastAPI, username: str
) -> None:
    await _mailbox(app)
    async with app.state.sessions() as session:
        assert await accounts.authenticate(session, username, PASSWORD, NOW, _settings()) is None


async def test_a_wrong_password_is_refused_while_app_passwords_exist(app: FastAPI) -> None:
    account_id, domain = await _mailbox(app)
    async with app.state.sessions() as session:
        account = await session.get(MailAccount, account_id)
        assert account is not None
        await accounts.create_app_password(session, account, "Phone")
        await accounts.create_app_password(session, account, "Laptop")
        await session.commit()
    async with app.state.sessions() as session:
        wrong = "not any of the passwords"
        assert (
            await accounts.authenticate(session, f"ann@{domain}", wrong, NOW, _settings()) is None
        )


async def test_sign_in_with_a_password_over_256_characters_is_refused(app: FastAPI) -> None:
    _, domain = await _mailbox(app)
    async with app.state.sessions() as session:
        too_long = PASSWORD + "x" * 250
        assert (
            await accounts.authenticate(session, f"ann@{domain}", too_long, NOW, _settings())
            is None
        )


async def test_sign_in_to_a_disabled_mailbox_is_refused_even_with_its_password(
    app: FastAPI,
) -> None:
    account_id, domain = await _mailbox(app)
    async with app.state.sessions() as session:
        account = await session.get(MailAccount, account_id)
        assert account is not None
        account.enabled = False
        await session.commit()
    async with app.state.sessions() as session:
        assert (
            await accounts.authenticate(session, f"ann@{domain}", PASSWORD, NOW, _settings())
            is None
        )


async def test_a_lock_after_wrong_passwords_ends_after_its_minutes(app: FastAPI) -> None:
    _, domain = await _mailbox(app)
    settings = _settings()
    for _ in range(2):
        async with app.state.sessions() as session:
            assert (
                await accounts.authenticate(session, f"ann@{domain}", "wrong one", NOW, settings)
                is None
            )
            await session.commit()
    later = NOW + timedelta(minutes=16)
    async with app.state.sessions() as session:
        assert (
            await accounts.authenticate(session, f"ann@{domain}", PASSWORD, NOW, settings) is None
        )
        assert await accounts.authenticate(session, f"ann@{domain}", PASSWORD, later, settings)


# ---- where mail goes ----


async def test_a_mailbox_address_resolves_to_the_mailbox_and_a_disabled_one_to_nothing(
    app: FastAPI,
) -> None:
    account_id, domain = await _mailbox(app)
    async with app.state.sessions() as session:
        local = await accounts.resolve(session, f"ann@{domain}")
        assert isinstance(local, accounts.Local) and local.account.id == account_id
        account = await session.get(MailAccount, account_id)
        assert account is not None
        account.enabled = False
        assert await accounts.resolve(session, f"ann@{domain}") is None


async def test_an_alias_to_a_disabled_mailbox_or_a_bad_target_goes_nowhere(app: FastAPI) -> None:
    account_id, domain = await _mailbox(app)
    async with app.state.sessions() as session:
        await accounts.create_alias(session, f"sales@{domain}", f"ann@{domain}")
        account = await session.get(MailAccount, account_id)
        assert account is not None
        account.enabled = False
        assert await accounts.resolve(session, f"sales@{domain}") is None
        domain_row = await accounts.domain_row(session, domain)
        assert domain_row is not None
        session.add(MailAlias(domain_id=domain_row.id, local_part="broken", target="nonsense"))
        await session.flush()
        assert await accounts.resolve(session, f"broken@{domain}") is None


async def test_an_address_that_is_not_valid_or_a_ghost_in_our_domain_gives_nothing(
    app: FastAPI,
) -> None:
    _, domain = await _mailbox(app)
    async with app.state.sessions() as session:
        assert await accounts.resolve(session, "nonsense") is None
        assert await accounts.resolve(session, f"nobody@{domain}") is None
        await accounts.create_alias(session, f"old@{domain}", f"ghost@{domain}")
        assert await accounts.resolve(session, f"old@{domain}") is None


async def test_an_alias_to_an_outside_address_is_a_forward(app: FastAPI) -> None:
    _, domain = await _mailbox(app)
    async with app.state.sessions() as session:
        await accounts.create_alias(session, f"out@{domain}", "Someone@Elsewhere.net")
        forward = await accounts.resolve(session, f"out@{domain}")
        assert isinstance(forward, accounts.Forward)
        assert forward.target == "someone@elsewhere.net"


# ---- who may send as an address ----


async def test_a_sender_may_use_its_own_address_or_an_alias_that_points_to_it(app: FastAPI) -> None:
    account_id, domain = await _mailbox(app)
    async with app.state.sessions() as session:
        account = await session.get(MailAccount, account_id)
        assert account is not None
        await accounts.create_alias(session, f"sales@{domain}", f"ann@{domain}")
        await accounts.create_alias(session, f"out@{domain}", "someone@elsewhere.net")
        assert await accounts.sender_allowed(session, account, f"ann@{domain}")
        assert await accounts.sender_allowed(session, account, f"sales@{domain}")


async def test_a_sender_may_not_use_another_address_an_outside_alias_or_a_bad_one(
    app: FastAPI,
) -> None:
    account_id, domain = await _mailbox(app)
    async with app.state.sessions() as session:
        account = await session.get(MailAccount, account_id)
        assert account is not None
        await accounts.create_alias(session, f"out@{domain}", "someone@elsewhere.net")
        domain_row = await accounts.domain_row(session, domain)
        assert domain_row is not None
        session.add(MailAlias(domain_id=domain_row.id, local_part="broken", target="nonsense"))
        await session.flush()
        for sender in (
            "nonsense",
            f"bob@{domain}",
            f"out@{domain}",
            f"broken@{domain}",
            f"ann@{_new_domain()}",
        ):
            assert not await accounts.sender_allowed(session, account, sender)
