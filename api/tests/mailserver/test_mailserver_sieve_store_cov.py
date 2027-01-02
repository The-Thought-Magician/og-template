"""Sieve scripts kept in the database (app/mailserver/sieve_store.py): a name and a size are checked
before a write; a script that does not parse is refused; a script can be listed, read, replaced,
renamed, activated and deleted; an active script cannot be deleted; and a missing name, a taken new
name, and an empty name for activation each give their ManageSieve code. Each test opens its own
account on the test database, as the receiving tests do."""

import secrets
from uuid import UUID

import pytest
from fastapi import FastAPI

from app.mailserver import accounts, sieve_store
from app.mailserver.settings_mail import MailserverSettings

PASSWORD = "correct horse battery"
KEEP = 'redirect "copy@elsewhere.example";\n'
DISCARD = "discard;\n"
MAX = 100000


def _settings() -> MailserverSettings:
    return MailserverSettings.model_validate({"hostname": "mail.example.com", "greylisting": False})


async def _account(app: FastAPI) -> UUID:
    """A new domain with one account in it, committed, so the scripts have an owner."""
    domain = f"{secrets.token_hex(4)}.example"
    async with app.state.sessions() as session:
        await accounts.add_domain(session, domain)
        account = await accounts.create_account(session, f"ann@{domain}", PASSWORD, _settings())
        await session.commit()
        return account.id


def test_a_name_with_letters_digits_dot_dash_and_underscore_is_kept() -> None:
    sieve_store.check_name("main.v1-final_2")


@pytest.mark.parametrize("name", ["", "-leading", "has space", "a" * 129, "tab\tname"])
def test_a_name_outside_the_rule_is_refused(name: str) -> None:
    with pytest.raises(sieve_store.ScriptError, match="may use letters"):
        sieve_store.check_name(name)


def test_a_script_over_the_size_limit_is_refused_with_the_quota_code() -> None:
    with pytest.raises(sieve_store.ScriptError) as raised:
        sieve_store.check_size("x" * 11, 10)
    assert raised.value.code == "QUOTA/MAXSIZE"
    sieve_store.check_size("x" * 10, 10)


def test_a_script_that_does_not_parse_is_refused_with_the_parser_sentence() -> None:
    with pytest.raises(sieve_store.ScriptError) as raised:
        sieve_store.check_text("if true {", MAX)
    assert raised.value.code == ""
    assert str(raised.value) != ""


def test_a_script_error_keeps_its_code_and_defaults_to_none() -> None:
    assert sieve_store.ScriptError("plain").code == ""
    assert sieve_store.ScriptError("gone", "NONEXISTENT").code == "NONEXISTENT"


async def test_a_put_script_is_listed_and_read_back(app: FastAPI) -> None:
    account = await _account(app)
    async with app.state.sessions() as session:
        await sieve_store.put_script(session, account, "main", KEEP, MAX)
        await session.commit()
    async with app.state.sessions() as session:
        assert await sieve_store.list_scripts(session, account) == [("main", False)]
        assert await sieve_store.get_script(session, account, "main") == KEEP


async def test_a_put_script_under_a_used_name_replaces_the_text(app: FastAPI) -> None:
    account = await _account(app)
    async with app.state.sessions() as session:
        await sieve_store.put_script(session, account, "main", KEEP, MAX)
        await sieve_store.put_script(session, account, "main", DISCARD, MAX)
        await session.commit()
    async with app.state.sessions() as session:
        assert await sieve_store.get_script(session, account, "main") == DISCARD
        assert await sieve_store.list_scripts(session, account) == [("main", False)]


async def test_a_script_that_does_not_parse_is_not_kept(app: FastAPI) -> None:
    account = await _account(app)
    async with app.state.sessions() as session:
        with pytest.raises(sieve_store.ScriptError):
            await sieve_store.put_script(session, account, "broken", "if true {", MAX)
        await session.rollback()
    async with app.state.sessions() as session:
        assert await sieve_store.list_scripts(session, account) == []


async def test_a_missing_script_cannot_be_read(app: FastAPI) -> None:
    account = await _account(app)
    async with app.state.sessions() as session:
        with pytest.raises(sieve_store.ScriptError) as raised:
            await sieve_store.get_script(session, account, "nope")
    assert raised.value.code == "NONEXISTENT"


