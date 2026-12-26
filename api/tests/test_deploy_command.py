"""`python -m app.deploy` shows a plan and acts only with --yes."""

import httpx
import pytest

from app import deploy
from app.platforms.deploys import Deployment


class Plain:
    takes = "image"

    def __init__(self) -> None:
        self.done: list[str] = []
        self.answer = "success"

    async def start(self, ref: str) -> Deployment:
        self.done.append(f"start {ref}")
        return Deployment("d-2", "pending")

    async def state(self, id: str) -> Deployment:
        return Deployment(id, "failed" if self.answer == "failed" else "success")


class Full(Plain):
    takes = "commit"
    one_way = False

    async def plan(self, ref: str) -> list[str]:
        return [f"Live now: nothing. {ref}"]

    async def rollback(self, id: str) -> Deployment:
        self.done.append(f"rollback {id}")
        return Deployment(id, "success")


async def run(argv: list[str], deployer: Plain, monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setenv("DEPLOYS_PROVIDER", "some")
    monkeypatch.setattr(deploy, "platform", lambda *_: deployer)
    async with httpx.AsyncClient() as http:
        return await deploy.run(argv, http)


@pytest.mark.parametrize(
    ("argv", "does"), [(["start", "abc"], "start abc"), (["rollback", "d-1"], "rollback d-1")]
)
async def test_nothing_happens_without_yes(
    argv: list[str], does: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    deployer = Full()
    assert await run(argv, deployer, monkeypatch) == 0
    assert deployer.done == []
    assert "Nothing was changed" in capsys.readouterr().out
    assert await run([*argv, "--yes"], deployer, monkeypatch) == 0
    assert deployer.done == [does]


async def test_the_plan_says_what_the_platform_takes_and_would_do(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    await run(["start", "abc"], Full(), monkeypatch)
    assert (
        "Plan: deploy the commit abc on some.\nLive now: nothing. abc\n" in capsys.readouterr().out
    )
    await run(["start", "app:2"], Plain(), monkeypatch)
    assert "Plan: deploy the image app:2 on some." in capsys.readouterr().out


async def test_one_way_is_passed_to_a_platform_that_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deployer = Full()
    await run(["start", "abc", "--one-way", "--yes"], deployer, monkeypatch)
    assert deployer.one_way
    plain = Plain()
    await run(["start", "abc", "--one-way", "--yes"], plain, monkeypatch)
    assert not hasattr(plain, "one_way")


async def test_the_state_is_read_without_yes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    deployer = Plain()
    assert await run(["state", "d-1"], deployer, monkeypatch) == 0
    assert capsys.readouterr().out == "d-1: success\n"
    deployer.answer = "failed"
    assert await run(["state", "d-1"], deployer, monkeypatch) == 1


async def test_rollback_is_refused_where_the_platform_has_none(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert await run(["rollback", "d-1", "--yes"], Plain(), monkeypatch) == 1
    assert "cannot go back" in capsys.readouterr().err


async def test_it_is_off_until_a_provider_is_set(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async with httpx.AsyncClient() as http:
        assert await deploy.run(["state", "d-1"], http) == 1
    assert "Set DEPLOYS_PROVIDER" in capsys.readouterr().err


def test_main_is_the_shared_start(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[object] = []
    monkeypatch.setattr(deploy, "start", started.append)
    deploy.main()
    assert started == [deploy.run]
