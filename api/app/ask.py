"""The owner's command to ask a model one question: uv run python -m app.ask "question"

--provider picks a platform in app/platforms/ai_text/; without it, AI_TEXT_PROVIDER does.
The answer goes to standard output. Neither it nor the question is logged.
"""

import argparse
import asyncio
import sys

import httpx

from app.config import Settings
from app.platforms import PlatformError, connect
from app.platforms.ai_text import Message, Prompt, Reply, Writer

SYSTEM = "You answer one question from the owner of this app. Answer in plain text."
MAX_TOKENS = 1024


async def ask(writer: Writer, question: str) -> None:
    prompt = Prompt(SYSTEM, [Message("user", question)], MAX_TOKENS)
    async for part in writer.stream(prompt):
        if isinstance(part, Reply):
            used = part.tokens
            counted = f"{used.input} in, {used.output} out" if used else "not said"
            print(flush=True)
            print(f"Stopped: {part.stop}. Tokens: {counted}.", file=sys.stderr)
        else:
            print(part, end="", flush=True)


async def run(args: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.ask")
    parser.add_argument("--provider")
    parser.add_argument("question")
    given = parser.parse_args(args)
    name = given.provider or Settings().ai_text_provider  # pyright: ignore[reportCallIssue]
    if not name:
        print("Name a provider with --provider or set AI_TEXT_PROVIDER.", file=sys.stderr)
        return 2
    async with httpx.AsyncClient() as http:
        try:
            writer: Writer = connect("ai_text", name, http, Writer)
        except ValueError as error:
            print(error, file=sys.stderr)
            return 2
        try:
            await ask(writer, given.question)
        except PlatformError as error:
            print(
                f"\n{error.platform} failed: http_status={error.http_status} code={error.code}",
                file=sys.stderr,
            )
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(run(sys.argv[1:])))
