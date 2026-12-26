"""What every owner's command shares."""

import logging
import sys

import httpx
import pytest

from app import owner
from app.platforms import PlatformError
from app.platforms.alerts import Alerter


def test_a_feature_is_off_until_its_provider_is_set() -> None:
    with pytest.raises(owner.Refused, match="Set CDN_PROVIDER"):
        owner.platform("cdn", None, httpx.AsyncClient(), object)


def test_a_chosen_platform_is_connected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NTFY_TOPIC", "topic")
    assert owner.platform("alerts", "ntfy", httpx.AsyncClient(), Alerter)


def test_without_yes_nothing_is_approved(capsys: pytest.CaptureFixture[str]) -> None:
    assert owner.approved(True)
    assert not owner.approved(False)
    assert capsys.readouterr().out == "Nothing was changed. Add --yes to apply.\n"


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        (owner.Refused("Say why."), "Say why.\n"),
        (PlatformError("Some CI", 403, "denied"), "Some CI failed: HTTP 403 denied\n"),
        (PlatformError("Some CI"), "Some CI failed\n"),
    ],
)
async def test_a_failure_is_printed_and_the_command_fails(
    error: Exception, shown: str, capsys: pytest.CaptureFixture[str]
) -> None:
    async def work() -> None:
        raise error

    assert await owner.guard(work()) == 1
    assert capsys.readouterr().err == shown


def test_start_runs_the_command_and_hides_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    async def run(argv: list[str], http: httpx.AsyncClient) -> int:
        seen.append(argv)
        return 3

    monkeypatch.setattr(sys, "argv", ["x", "list"])
    logging.getLogger("httpx").setLevel(logging.NOTSET)
    with pytest.raises(SystemExit) as caught:
        owner.start(run)
    assert caught.value.code == 3
    assert seen == [["list"]]
    assert logging.getLogger("httpx").level == logging.WARNING
