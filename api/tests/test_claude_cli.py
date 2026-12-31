"""Claude Code's `claude -p` platform. Each test stands in for the program, so nothing is run."""

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.platforms import PlatformError
from app.platforms.ai_text import Message, Prompt, Reply, Tokens, claude_cli
from app.platforms.ai_text.claude_cli import ClaudeCli

PROMPT = Prompt(
    system="Secret system",
    messages=[Message("user", "Secret question"), Message("assistant", "Secret reply")],
    max_tokens=64,
)
ARGUMENTS = [
    "claude",
    "-p",
    "--tools",
    "",
    "--strict-mcp-config",
    "--no-session-persistence",
    "--safe-mode",
    "--output-format",
    "json",
    "--model",
    "claude-haiku-5-5",
    "--system-prompt-file",
]


def answer_json(**fields: object) -> bytes:
    found: dict[str, object] = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": "Hello",
        "usage": {"input_tokens": 3, "output_tokens": 2},
    }
    return json.dumps(found | fields).encode()


class Program:
    """A stand-in for the process. It records what it was given and answers as it is told."""

    def __init__(self, output: bytes = b"", code: int = 0, hang: bool = False) -> None:
        self.pid = 4321
        self.returncode: int | None = None
        self.output = output
        self.code = code
        self.hang = hang
        self.stdin: bytes | None = None

    async def communicate(self, data: bytes | None = None) -> tuple[bytes, bytes | None]:
        self.stdin = data
        if self.hang:
            await asyncio.Event().wait()
        self.returncode = self.code
        return self.output, None

    async def wait(self) -> int:
        return self.returncode or 0


class Held(Program):
    """Counts how many run at once, and waits for the gate before it answers."""

    def __init__(self, counts: dict[str, int], gate: asyncio.Event) -> None:
        super().__init__(answer_json())
        self.counts = counts
        self.gate = gate

    async def communicate(self, data: bytes | None = None) -> tuple[bytes, bytes | None]:
        self.counts["running"] += 1
        self.counts["most"] = max(self.counts["most"], self.counts["running"])
        await self.gate.wait()
        self.counts["running"] -= 1
        return await super().communicate(data)


def look(args: tuple[str, ...], kwargs: dict[str, object]) -> dict[str, Any]:
    """What a start was given, and what its folders held at that moment."""
    folder = Path(str(kwargs["cwd"]))
    return {
        "args": args,
        "kwargs": kwargs,
        "work_is_empty": list(folder.iterdir()) == [],
        "system": Path(args[-1]).read_text(encoding="utf-8"),
    }


def exists(path: object) -> bool:
    return Path(str(path)).exists()


def spawn_with(
    monkeypatch: pytest.MonkeyPatch, *programs: Program | BaseException
) -> list[dict[str, Any]]:
    """Each start gets the next program. Each start is recorded with what the folder held then."""
    started: list[dict[str, Any]] = []
    waiting = iter(programs)

    async def create(*args: str, **kwargs: object) -> Program:
        started.append(look(args, kwargs))
        found = next(waiting)
        if isinstance(found, BaseException):
            raise found
        return found

    monkeypatch.setattr(claude_cli.asyncio, "create_subprocess_exec", create)
    return started


