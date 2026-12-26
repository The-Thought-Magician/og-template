import runpy
from pathlib import Path
from typing import Literal

import pytest

from app.platforms import Platform
from scripts.list_platforms import Entry, load_entries, main, render


def made_up(
    feature: str,
    setting: str,
    kind: Literal["frontend", "backend", "devops"],
    tested: Literal["live", "fake"],
) -> Entry:
    platform = Platform(
        name=f"{setting.title()} Co", kind=kind, docs="https://example.com/docs", tested=tested
    )
    return Entry(feature, setting, platform)


def test_render_counts_kinds_and_tests_and_writes_a_table_per_feature() -> None:
    text = render(
        [
            made_up("payments", "acme", "frontend", "fake"),
            made_up("storage", "blobby", "devops", "live"),
        ]
    )
    assert "| frontend | 1 |" in text
    assert "| backend | 0 |" in text
    assert "| devops | 1 |" in text
    assert "| live | 1 |" in text
    assert "| fake | 1 |" in text
    assert "## payments" in text
    assert "## storage" in text
    assert "| Acme Co | acme | https://example.com/docs | fake |" in text


def test_load_entries_finds_a_known_platform_and_leaves_out_the_defaults() -> None:
    pairs = {(entry.feature, entry.setting) for entry in load_entries()}
    assert ("email", "resend") in pairs
    assert ("email", "outbox") not in pairs
    assert ("email", "smtp") not in pairs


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


def test_a_name_in_two_features_counts_once() -> None:
    text = render(
        [
            made_up("email", "acme", "backend", "live"),
            made_up("inbox", "acme", "backend", "fake"),
            made_up("storage", "acme", "backend", "live"),
        ]
    )
    assert "| backend | 1 |" in text
    assert "| live | 0 |" in text
    assert "| fake | 1 |" in text
    assert text.count("| Acme Co | acme |") == 3
