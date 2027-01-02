"""`key add` for each kind of key: each prints its text, is listed with its cloud, and refuses an
option that kind does not take. An Azure --account key prints its own text, once."""

import os

import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.cloud import commands
from app.models import User

from .conftest import SECRET


@pytest.fixture
def environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    monkeypatch.setenv("CLOUD_SECRET", SECRET)


async def _add_user(email: str) -> None:
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with async_sessionmaker(engine)() as session:
            session.add(User(email=email))
            await session.commit()
    finally:
        await engine.dispose()


async def test_a_google_key_prints_its_file_and_is_listed_as_google(
    cloud: FastAPI, environment: None, capsys: pytest.CaptureFixture[str]
) -> None:
    await _add_user("owner@example.test")
    assert (
        await commands.main(
            [
                "key",
                "add",
                "--cloud",
                "google",
                "--queues",
                "q-",
                "--secrets",
                "s-",
                "--monitor",
                "m-",
                "--firestore",
                "db-",
                "--bigtable",
                "bt-",
                "--ai",
                "gemini",
                "--ai-user",
                "owner@example.test",
                "--sql",
                "sql-",
                "--identity",
                "i-",
                "--functions",
                "f-",
                "--cloudrun",
                "r-",
                "--vms",
                "v-",
                "--registry",
                "g-",
                "--network",
                "n-",
            ]
        )
        == 0
    )
    assert "private_key" in capsys.readouterr().out
    assert await commands.main(["key", "list"]) == 0
    assert "cloud=google" in capsys.readouterr().out


async def test_an_azure_key_oracle_key_and_the_mail_and_ai_keys_print_their_text(
    cloud: FastAPI, environment: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        await commands.main(
            [
                "key",
                "add",
                "--cloud",
                "azure",
                "--queues",
                "q-",
                "--secrets",
                "s-",
                "--monitor",
                "m-",
                "--sql",
                "sql-",
                "--functions",
                "f-",
                "--containers",
                "c-",
                "--vms",
                "v-",
                "--registry",
                "g-",
                "--network",
                "n-",
            ]
        )
        == 0
    )
    assert (
        await commands.main(
            [
                "key",
                "add",
                "--cloud",
                "oracle",
                "--queues",
                "q-",
                "--groups",
                "g-",
                "--secrets",
                "s-",
                "--monitor",
                "m-",
                "--mail",
                "ops@",
                "--ai",
                "gpt-",
                "--nosql",
                "nx-",
                "--sql",
                "sql-",
                "--identity",
                "i-",
                "--functions",
                "f-",
                "--containers",
                "c-",
                "--vms",
                "v-",
                "--registry",
                "g-",
                "--network",
                "n-",
            ]
        )
        == 0
    )
    assert await commands.main(["key", "add", "--cloud", "azure-mail", "--mail", "ops@"]) == 0
    assert await commands.main(["key", "add", "--cloud", "azure-ai", "--ai", "gpt-"]) == 0
    assert capsys.readouterr().out
    assert await commands.main(["key", "list"]) == 0
    listed = capsys.readouterr().out
    assert "cloud=azure" in listed
    assert "cloud=oracle" in listed


async def test_an_azure_account_prints_its_storage_key_once_and_its_table_switch(
    cloud: FastAPI, environment: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        await commands.main(
            ["key", "add", "--cloud", "azure", "--account", "acct", "--queues", "q-"]
        )
        == 0
    )
    assert "AZURE_STORAGE_KEY=" in capsys.readouterr().out
    # The account's key already exists, so Table Storage is switched on without a new key.
    assert (
        await commands.main(
            ["key", "add", "--cloud", "azure", "--account", "acct", "--tables", "t-"]
        )
        == 0
    )
    assert "Table Storage is on" in capsys.readouterr().out
    # A new account gets its key printed with the Table Storage switch.
    assert (
        await commands.main(
            ["key", "add", "--cloud", "azure", "--account", "acct2", "--tables", "t-"]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "AZURE_STORAGE_ACCOUNT=acct2" in out
    assert "AZURE_STORAGE_KEY=" in out


async def test_an_azure_account_prints_a_cosmos_key_with_its_account(
    cloud: FastAPI, environment: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        await commands.main(
            ["key", "add", "--cloud", "azure", "--account", "cosmosacct", "--cosmos", "db-"]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "AZURE_COSMOS_ACCOUNT=cosmosacct" in out
    assert "AZURE_COSMOS_KEY=" in out


async def test_an_account_name_taken_by_another_kind_of_key_is_refused_for_tables(
    cloud: FastAPI, environment: None
) -> None:
    assert await commands.main(["key", "add", "--id", "acct3", "--secret", "s3cret"]) == 0
    with pytest.raises(SystemExit, match="another kind of key"):
        await commands.main(
            ["key", "add", "--cloud", "azure", "--account", "acct3", "--tables", "t-"]
        )


async def test_a_cosmos_name_that_is_too_short_or_taken_is_refused(
    cloud: FastAPI, environment: None, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit, match="4 to 44 letters"):
        await commands.main(
            ["key", "add", "--cloud", "azure", "--account", "abc", "--cosmos", "c-"]
        )
    assert (
        await commands.main(
            ["key", "add", "--cloud", "azure", "--account", "cosmosacct", "--cosmos", "db-"]
        )
        == 0
    )
    with pytest.raises(SystemExit, match="already exists"):
        await commands.main(
            ["key", "add", "--cloud", "azure", "--account", "cosmosacct", "--cosmos", "db-"]
        )


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--cloud", "google", "--dynamodb", "t-"], "--dynamodb is not for google keys"),
        (["--tables", "t-"], "need --account"),
        (["--cosmos", "c-"], "need --account"),
        (["--ai-user", "nobody@example.test"], "No app user has that email"),
        (["--cloud", "google", "--account", "acct"], "for an Azure storage account"),
        (["--cloud", "azure", "--account", "AB"], "3 to 24 lower-case letters"),
        (["--cloud", "azure", "--account", "acct", "--sql", "s-"], "not for an Azure"),
        (["--cloud", "azure", "--account", "acct", "--identity", "i-"], "not for an Azure"),
        (["--cloud", "azure", "--account", "acct", "--vms", "v-"], "not for an Azure"),
        (
            ["--cloud", "azure", "--account", "acct", "--cosmos", "c-", "--functions", "f-"],
            "--functions",
        ),
        (["--cloud", "azure", "--account", "BAD!", "--cosmos", "c-"], "3 to 24 lower-case letters"),
        (["--cloud", "azure", "--account", "no", "--cosmos", "c-"], "3 to 24 lower-case letters"),
    ],
)
async def test_a_key_option_that_does_not_fit_its_kind_is_refused(
    cloud: FastAPI, environment: None, argv: list[str], message: str
) -> None:
    with pytest.raises(SystemExit, match=message):
        await commands.main(["key", "add", *argv])