async def test_the_active_script_cannot_be_deleted_and_an_inactive_one_can(app: FastAPI) -> None:
    account = await _account(app)
    async with app.state.sessions() as session:
        await sieve_store.put_script(session, account, "main", KEEP, MAX)
        await sieve_store.put_script(session, account, "spare", DISCARD, MAX)
        await sieve_store.set_active(session, account, "main")
        await session.commit()
    async with app.state.sessions() as session:
        with pytest.raises(sieve_store.ScriptError) as active:
            await sieve_store.delete_script(session, account, "main")
        assert active.value.code == "ACTIVE"
        await sieve_store.delete_script(session, account, "spare")
        await session.commit()
    async with app.state.sessions() as session:
        assert await sieve_store.list_scripts(session, account) == [("main", True)]


async def test_deleting_a_missing_script_says_so(app: FastAPI) -> None:
    account = await _account(app)
    async with app.state.sessions() as session:
        with pytest.raises(sieve_store.ScriptError) as raised:
            await sieve_store.delete_script(session, account, "nope")
    assert raised.value.code == "NONEXISTENT"


async def test_a_rename_keeps_the_text_and_the_active_flag(app: FastAPI) -> None:
    account = await _account(app)
    async with app.state.sessions() as session:
        await sieve_store.put_script(session, account, "main", KEEP, MAX)
        await sieve_store.set_active(session, account, "main")
        await sieve_store.rename_script(session, account, "main", "primary")
        await session.commit()
    async with app.state.sessions() as session:
        assert await sieve_store.list_scripts(session, account) == [("primary", True)]
        assert await sieve_store.get_script(session, account, "primary") == KEEP


async def test_a_rename_is_refused_for_a_missing_script_or_a_taken_new_name(app: FastAPI) -> None:
    account = await _account(app)
    async with app.state.sessions() as session:
        await sieve_store.put_script(session, account, "main", KEEP, MAX)
        await sieve_store.put_script(session, account, "spare", DISCARD, MAX)
        with pytest.raises(sieve_store.ScriptError) as missing:
            await sieve_store.rename_script(session, account, "nope", "new")
        assert missing.value.code == "NONEXISTENT"
        with pytest.raises(sieve_store.ScriptError) as taken:
            await sieve_store.rename_script(session, account, "main", "spare")
        assert taken.value.code == "ALREADYEXISTS"


async def test_a_rename_to_a_name_outside_the_rule_is_refused(app: FastAPI) -> None:
    account = await _account(app)
    async with app.state.sessions() as session:
        await sieve_store.put_script(session, account, "main", KEEP, MAX)
        with pytest.raises(sieve_store.ScriptError, match="may use letters"):
            await sieve_store.rename_script(session, account, "main", "bad name")


async def test_activating_one_script_makes_the_others_inactive(app: FastAPI) -> None:
    account = await _account(app)
    async with app.state.sessions() as session:
        await sieve_store.put_script(session, account, "main", KEEP, MAX)
        await sieve_store.put_script(session, account, "spare", DISCARD, MAX)
        await sieve_store.set_active(session, account, "main")
        await sieve_store.set_active(session, account, "spare")
        await session.commit()
    async with app.state.sessions() as session:
        assert await sieve_store.list_scripts(session, account) == [
            ("main", False),
            ("spare", True),
        ]
        assert await sieve_store.active_body(session, account) == DISCARD


async def test_an_empty_name_makes_no_script_active(app: FastAPI) -> None:
    account = await _account(app)
    async with app.state.sessions() as session:
        await sieve_store.put_script(session, account, "main", KEEP, MAX)
        await sieve_store.set_active(session, account, "main")
        await sieve_store.set_active(session, account, "")
        await session.commit()
    async with app.state.sessions() as session:
        assert await sieve_store.list_scripts(session, account) == [("main", False)]
        assert await sieve_store.active_body(session, account) is None


async def test_activating_a_missing_script_says_so(app: FastAPI) -> None:
    account = await _account(app)
    async with app.state.sessions() as session:
        with pytest.raises(sieve_store.ScriptError) as raised:
            await sieve_store.set_active(session, account, "nope")
    assert raised.value.code == "NONEXISTENT"
