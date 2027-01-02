"""app/all_tables.py names every module that defines tables, so the migration check sees them
all."""

from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_every_module_with_tables_is_named() -> None:
    named = (ROOT / "app/all_tables.py").read_text()
    modules = [
        ".".join(path.relative_to(ROOT).with_suffix("").parts)
        for path in (ROOT / "app").rglob("*.py")
        if "__tablename__ = " in path.read_text() and path.name != "models.py"
    ]
    assert modules
    assert [name for name in modules if f"import {name}  #" not in named] == []
