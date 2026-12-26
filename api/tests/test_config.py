from pathlib import Path

import pytest

from app.config import Settings
from app.main import create_app


def write_env_file(folder: Path) -> None:
    (folder / ".env").write_text(
        "DATABASE_URL=postgresql+psycopg://user:pass@127.0.0.1:1/none\n"
        "EMAIL_PROVIDER=\nEMAIL_FROM=\nPRO_PRICE=\nWEB_ORIGIN=\nRAZORPAY_KEY_ID=\n"
    )


async def test_an_env_file_with_blank_values_starts_the_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    write_env_file(tmp_path)
    settings = Settings(**{})
    assert settings.email_provider is None
    assert settings.pro_price is None
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        pass
