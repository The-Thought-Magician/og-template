"""Pattern checks and the pattern process that the monitor's log filters use: brackets hide their
parentheses from the nesting count, escaped parentheses are not groups, nesting past the limit is
refused, a real process finds the lines that match, and a process whose pipes are gone is reported
as not run and still closed."""

import pytest

from app.cloud.monitor import patterns
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem


def test_parentheses_inside_a_character_class_are_not_groups() -> None:
    patterns.check("[(((((((((((]x")


def test_escaped_parentheses_are_not_groups() -> None:
    patterns.check("\\(" * 20)


def test_nesting_past_the_limit_is_refused() -> None:
    with pytest.raises(Problem, match="nests groups deeper than 8"):
        patterns.check("(" * (patterns.MAX_DEPTH + 1) + "a" + ")" * (patterns.MAX_DEPTH + 1))


async def test_real_pattern_process_finds_the_lines_that_match() -> None:
    async with patterns.Matcher("ERR") as matcher:
        assert matcher.pid > 0
        assert await matcher.matches(["ERR one", "fine"], Budget()) == [True, False]


class DeadPipes:
    """A process whose pipes are gone: asking it is refused, and closing it does not kill."""

    pid = 4321
    stdin = None
    stdout = None

    def poll(self) -> int:
        return 0

    def wait(self) -> int:
        return 0


async def test_process_without_pipes_is_reported_as_not_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(patterns.subprocess, "Popen", lambda *args, **kwargs: DeadPipes())
    async with patterns.Matcher("ERR") as matcher:
        assert matcher.pid == 4321
        with pytest.raises(Problem, match="could not be run"):
            await matcher.matches(["ERR"], Budget())


def test_closing_a_finished_process_leaves_it_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    killed: list[int] = []
    monkeypatch.setattr(patterns.subprocess, "Popen", lambda *args, **kwargs: DeadPipes())
    monkeypatch.setattr(patterns.os, "kill", lambda pid, sig: killed.append(pid))
    matcher = patterns.Matcher("ERR")
    matcher.close()
    assert killed == []
