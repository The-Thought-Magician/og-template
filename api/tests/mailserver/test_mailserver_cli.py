"""The mail server's command line, run through cli.run against the test database.

Each test runs one command and checks what it printed, its exit code and what the database holds
afterwards. Settings come from the test fixtures and from the values given here, never from a
.env file. Each test says in its name what must hold.
"""

import io
import sys
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from sqlalchemy import func, select

from app.config import Settings
from app.mailserver import accounts, cli
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.tables_mail import MailAccount

NOW = datetime(2027, 1, 1, tzinfo=UTC)
PASSWORD = "correct horse battery"
NEW_PASSWORD = "another long password"
SECRET = Fernet.generate_key().decode("ascii")


@pytest.fixture
def cli_database(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    """The command line reads the test database and the mail settings given here."""
    monkeypatch.setattr(cli, "Settings", lambda: settings)


def _use_mail_settings(monkeypatch: pytest.MonkeyPatch, **changes: object) -> None:
    # model_validate reads the given values only, so no .env file or environment variable leaks in.
    values: dict[str, object] = {"hostname": "mail.example.com", "key_secret": SECRET}
    values.update(changes)
    monkeypatch.setattr(
        cli, "MailserverSettings", lambda: MailserverSettings.model_validate(values)
    )


def _type_passwords(monkeypatch: pytest.MonkeyPatch, *answers: str) -> None:
    given = iter(answers)
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": next(given))


def _stdin(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))


async def _signs_in(app: FastAPI, username: str, password: str) -> bool:
    async with app.state.sessions() as session:
        found = await accounts.authenticate(
            session, username, password, NOW, MailserverSettings.model_validate({})
        )
        return found is not None


async def _add_domain(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, name: str = "example.com"
) -> None:
    _use_mail_settings(monkeypatch)
    assert await cli.run(["domain", "add", name]) == 0


async def _add_mailbox(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    address: str = "ann@example.com",
) -> None:
    await _add_domain(app, monkeypatch, address.split("@")[1])
    _stdin(monkeypatch, PASSWORD + "\n")
    assert await cli.run(["account", "add", address, "--password-stdin"]) == 0


# ---- the command line itself, without a database ----


def test_a_command_without_its_action_is_a_bad_command_line_and_exits_with_2() -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main(["domain"])
    assert raised.value.code == 2


def test_main_returns_the_code_that_the_command_run_returns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[str]] = []

    async def fake_run(argv: list[str]) -> int:
        seen.append(argv)
        return 5

    monkeypatch.setattr(cli, "run", fake_run)
    assert cli.main(["domain", "list"]) == 5
    assert seen == [["domain", "list"]]


# ---- domains ----


