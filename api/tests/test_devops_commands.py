"""The owner's commands for CI runs, the cache, image tags and branches."""

import runpy
from collections.abc import Sequence
from types import ModuleType

import httpx
import pytest

from app import cdn, pipeline, registry, repository
from app.platforms import State
from app.platforms.pipelines import Run


class Stub:
    """Stands for a platform of any of the four features."""

    def __init__(self) -> None:
        self.done: list[object] = []
        self.answer: State = "success"

    async def start(self, branch: str) -> Run:
        self.done.append(branch)
        return Run("r-1", "pending")

    async def state(self, id: str) -> Run:
        return Run(id, self.answer)

    async def purge(self, urls: Sequence[str]) -> None:
        self.done.append(list(urls))

    async def tags(self, repository: str) -> list[str]:
        return [f"{repository}:v1", f"{repository}:v2"]

    async def latest_commit(self, branch: str) -> str:
        return f"abc of {branch}"


async def run(
    command: ModuleType, argv: list[str], stub: Stub, monkeypatch: pytest.MonkeyPatch
) -> int:
    monkeypatch.setattr(command, "platform", lambda *_: stub)
    async with httpx.AsyncClient() as http:
        return await command.run(argv, http)


@pytest.mark.parametrize(
    ("command", "argv", "done"),
    [
        (pipeline, ["start", "main"], "main"),
        (cdn, ["purge", "https://a.example/1"], ["https://a.example/1"]),
    ],
)
async def test_nothing_changes_without_yes(
    command: ModuleType,
    argv: list[str],
    done: object,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub = Stub()
    assert await run(command, argv, stub, monkeypatch) == 0
    assert stub.done == []
    out = capsys.readouterr().out
    assert out.startswith("Plan: ")
    assert "Nothing was changed" in out
    assert await run(command, [*argv, "--yes"], stub, monkeypatch) == 0
    assert stub.done == [done]


async def test_the_state_of_a_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub = Stub()
    assert await run(pipeline, ["state", "r-1"], stub, monkeypatch) == 0
    assert capsys.readouterr().out == "r-1: success\n"
    stub.answer = "failed"
    assert await run(pipeline, ["state", "r-1"], stub, monkeypatch) == 1


async def test_only_https_addresses_are_purged(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub = Stub()
    assert await run(cdn, ["purge", "/a.css", "--yes"], stub, monkeypatch) == 1
    assert stub.done == []
    assert "https://" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("command", "argv", "out"),
    [
        (registry, ["tags", "shop"], "shop:v1\nshop:v2\n"),
        (repository, ["latest", "main"], "abc of main\n"),
    ],
)
async def test_reading_needs_no_yes(
    command: ModuleType,
    argv: list[str],
    out: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert await run(command, argv, Stub(), monkeypatch) == 0
    assert capsys.readouterr().out == out


@pytest.mark.parametrize(
    ("command", "argv", "setting"),
    [
        (pipeline, ["state", "r-1"], "PIPELINES_PROVIDER"),
        (cdn, ["purge", "https://a.example/1"], "CDN_PROVIDER"),
        (registry, ["tags", "shop"], "REGISTRIES_PROVIDER"),
        (repository, ["latest", "main"], "REPOSITORIES_PROVIDER"),
    ],
)
async def test_each_is_off_until_a_provider_is_set(
    command: ModuleType,
    argv: list[str],
    setting: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async with httpx.AsyncClient() as http:
        assert await command.run(argv, http) == 1
    assert f"Set {setting}" in capsys.readouterr().err


@pytest.mark.parametrize("command", [pipeline, cdn, registry, repository])
def test_main_is_the_shared_start(command: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[object] = []
    monkeypatch.setattr(command, "start", started.append)
    command.main()
    assert started == [command.run]


@pytest.mark.parametrize("name", ["deploy", "pipeline", "cdn", "registry", "repository", "uptime"])
def test_each_module_runs_as_a_command(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[object] = []
    monkeypatch.setattr("app.owner.start", started.append)
    runpy.run_module(f"app.{name}", run_name="__main__")
    assert len(started) == 1
