import runpy
from pathlib import Path
from typing import Literal

import pytest

from app.platforms import Platform
from scripts.list_platforms import Entry, load_entries, main, one_row_each, render, web_entries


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


FILE = """import { x } from "../platform";

export const PLATFORM = {
  name: "Acme Co",
  docs: "https://example.com/docs",
  tested: "%s",
} as const;
"""


def browser_file(root: Path, feature: str, name: str, text: str) -> None:
    folder = root / feature
    folder.mkdir(exist_ok=True)
    (folder / f"{name}.ts").write_text(text)


def test_reads_browser_platform_files_and_leaves_out_the_interfaces(tmp_path: Path) -> None:
    browser_file(tmp_path, "analytics", "acme", FILE % "live")
    browser_file(tmp_path, "analytics", "index", "export type Analytics = object;")
    platform = Platform("Acme Co", "frontend", "https://example.com/docs", "live")
    assert web_entries(tmp_path) == [Entry("analytics", "acme", platform)]


@pytest.mark.parametrize(
    "text", ["export const other = 1;", FILE % "maybe", FILE.replace('name: "Acme Co",', "name,")]
)
def test_a_browser_file_it_cannot_read_stops_the_list(text: str, tmp_path: Path) -> None:
    browser_file(tmp_path, "analytics", "acme", text)
    with pytest.raises(ValueError, match="acme.ts"):
        web_entries(tmp_path)


def test_the_two_halves_of_a_platform_are_one_row_and_fake_if_either_is() -> None:
    live = made_up("captcha", "acme", "frontend", "live")
    fake = made_up("captcha", "acme", "frontend", "fake")
    assert one_row_each([live, fake]) == [fake]
    assert one_row_each([fake, live]) == [fake]
    assert one_row_each([live, live]) == [live]
    pairs = [(entry.feature, entry.setting) for entry in load_entries()]
    assert ("captcha", "turnstile") in pairs
    assert ("analytics", "umami") in pairs