async def test_a_domain_is_refused_and_not_made_when_no_key_secret_is_set(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _use_mail_settings(monkeypatch, key_secret=None)
    assert await cli.run(["domain", "add", "example.com"]) == 1
    assert "set MAILSERVER_KEY_SECRET first" in capsys.readouterr().err
    async with app.state.sessions() as session:
        assert await accounts.domain_row(session, "example.com") is None


async def test_a_domain_added_with_a_key_secret_gets_its_dkim_key(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _use_mail_settings(monkeypatch)
    assert await cli.run(["domain", "add", "Example.COM"]) == 0
    assert capsys.readouterr().out == "added example.com; its DKIM key is made\n"
    async with app.state.sessions() as session:
        row = await accounts.domain_row(session, "example.com")
        assert row is not None
        assert row.dkim_public is not None
        assert row.dkim_private is not None


async def test_an_empty_server_lists_no_domains(
    app: FastAPI, cli_database: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert await cli.run(["domain", "list"]) == 0
    assert capsys.readouterr().out == ""


async def test_the_domain_list_says_which_domains_are_enabled_and_which_are_disabled(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _add_domain(app, monkeypatch, "beta.example")
    capsys.readouterr()  # the setup's own output is not the test's
    await _add_domain(app, monkeypatch, "alpha.example")
    capsys.readouterr()  # the setup's own output is not the test's
    capsys.readouterr()  # the setup's own output is not the test's
    assert await cli.run(["domain", "disable", "beta.example"]) == 0
    assert capsys.readouterr().out == "beta.example is disabled\n"
    assert await cli.run(["domain", "list"]) == 0
    assert capsys.readouterr().out == "alpha.example\tenabled\nbeta.example\tdisabled\n"
    assert await cli.run(["domain", "enable", "beta.example"]) == 0
    assert capsys.readouterr().out == "beta.example is enabled\n"


async def test_enabling_or_disabling_a_domain_that_is_not_here_is_refused(
    app: FastAPI, cli_database: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert await cli.run(["domain", "disable", "nobody.example"]) == 1
    assert "does not take mail for that domain" in capsys.readouterr().err


async def test_the_records_of_a_domain_are_printed_with_its_dkim_key(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _add_domain(app, monkeypatch)
    capsys.readouterr()  # the setup's own output is not the test's
    assert await cli.run(["domain", "records", "example.com"]) == 0
    out = capsys.readouterr().out
    assert "@ MX\t10 mail.example.com.\n" in out
    assert "@ TXT\tv=spf1 mx -all\n" in out
    assert "mail._domainkey TXT\tv=DKIM1; k=rsa; p=" in out


async def test_removing_a_domain_needs_yes_and_then_removes_its_mailboxes(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _add_mailbox(app, monkeypatch)
    capsys.readouterr()  # the setup's own output is not the test's
    assert await cli.run(["domain", "remove", "example.com"]) == 1
    assert "add --yes to remove the domain" in capsys.readouterr().err
    async with app.state.sessions() as session:
        assert await accounts.domain_row(session, "example.com") is not None
    assert await cli.run(["domain", "remove", "example.com", "--yes"]) == 0
    assert capsys.readouterr().out == "removed example.com\n"
    async with app.state.sessions() as session:
        assert await accounts.domain_row(session, "example.com") is None
        assert await session.scalar(select(func.count()).select_from(MailAccount)) == 0


# ---- mailboxes ----


async def test_a_mailbox_is_made_with_the_password_typed_on_standard_input(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _add_domain(app, monkeypatch)
    capsys.readouterr()  # the setup's own output is not the test's
    _stdin(monkeypatch, PASSWORD + "\r\n")
    assert await cli.run(["account", "add", "ann@example.com", "--password-stdin"]) == 0
    assert capsys.readouterr().out == "added ann@example.com; its folders are made\n"
    assert await _signs_in(app, "ann@example.com", PASSWORD)
    assert not await _signs_in(app, "ann@example.com", "a wrong password")


async def test_a_mailbox_is_made_when_the_password_is_typed_twice_the_same(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _add_domain(app, monkeypatch)
    capsys.readouterr()  # the setup's own output is not the test's
    _type_passwords(monkeypatch, PASSWORD, PASSWORD)
    assert await cli.run(["account", "add", "ann@example.com"]) == 0
    assert await _signs_in(app, "ann@example.com", PASSWORD)


async def test_a_mailbox_is_refused_when_the_two_typed_passwords_differ(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _add_domain(app, monkeypatch)
    capsys.readouterr()  # the setup's own output is not the test's
    _type_passwords(monkeypatch, PASSWORD, NEW_PASSWORD)
    assert await cli.run(["account", "add", "ann@example.com"]) == 1
    assert "the two passwords do not match" in capsys.readouterr().err
    async with app.state.sessions() as session:
        assert (
            await accounts.account_for(session, accounts.parse_address("ann@example.com")) is None
        )


async def test_a_mailbox_password_under_twelve_characters_is_refused(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _add_domain(app, monkeypatch)
    capsys.readouterr()  # the setup's own output is not the test's
    _stdin(monkeypatch, "short\n")
    assert await cli.run(["account", "add", "ann@example.com", "--password-stdin"]) == 1
    assert "at least 12 characters" in capsys.readouterr().err
    assert not await _signs_in(app, "ann@example.com", "short")


async def test_the_mailbox_list_shows_every_mailbox_or_only_the_given_domain(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _add_mailbox(app, monkeypatch, "ann@alpha.example")
    capsys.readouterr()  # the setup's own output is not the test's
    await _add_mailbox(app, monkeypatch, "bob@beta.example")
    capsys.readouterr()  # the setup's own output is not the test's
    assert await cli.run(["account", "list"]) == 0
    assert capsys.readouterr().out == ("ann@alpha.example\tenabled\nbob@beta.example\tenabled\n")
    assert await cli.run(["account", "list", "ALPHA.example"]) == 0
    assert capsys.readouterr().out == "ann@alpha.example\tenabled\n"


async def test_a_disabled_mailbox_cannot_sign_in_until_it_is_enabled(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _add_mailbox(app, monkeypatch)
    capsys.readouterr()  # the setup's own output is not the test's
    assert await cli.run(["account", "disable", "ann@example.com"]) == 0
    assert capsys.readouterr().out == "ann@example.com is disabled\n"
    assert not await _signs_in(app, "ann@example.com", PASSWORD)
    assert await cli.run(["account", "list", "example.com"]) == 0
    assert capsys.readouterr().out == "ann@example.com\tdisabled\n"
    assert await cli.run(["account", "enable", "ann@example.com"]) == 0
    assert capsys.readouterr().out == "ann@example.com is enabled\n"
    assert await _signs_in(app, "ann@example.com", PASSWORD)


async def test_the_password_of_a_mailbox_is_changed_from_standard_input(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _add_mailbox(app, monkeypatch)
    capsys.readouterr()  # the setup's own output is not the test's
    _stdin(monkeypatch, NEW_PASSWORD + "\n")
    assert await cli.run(["account", "password", "ann@example.com", "--password-stdin"]) == 0
    assert capsys.readouterr().out == "the password is changed\n"
    assert await _signs_in(app, "ann@example.com", NEW_PASSWORD)
    assert not await _signs_in(app, "ann@example.com", PASSWORD)


async def test_the_password_of_a_mailbox_that_is_not_here_is_refused(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _stdin(monkeypatch, NEW_PASSWORD + "\n")
    assert await cli.run(["account", "password", "nobody@example.com", "--password-stdin"]) == 1
    assert "there is no mailbox with that address" in capsys.readouterr().err


async def test_the_quota_of_a_mailbox_is_set_in_bytes(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _add_mailbox(app, monkeypatch)
    capsys.readouterr()  # the setup's own output is not the test's
    assert await cli.run(["account", "quota", "ann@example.com", "2G"]) == 0
    assert capsys.readouterr().out == (f"the quota of ann@example.com is {2 * 1024**3} bytes\n")
    async with app.state.sessions() as session:
        row = await accounts.account_for(session, accounts.parse_address("ann@example.com"))
        assert row is not None
        assert row.quota_bytes == 2 * 1024**3


async def test_a_quota_below_what_the_mailbox_already_holds_is_refused(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _add_mailbox(app, monkeypatch)
    capsys.readouterr()  # the setup's own output is not the test's
    async with app.state.sessions() as session, session.begin():
        row = await accounts.account_for(session, accounts.parse_address("ann@example.com"))
        assert row is not None
        row.used_bytes = 5000
    assert await cli.run(["account", "quota", "ann@example.com", "4K"]) == 1
    assert "the quota is below what the mailbox already holds" in capsys.readouterr().err
    async with app.state.sessions() as session:
        row = await accounts.account_for(session, accounts.parse_address("ann@example.com"))
        assert row is not None
        assert row.quota_bytes == 1_000_000_000


@pytest.mark.parametrize("size", ["0G", "lots", "2GB"])
async def test_a_quota_that_is_not_a_size_is_refused(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    size: str,
) -> None:
    await _add_mailbox(app, monkeypatch)
    capsys.readouterr()  # the setup's own output is not the test's
    assert await cli.run(["account", "quota", "ann@example.com", size]) == 1
    assert "the size is a number with an optional K, M, G or T" in capsys.readouterr().err


async def test_a_mailbox_is_removed_only_with_yes(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _add_mailbox(app, monkeypatch)
    capsys.readouterr()  # the setup's own output is not the test's
    assert await cli.run(["account", "remove", "ann@example.com"]) == 1
    assert "add --yes to remove the mailbox" in capsys.readouterr().err
    assert await _signs_in(app, "ann@example.com", PASSWORD)
    assert await cli.run(["account", "remove", "ann@example.com", "--yes"]) == 0
    assert capsys.readouterr().out == "removed ann@example.com\n"
    assert not await _signs_in(app, "ann@example.com", PASSWORD)


# ---- aliases ----


async def test_an_alias_passes_mail_on_to_its_target_and_is_listed_with_it(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _add_mailbox(app, monkeypatch)
    capsys.readouterr()  # the setup's own output is not the test's
    assert await cli.run(["alias", "add", "info@example.com", "ann@example.com"]) == 0
    assert capsys.readouterr().out == "info@example.com now passes mail to ann@example.com\n"
    assert await cli.run(["alias", "list", "example.com"]) == 0
    assert capsys.readouterr().out == "info@example.com\tann@example.com\n"


async def test_an_alias_that_is_not_here_is_refused_when_removed(
    app: FastAPI, cli_database: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert await cli.run(["alias", "remove", "nobody@example.com", "--yes"]) == 1
    assert "there is no alias with that address" in capsys.readouterr().err


async def test_an_alias_is_kept_when_its_removal_is_not_confirmed_with_yes(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _add_mailbox(app, monkeypatch)
    assert await cli.run(["alias", "add", "info@example.com", "ann@example.com"]) == 0
    capsys.readouterr()  # the setup's own output is not the test's
    assert await cli.run(["alias", "remove", "info@example.com"]) == 1
    assert "add --yes to remove the alias" in capsys.readouterr().err
    assert await cli.run(["alias", "list"]) == 0
    assert capsys.readouterr().out == "info@example.com\tann@example.com\n"


async def test_an_alias_is_removed_and_no_longer_listed(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _add_mailbox(app, monkeypatch)
    capsys.readouterr()  # the setup's own output is not the test's
    assert await cli.run(["alias", "add", "info@example.com", "ann@example.com"]) == 0
    assert await cli.run(["alias", "remove", "info@example.com", "--yes"]) == 0
    assert capsys.readouterr().out.endswith("removed the alias info@example.com\n")
    assert await cli.run(["alias", "list"]) == 0
    assert capsys.readouterr().out == ""


# ---- app passwords ----


async def test_an_app_password_is_printed_once_and_then_signs_in_the_app(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _add_mailbox(app, monkeypatch)
    capsys.readouterr()  # the setup's own output is not the test's
    assert await cli.run(["app-password", "add", "ann@example.com", "Phone mail"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "copy this app password now, it is not shown again:"
    secret = lines[1]
    assert await _signs_in(app, "ann@example.com", secret)
    assert not await _signs_in(app, "ann@example.com", PASSWORD + "x")


async def test_the_app_password_list_shows_each_label_and_whether_it_is_revoked(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _add_mailbox(app, monkeypatch)
    capsys.readouterr()  # the setup's own output is not the test's
    assert await cli.run(["app-password", "add", "ann@example.com", "Phone mail"]) == 0
    capsys.readouterr()
    assert await cli.run(["app-password", "list", "ann@example.com"]) == 0
    row = capsys.readouterr().out.splitlines()
    assert len(row) == 1
    app_id, label, state, last_used = row[0].split("\t")
    assert (label, state, last_used) == ("Phone mail", "active", "last used never")
    assert await cli.run(["app-password", "revoke", "ann@example.com", app_id]) == 1
    assert "add --yes to revoke the app password" in capsys.readouterr().err
    assert await cli.run(["app-password", "revoke", "ann@example.com", app_id, "--yes"]) == 0
    assert capsys.readouterr().out == "the app password is revoked\n"
    assert await cli.run(["app-password", "list", "ann@example.com"]) == 0
    assert capsys.readouterr().out.split("\t")[2] == "revoked"


async def test_an_app_password_that_is_not_this_mailboxs_cannot_be_revoked(
    app: FastAPI,
    cli_database: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _add_mailbox(app, monkeypatch)
    capsys.readouterr()  # the setup's own output is not the test's
    assert await cli.run(["app-password", "revoke", "ann@example.com", str(uuid4()), "--yes"]) == 1
    assert await cli.run(["app-password", "revoke", "ann@example.com", "not-an-id", "--yes"]) == 1
    assert capsys.readouterr().err.count("there is no app password with that id") == 2


async def test_app_passwords_of_a_mailbox_that_is_not_here_are_refused(
    app: FastAPI, cli_database: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert await cli.run(["app-password", "add", "nobody@example.com", "Phone"]) == 1
    assert "there is no mailbox with that address" in capsys.readouterr().err