def killed(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    stopped: list[int] = []

    def kill(pid: int, signal_number: int) -> None:
        stopped.append(pid)

    monkeypatch.setattr(claude_cli.os, "killpg", kill)
    return stopped


async def answer(program: Program | BaseException, monkeypatch: pytest.MonkeyPatch) -> Reply:
    spawn_with(monkeypatch, program)
    return await ClaudeCli("claude-haiku-5-5").answer(PROMPT)


async def test_the_answer_is_the_result_with_its_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    assert await answer(Program(answer_json()), monkeypatch) == Reply("Hello", Tokens(3, 2), "end")


async def test_tokens_are_none_when_the_program_does_not_say(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reply = await answer(Program(answer_json(usage=None)), monkeypatch)
    assert reply == Reply("Hello", None, "end")


async def test_a_subtype_other_than_success_is_another_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reply = await answer(Program(answer_json(subtype="error_max_turns")), monkeypatch)
    assert reply.stop == "other"


async def test_an_api_error_is_a_platform_error_that_holds_no_text(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with pytest.raises(PlatformError) as caught:
        await answer(Program(answer_json(is_error=True, result="Secret reply")), monkeypatch)
    assert (caught.value.platform, caught.value.code) == ("Claude Code", "is_error")
    assert "Secret" not in str(caught.value) and "Secret" not in caplog.text


async def test_an_answer_that_cannot_be_read_is_a_platform_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(PlatformError) as caught:
        await answer(Program(b"<html>not json</html>"), monkeypatch)
    assert caught.value.code == "unexpected_answer"


async def test_a_program_that_exits_with_an_error_is_a_platform_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(PlatformError) as caught:
        await answer(Program(b"Secret reply", code=1), monkeypatch)
    assert caught.value.code == "exit_1"


async def test_a_program_that_runs_too_long_is_stopped_as_a_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(claude_cli, "TIMEOUT_SECONDS", 0.01)
    stopped = killed(monkeypatch)
    with pytest.raises(PlatformError) as caught:
        await answer(Program(hang=True), monkeypatch)
    assert caught.value.code == "timeout"
    assert stopped == [4321]


async def test_a_group_that_is_already_gone_is_not_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(claude_cli, "TIMEOUT_SECONDS", 0.01)

    def gone(pid: int, signal_number: int) -> None:
        raise ProcessLookupError

    monkeypatch.setattr(claude_cli.os, "killpg", gone)
    with pytest.raises(PlatformError) as caught:
        await answer(Program(hang=True), monkeypatch)
    assert caught.value.code == "timeout"


async def test_a_missing_program_is_a_platform_error(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(PlatformError) as caught:
        await answer(FileNotFoundError("claude"), monkeypatch)
    assert caught.value.code == "not_installed"


async def test_the_program_gets_the_prompt_on_standard_input_and_no_secret_argument(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TEST_APP_SECRET", "Secret key")
    program = Program(answer_json())
    started = spawn_with(monkeypatch, program)
    await ClaudeCli("claude-haiku-5-5").answer(PROMPT)
    [start] = started
    arguments = list(start["args"])
    assert arguments[:-1] == ARGUMENTS
    assert arguments[-1].endswith("system.txt")
    assert start["system"] == "Secret system"
    assert start["work_is_empty"] is True
    assert program.stdin == b"User: Secret question\n\nAssistant: Secret reply"
    assert not any("Secret" in argument for argument in arguments)


async def test_the_program_gets_only_three_settings_and_starts_its_own_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TEST_APP_SECRET", "Secret key")
    started = spawn_with(monkeypatch, Program(answer_json()))
    await ClaudeCli("claude-haiku-5-5").answer(PROMPT)
    [start] = started
    assert set(start["kwargs"]["env"]) <= {"PATH", "HOME", "LANG"}
    assert "TEST_APP_SECRET" not in start["kwargs"]["env"]
    assert start["kwargs"]["start_new_session"] is True
    assert start["kwargs"]["cwd"].name == "work"


async def test_the_private_folder_is_removed_after_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = spawn_with(monkeypatch, Program(answer_json()))
    await ClaudeCli("claude-haiku-5-5").answer(PROMPT)
    [start] = started
    assert not exists(start["args"][-1])
    assert not exists(start["kwargs"]["cwd"])


async def test_stream_gives_the_text_once_and_then_the_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spawn_with(monkeypatch, Program(answer_json()))
    parts = [part async for part in ClaudeCli("claude-haiku-5-5").stream(PROMPT)]
    assert parts == ["Hello", Reply("Hello", Tokens(3, 2), "end")]


async def test_at_most_two_programs_run_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    counts = {"running": 0, "most": 0}
    gate = asyncio.Event()
    spawn_with(monkeypatch, *[Held(counts, gate) for _ in range(3)])
    writer = ClaudeCli("claude-haiku-5-5")
    tasks = [asyncio.create_task(writer.answer(PROMPT)) for _ in range(3)]
    for _ in range(500):
        if counts["running"] == 2:
            break
        await asyncio.sleep(0.01)
    assert counts["running"] == 2
    gate.set()
    replies = await asyncio.gather(*tasks)
    assert (len(replies), counts["most"]) == (3, 2)


async def test_connect_reads_the_model_from_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_CLI_MODEL", "test-model")
    async with httpx.AsyncClient() as http:
        assert claude_cli.connect(http) == ClaudeCli("test-model")


async def test_connect_uses_haiku_when_no_model_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLAUDE_CLI_MODEL", raising=False)
    async with httpx.AsyncClient() as http:
        assert claude_cli.connect(http) == ClaudeCli("claude-haiku-5-5")
