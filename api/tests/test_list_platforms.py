import runpy
from pathlib import Path

import pytest

from scripts.list_platforms import load_entries, main, render


def test_lists_the_outside_email_platforms_only() -> None:
    entries = [(entry.feature, entry.setting) for entry in load_entries()]
    assert entries == [("email", "mailgun"), ("email", "resend"), ("email", "ses")]


def test_render_counts_kinds_and_tests() -> None:
    text = render(load_entries())
    assert "| backend | 3 |" in text
    assert "| devops | 0 |" in text
    assert "| fake | 3 |" in text
    assert "| live | 0 |" in text


def test_write_then_check_passes(tmp_path: Path) -> None:
    doc = tmp_path / "platforms.md"
    assert main([], doc=doc) == 0
    assert main(["--check"], doc=doc) == 0


def test_check_fails_when_the_file_is_stale(tmp_path: Path) -> None:
    doc = tmp_path / "platforms.md"
    assert main(["--check"], doc=doc) == 1
    doc.write_text("old\n")
    assert main(["--check"], doc=doc) == 1


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
def test_runs_as_a_script(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["list_platforms", "--check"])
    with pytest.raises(SystemExit) as caught:
        runpy.run_module("scripts.list_platforms", run_name="__main__")
    assert caught.value.code == 0
