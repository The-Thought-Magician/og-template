"""The Alembic revision e71d296afb38 creates exactly the mailserver tables that the models declare.

The revision file is loaded with a recording stand-in for `op`, so no database is needed. The test
compares table names, column names, nullability and index names with Base.metadata.
"""

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest
import sqlalchemy as sa

import app.mailserver.tables_imap  # noqa: F401  (registers the IMAP and ManageSieve tables)
import app.mailserver.tables_mail  # noqa: F401  (registers the mail tables)
from app.models import Base

PATH = (
    Path(__file__).resolve().parents[2] / "migrations" / "versions" / "e71d296afb38_mailserver.py"
)


class Recorder:
    """Stands in for alembic's `op`, and keeps what the revision asks for."""

    def __init__(self) -> None:
        self.tables: dict[str, dict[str, bool | None]] = {}
        self.indexes: dict[str, tuple[str, bool]] = {}
        self.dropped: list[str] = []

    def create_table(self, name: str, *items: object) -> None:
        self.tables[name] = {
            item.name: item.nullable for item in items if isinstance(item, sa.Column)
        }

    def create_index(
        self, name: str, table: str, columns: object, unique: bool = False, **options: object
    ) -> None:
        self.indexes[name] = (table, unique)

    def drop_table(self, name: str) -> None:
        self.dropped.append(name)


def load_revision() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_e71d296afb38", PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def model_tables() -> dict[str, sa.Table]:
    return {
        name: table for name, table in Base.metadata.tables.items() if name.startswith("mailsrv_")
    }


def upgraded(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    module = load_revision()
    recorder = Recorder()
    monkeypatch.setattr(module, "op", recorder, raising=False)
    module.upgrade()
    return recorder


def test_the_revision_chains_after_the_current_head() -> None:
    module = load_revision()
    assert module.revision == "e71d296afb38"
    assert module.down_revision == "d60c185fea27"


def test_the_revision_creates_each_mailserver_table_once(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded = upgraded(monkeypatch)
    assert set(recorded.tables) == set(model_tables())
    assert len(recorded.tables) == 12


def test_columns_and_nullability_match_the_models(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded = upgraded(monkeypatch)
    for name, table in model_tables().items():
        expected = {column.name: column.nullable for column in table.columns}
        assert recorded.tables[name] == expected, name


def test_indexes_match_the_models_by_name_and_uniqueness(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded = upgraded(monkeypatch)
    for name, table in model_tables().items():
        expected = {(index.name, bool(index.unique)) for index in table.indexes}
        created = {
            (index_name, unique)
            for index_name, (owner, unique) in recorded.indexes.items()
            if owner == name
        }
        assert created == expected, name


def test_the_revision_downgrade_drops_every_table(monkeypatch: pytest.MonkeyPatch) -> None:
    module = load_revision()
    recorder = Recorder()
    monkeypatch.setattr(module, "op", recorder, raising=False)
    module.downgrade()
    assert set(recorder.dropped) == set(model_tables())
