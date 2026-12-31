"""Claude Code's `claude -p`, run on this computer for the owner's own use.

Anthropic allows a personal plan's sign-in for its owner only, so app/ai.py checks the owner's
email before any request reaches this file. The prompt goes in through standard input, and the
program gets no tool, no server and no session of its own. Nothing of it is logged or raised.

https://code.claude.com/docs/en/headless
https://code.claude.com/docs/en/cli-reference
"""

import asyncio
import contextlib
import os
import signal
import tempfile
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import httpx
from pydantic import BaseModel

from app.platforms import Platform, PlatformError, PlatformSettings
from app.platforms.ai_text import TIMEOUT_SECONDS, Prompt, Reply, Tokens, Writer, read

PLATFORM = Platform(
    name="Claude Code",
    kind="backend",
    docs="https://code.claude.com/docs/en/headless",
    tested="fake",
)
PROGRAM = "claude"
# Each run is a whole program with its own memory, so only two run at once and the others wait.
SLOTS = asyncio.Semaphore(2)


class Settings(PlatformSettings):
    claude_cli_model: str = "claude-haiku-5-5"


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0


class Answer(BaseModel):
    result: str
    # An API error, such as a rate limit, is reported here with subtype still "success".
    is_error: bool = False
    subtype: str = ""
    usage: Usage | None = None


def _environment() -> dict[str, str]:
    """Only these three, so no key or secret of the app reaches the program."""
    return {name: os.environ[name] for name in ("PATH", "HOME", "LANG") if name in os.environ}


def _prepare(root: Path, system: str) -> None:
    (root / "work").mkdir()
    (root / "system.txt").write_text(system, encoding="utf-8")


def _transcript(prompt: Prompt) -> bytes:
    lines = [f"{item.role.capitalize()}: {item.content}" for item in prompt.messages]
    return "\n\n".join(lines).encode()


async def _run(prompt: Prompt, model: str) -> bytes:
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        await asyncio.to_thread(_prepare, root, prompt.system)
        try:
            process = await asyncio.create_subprocess_exec(
                PROGRAM,
                "-p",
                "--tools",
                "",
                "--strict-mcp-config",
                "--no-session-persistence",
                "--safe-mode",
                "--output-format",
                "json",
                "--model",
                model,
                "--system-prompt-file",
                str(root / "system.txt"),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                cwd=root / "work",
                env=_environment(),
                start_new_session=True,
            )
        except FileNotFoundError:
            raise PlatformError(PLATFORM.name, code="not_installed") from None
        try:
            output, _ = await asyncio.wait_for(
                process.communicate(_transcript(prompt)), TIMEOUT_SECONDS
            )
        except TimeoutError:
            raise PlatformError(PLATFORM.name, code="timeout") from None
        finally:
            # The group, so that anything the program started ends with it.
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                await process.wait()
        if process.returncode:
            raise PlatformError(PLATFORM.name, code=f"exit_{process.returncode}")
        return output


@dataclass(frozen=True)
class ClaudeCli:
    model: str

    async def answer(self, prompt: Prompt) -> Reply:
        async with SLOTS:
            output = await _run(prompt, self.model)
        answer = read(PLATFORM.name, Answer, output)
        if answer.is_error:
            raise PlatformError(PLATFORM.name, code="is_error")
        tokens = None
        if answer.usage:
            tokens = Tokens(answer.usage.input_tokens, answer.usage.output_tokens)
        stop = "end" if answer.subtype == "success" else "other"
        return Reply(answer.result, tokens, stop)

    async def stream(self, prompt: Prompt) -> AsyncIterator[str | Reply]:
        # The program answers only when it has finished, so the text comes in one piece.
        reply = await self.answer(prompt)
        yield reply.text
        yield reply


def connect(http: httpx.AsyncClient) -> Writer:
    """The program runs on this computer, so the HTTP client is not used."""
    return ClaudeCli(Settings.read().claude_cli_model)
