from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from app.config import Settings
from app.main import create_app
from tests.conftest import IsolatedSettings


def write_env_file(folder: Path) -> None:
    (folder / ".env").write_text(
        "DATABASE_URL=postgresql+psycopg://user:pass@127.0.0.1:1/none\n"
        "EMAIL_PROVIDER=\nEMAIL_FROM=\nPRO_PRICE=\nWEB_ORIGIN=\nRAZORPAY_KEY_ID=\n"
    )


async def test_an_env_file_with_blank_values_starts_the_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    write_env_file(tmp_path)
    settings = Settings(**{})
    assert settings.email_provider is None
    assert settings.pro_price is None
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        pass


def test_tables_need_a_form_key_when_they_are_on() -> None:
    url = "postgresql+psycopg://user:pass@127.0.0.1:1/none"
    on = {"_env_file": None, "database_url": url, "tables_enabled": True}
    with pytest.raises(ValidationError, match="FORM_KEY.*token_urlsafe"):
        Settings(**on)  # pyright: ignore[reportCallIssue]
    with pytest.raises(ValidationError, match="FORM_KEY"):
        Settings(**on, form_key=SecretStr(""))  # pyright: ignore[reportCallIssue]
    keyed = Settings(**on, form_key=SecretStr("a long random key"))  # pyright: ignore[reportCallIssue]
    assert keyed.form_key.get_secret_value() == "a long random key"
    off = IsolatedSettings(database_url=url)
    assert off.form_key.get_secret_value() == ""
    assert off.form_answers_a_day == 10


def test_automations_need_a_form_key_when_they_are_on() -> None:
    url = "postgresql+psycopg://user:pass@127.0.0.1:1/none"
    on = {"_env_file": None, "database_url": url, "automations_enabled": True}
    with pytest.raises(ValidationError, match="FORM_KEY.*AUTOMATIONS_ENABLED"):
        Settings(**on)  # pyright: ignore[reportCallIssue]
    on |= {"queue_provider": "sqs", "schedule_provider": "eventbridge"}
    keyed = Settings(**on, form_key=SecretStr("a long random key"))  # pyright: ignore[reportCallIssue]
    assert (keyed.automation_runs_a_day, keyed.automation_email) == (1000, False)
    assert (keyed.free_team_automation_emails, keyed.pro_team_automation_emails) == (20, 50)


@pytest.mark.parametrize("only", ["queue_provider", "schedule_provider"])
def test_automations_need_a_queue_and_a_schedule_when_they_are_on(only: str) -> None:
    url = "postgresql+psycopg://user:pass@127.0.0.1:1/none"
    on = {"_env_file": None, "database_url": url, "automations_enabled": True, only: "x"}
    with pytest.raises(ValidationError, match="QUEUE_PROVIDER and SCHEDULE_PROVIDER.*worker"):
        Settings(**on, form_key=SecretStr("a long random key"))  # pyright: ignore[reportCallIssue]


def test_claude_cli_needs_the_owner_email() -> None:
    url = "postgresql+psycopg://user:pass@127.0.0.1:1/none"
    values = {"_env_file": None, "database_url": url, "ai_text_provider": "claude_cli"}
    with pytest.raises(ValidationError, match="CLAUDE_CLI_OWNER_EMAIL"):
        Settings(**values)
    with pytest.raises(ValidationError, match="CLAUDE_CLI_OWNER_EMAIL"):
        Settings(**values, claude_cli_owner_email="   ")
    owned = Settings(**values, claude_cli_owner_email="owner@example.com")
    assert (owned.free_team_ai_requests, owned.pro_team_ai_requests) == (10, 200)
    other = IsolatedSettings(database_url=url, ai_text_provider="groq")
    assert other.claude_cli_owner_email is None
