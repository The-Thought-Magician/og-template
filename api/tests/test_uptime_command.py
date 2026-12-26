"""`python -m app.uptime` shows a plan and changes checks only with --yes."""

import httpx
import pytest

from app import uptime
from app.platforms.uptime import Check


class Stub:
    def __init__(self) -> None:
        self.done: list[str] = []

    async def create(self, url: str, name: str) -> str:
        self.done.append(f"create {url} {name}")
        return "c-1"

    async def checks(self) -> list[Check]:
        url = "https://a.example"
        return [Check("1", url, "a", True), Check("2", url, "b", False), Check("3", url, "c", None)]

    async def remove(self, id: str) -> None:
        self.done.append(f"remove {id}")


async def run(argv: list[str], stub: Stub, monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(uptime, "platform", lambda *_: stub)
    async with httpx.AsyncClient() as http:
        return await uptime.run(argv, http)


@pytest.mark.parametrize(
    ("argv", "done"),
    [
        (["create", "https://a.example", "shop"], "create https://a.example shop"),
        (["remove", "c-1"], "remove c-1"),
    ],
)
async def test_nothing_changes_without_yes(
    argv: list[str], done: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub = Stub()
    assert await run(argv, stub, monkeypatch) == 0
    assert stub.done == []
    assert "Nothing was changed" in capsys.readouterr().out
    assert await run([*argv, "--yes"], stub, monkeypatch) == 0
    assert stub.done == [done]


async def test_the_list_needs_no_yes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert await run(["list"], Stub(), monkeypatch) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[1] for line in lines] == ["up", "down", "unknown"]


@pytest.mark.parametrize(
    "url", ["http://a.example", "https://u:p@a.example", "/path", "https://a.example:port"]
)
async def test_an_address_must_be_https_or_local(
    url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub = Stub()
    assert await run(["create", url, "x", "--yes"], stub, monkeypatch) == 1
    assert stub.done == []


async def test_a_local_address_may_be_http(monkeypatch: pytest.MonkeyPatch) -> None:
    stub = Stub()
    assert (
        await run(["create", "http://127.0.0.1:8000/health", "api", "--yes"], stub, monkeypatch)
        == 0
    )
    assert stub.done


async def test_it_is_off_until_a_provider_is_set(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async with httpx.AsyncClient() as http:
        assert await uptime.run(["list"], http) == 1
    assert "Set UPTIME_PROVIDER" in capsys.readouterr().err


def test_main_is_the_shared_start(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[object] = []
    monkeypatch.setattr(uptime, "start", started.append)
    uptime.main()
    assert started == [uptime.run]
