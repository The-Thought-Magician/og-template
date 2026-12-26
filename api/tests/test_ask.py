"""The owner's command that asks a model one question."""

import runpy
import sys
from collections.abc import AsyncIterator

import httpx
import pytest

from app import ask
from app.config import Settings
from app.platforms import PlatformError, load
from app.platforms.ai_text import Prompt, Reply, Tokens


class FakeWriter:
    def __init__(self, fails: bool = False) -> None:
        self.prompts: list[Prompt] = []
        self.fails = fails

    async def answer(self, prompt: Prompt) -> Reply:
        raise NotImplementedError

    async def stream(self, prompt: Prompt) -> AsyncIterator[str | Reply]:
        self.prompts.append(prompt)
        yield "Hello "
        if self.fails:
            raise PlatformError("Groq", 429, "rate_limit")
        yield "there"
        yield Reply("Hello there", Tokens(12, 3), "end")


@pytest.fixture(autouse=True)
def own_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """The developer's .env must not choose the provider."""
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://unused/test")
    monkeypatch.delenv("AI_TEXT_PROVIDER", raising=False)


@pytest.fixture
def writer(monkeypatch: pytest.MonkeyPatch) -> FakeWriter:
    found = FakeWriter()

    def connect(feature: str, name: str, http: httpx.AsyncClient, kind: type) -> FakeWriter:
        assert (feature, name) == ("ai_text", "groq")
        return found

    monkeypatch.setattr(ask, "connect", connect)
    return found


async def test_prints_the_answer_and_what_it_cost(
    writer: FakeWriter, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    assert await ask.run(["--provider", "groq", "What is up?"]) == 0
    shown = capsys.readouterr()
    assert shown.out == "Hello there\n"
    assert shown.err == "Stopped: end. Tokens: 12 in, 3 out.\n"
    assert writer.prompts[0].messages[0].content == "What is up?"
    assert "What is up?" not in caplog.text


async def test_the_provider_can_come_from_the_setting(
    writer: FakeWriter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AI_TEXT_PROVIDER", "groq")
    assert await ask.run(["What is up?"]) == 0


async def test_a_failure_shows_only_the_platform_and_its_code(
    writer: FakeWriter, capsys: pytest.CaptureFixture[str]
) -> None:
    writer.fails = True
    assert await ask.run(["--provider", "groq", "What is up?"]) == 1
    assert capsys.readouterr().err == "\nGroq failed: http_status=429 code=rate_limit\n"


async def test_a_platform_that_counts_nothing_says_so(
    writer: FakeWriter, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def stream(prompt: Prompt) -> AsyncIterator[str | Reply]:
        yield Reply("", None, "length")

    monkeypatch.setattr(writer, "stream", stream)
    assert await ask.run(["--provider", "groq", "What is up?"]) == 0
    assert capsys.readouterr().err == "Stopped: length. Tokens: not said.\n"


async def test_without_a_provider_the_feature_is_off(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert await ask.run(["What is up?"]) == 2
    assert "AI_TEXT_PROVIDER" in capsys.readouterr().err


@pytest.mark.parametrize(("name", "shown"), [("nope", "no ai_text platform"), ("groq", "GROQ_")])
async def test_a_platform_that_cannot_be_connected_is_named(
    name: str, shown: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for key in ("GROQ_API_KEY", "GROQ_MODEL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setitem(load("ai_text", "groq").Settings.model_config, "env_file", None)
    assert await ask.run(["--provider", name, "What is up?"]) == 2
    assert shown in capsys.readouterr().err


def test_it_runs_from_the_command_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.argv", ["python -m app.ask", "What is up?"])
    monkeypatch.delitem(sys.modules, "app.ask")
    with pytest.raises(SystemExit) as stopped:
        runpy.run_module("app.ask", run_name="__main__")
    assert stopped.value.code == 2
    assert "AI_TEXT_PROVIDER" in capsys.readouterr().err
