"""Regular expressions a client sends, made safe to run.

Python's `re` cannot be stopped inside one match, and it holds the GIL while it runs. So a pattern
runs in its own small Python process, which is killed by its PID when its time runs out. The
server keeps answering while that happens. Before a pattern runs, `check` refuses the shapes that
take exponential or very long time: backreferences, lookarounds, a repeat on a group that repeats
or chooses, and groups nested too deep. Each subject (a message or a line) is cut to MAX_SUBJECT
characters, so one match has a bounded input.
"""

import asyncio
import json
import os
import re
import signal
import subprocess
import sys
from collections.abc import Sequence
from types import TracebackType
from typing import Self

from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem

MAX_PATTERN = 256
MAX_DEPTH = 8
MAX_REPEATS = 12
MAX_SUBJECT = 4096

_BACKREF = re.compile(r"\\[1-9]|\(\?P=|\\k<")
_LOOKAROUND = re.compile(r"\(\?<?[=!]")
# A group that is repeated, and holds a repeat or a choice: `(a+)+`, `(a|a)*`, `(x{2})?`.
_SHARED_REPEAT = re.compile(r"\((?:\?:)?[^()]*[*+?{|][^()]*\)[*+?{]")
_REPEAT = re.compile(r"(?<!\\)[*+?{]")

# The child reads one JSON list of subjects per line and answers one JSON list of booleans.
_WORKER = (
    "import json, re, sys\n"
    "pattern = re.compile(sys.argv[1], int(sys.argv[2]))\n"
    "test = pattern.fullmatch if sys.argv[3] == 'whole' else pattern.search\n"
    "for line in sys.stdin:\n"
    "    batch = json.loads(line)\n"
    "    sys.stdout.write(json.dumps([test(s) is not None for s in batch]) + '\\n')\n"
    "    sys.stdout.flush()\n"
)


def _depth(source: str) -> int:
    """The deepest group nesting, with escapes and character classes left out."""
    deepest = depth = 0
    escaped = in_class = False
    for char in source:
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif in_class:
            in_class = char != "]"
        elif char == "[":
            in_class = True
        elif char == "(":
            depth += 1
            deepest = max(deepest, depth)
        elif char == ")":
            depth -= 1
    return deepest


def check(source: str) -> None:
    """Refuses a pattern that is too long, too deep, or of a shape that can run too long."""
    if not source or len(source) > MAX_PATTERN:
        raise Problem("invalid", f"The pattern must be 1 to {MAX_PATTERN} characters.")
    try:
        re.compile(source)
    except re.error:
        raise Problem("invalid", "The pattern is not a valid regular expression.") from None
    if _BACKREF.search(source) or _LOOKAROUND.search(source):
        raise Problem("invalid", "Backreferences and lookarounds are not allowed in a pattern.")
    if _depth(source) > MAX_DEPTH:
        raise Problem("invalid", f"The pattern nests groups deeper than {MAX_DEPTH}.")
    if _SHARED_REPEAT.search(source):
        raise Problem("invalid", "A repeated group may not hold another repeat or a choice.")
    if len(_REPEAT.findall(source)) > MAX_REPEATS:
        raise Problem("invalid", f"The pattern has more than {MAX_REPEATS} repeats.")


class Matcher:
    """One pattern, in its own process, for one read. Use it with `async with`, so the process
    is killed when the read ends, whether it finished or not."""

    def __init__(self, source: str, *, whole: bool = False, flags: int = 0) -> None:
        """`whole` asks for a full match of each subject instead of a match inside it; `flags` are
        the `re` flags, such as re.DOTALL, which the pattern process uses."""
        check(source)
        self._process = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-S",
                "-c",
                _WORKER,
                source,
                str(int(flags)),
                "whole" if whole else "search",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )

    @property
    def pid(self) -> int:
        return self._process.pid

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    async def matches(self, subjects: Sequence[str], budget: Budget) -> list[bool]:
        """Whether the pattern is found in each subject. Runs past the budget's time: refused."""
        batch = [subject[:MAX_SUBJECT] for subject in subjects]
        budget.check_time()
        loop = asyncio.get_running_loop()
        try:
            return await asyncio.wait_for(
                loop.run_in_executor(None, self._ask, batch), budget.left()
            )
        except TimeoutError:
            self.close()
            raise Problem(
                "too_much", "A pattern runs too long. Narrow the time or the filter."
            ) from None

    def _ask(self, batch: list[str]) -> list[bool]:
        process = self._process
        if process.stdin is None or process.stdout is None:
            raise Problem("invalid", "The pattern could not be run.")
        process.stdin.write(json.dumps(batch) + "\n")
        process.stdin.flush()
        line = process.stdout.readline()
        if not line:
            raise Problem("invalid", "The pattern could not be run.")
        return list(json.loads(line))

    def close(self) -> None:
        """Kills the process by its PID if it still runs, and closes its pipes."""
        if self._process.poll() is None:
            os.kill(self._process.pid, signal.SIGKILL)
        self._process.wait()
        for pipe in (self._process.stdin, self._process.stdout):
            if pipe is not None:
                pipe.close()
