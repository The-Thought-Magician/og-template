"""Running the mail package as a module hands its arguments to the command line and exits with
the code it returns."""

import runpy
import sys

import pytest


def test_module_exits_with_the_code_the_command_line_returns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[str]] = []

    def fake_main(argv: list[str]) -> int:
        seen.append(argv)
        return 3

    monkeypatch.setattr("app.mailserver.cli.main", fake_main)
    monkeypatch.setattr(sys, "argv", ["mailserver", "status", "--json"])
    with pytest.raises(SystemExit) as raised:
        runpy.run_module("app.mailserver", run_name="__main__", alter_sys=True)
    assert raised.value.code == 3
    assert seen == [["status", "--json"]]
