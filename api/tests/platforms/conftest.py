from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def empty_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run each test in its own folder, so no .env file or outbox folder from the repo is read."""
    monkeypatch.chdir(tmp_path)
