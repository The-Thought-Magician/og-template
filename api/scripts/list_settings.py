"""Write docs/settings.md from every settings class under app/. `--check` fails when it is stale.

The values shown are the defaults written in the classes. The environment and .env files are
never read, so the page is the same on every machine.
"""

import ast
import sys
import typing
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path

from pydantic import SecretStr
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings

from app.platforms import PlatformSettings

API = Path(__file__).resolve().parents[1]
DOC = API.parent / "docs" / "settings.md"
FOLDER_AREAS = {
    "mailserver": "Mail server",
    "store": "Store",
    "errors": "Errors",
    "assistant": "Assistant",
}


@dataclass(frozen=True)
class Row:
    area: str
    variable: str
    default: str
    text: str


def is_secret(annotation: object) -> bool:
    return annotation is SecretStr or any(is_secret(arg) for arg in typing.get_args(annotation))


def area_of(module: str, field_name: str, cls: type[BaseSettings]) -> str:
    if issubclass(cls, PlatformSettings):
        return "Platforms"
    if module == "app.config" and field_name.startswith("assistant_"):
        return "Assistant"
    folder = module.split(".")
    if folder[1] == "cloud":
        return f"Cloud {folder[2]}"
    return FOLDER_AREAS.get(folder[1], "App")


def env_name(cls: type[BaseSettings], field_name: str, field: FieldInfo) -> str:
    """The name pydantic-settings reads: the alias if there is one, else prefix and field name."""
    if isinstance(field.validation_alias, str):
        return field.validation_alias.upper()
    prefix = str(cls.model_config.get("env_prefix") or "")
    return f"{prefix}{field_name}".upper()


def default_text(field: FieldInfo) -> str:
    """The default as the class writes it. A secret never shows its value."""
    if is_secret(field.annotation):
        return "empty"
    if field.is_required():
        return "required"
    value: object = field.get_default(call_default_factory=True)
    if value is None:
        return "unset"
    if isinstance(value, bool):
        return "true" if value else "false"
    if value == "":
        return '""'
    # A default under the home folder is written with ~, so the page keeps no user name.
    return str(value).replace(str(Path.home()), "~").replace("|", "\\|")


def comments_above(source_lines: list[str], index: int) -> list[str]:
    """The comment lines that end at this line index, in order."""
    above: list[str] = []
    while index >= 0 and source_lines[index].lstrip().startswith("#"):
        above.insert(0, source_lines[index].lstrip()[1:].strip())
        index -= 1
    return above


def description(value: ast.expr | None) -> str:
    if not isinstance(value, ast.Call):
        return ""
    return next(
        (
            str(kw.value.value)
            for kw in value.keywords
            if kw.arg == "description" and isinstance(kw.value, ast.Constant)
        ),
        "",
    )


def field_text(source_lines: list[str], lineno: int, value: ast.expr | None) -> str:
    """The comment directly above the field, else its Field(description=...)."""
    text = " ".join(comments_above(source_lines, lineno - 2)) or description(value)
    return text.replace("|", "\\|")


def class_rows(module_name: str, source: str, cls: type[BaseSettings]) -> list[Row]:
    """The fields the class declares itself. A field of a parent class is listed with the parent."""
    lines = source.splitlines()
    node = next(
        stmt
        for stmt in ast.parse(source).body
        if isinstance(stmt, ast.ClassDef) and stmt.name == cls.__name__
    )
    rows: list[Row] = []
    for stmt in node.body:
        if not (isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)):
            continue
        name = stmt.target.id
        field = cls.model_fields[name]
        if isinstance(field.annotation, type) and issubclass(field.annotation, BaseSettings):
            continue  # A nested settings class is listed under its own name.
        text = field_text(lines, stmt.lineno, stmt.value)
        rows.append(
            Row(
                area_of(module_name, name, cls),
                env_name(cls, name, field),
                default_text(field),
                text,
            )
        )
    return rows


def load_rows() -> list[Row]:
    rows: list[Row] = []
    for path in sorted(API.joinpath("app").rglob("*.py")):
        source = path.read_text()
        if "Settings" not in source or path.name == "__main__.py":
            continue
        parts = path.relative_to(API).with_suffix("").parts
        if parts[-1] == "__init__":
            parts = parts[:-1]
        module_name = ".".join(parts)
        module = import_module(module_name)
        for cls in vars(module).values():
            if (
                isinstance(cls, type)
                and issubclass(cls, BaseSettings)
                and cls is not BaseSettings
                and cls.__module__ == module_name
            ):
                rows += class_rows(module_name, source, cls)
    return rows


def render(rows: list[Row]) -> str:
    lines = [
        "# Settings",
        "",
        "Generated by `uv run python -m scripts.list_settings`. Do not edit.",
    ]
    for area in sorted({row.area for row in rows}):
        lines += [
            "",
            f"## {area}",
            "",
            "| Variable | Default | What it does |",
            "|---|---|---|",
            *(
                f"| {row.variable} | {row.default} | {row.text} |"
                for row in sorted(rows, key=lambda row: row.variable)
                if row.area == area
            ),
        ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None, doc: Path = DOC) -> int:
    args = sys.argv[1:] if argv is None else argv
    text = render(load_rows())
    if "--check" not in args:
        doc.write_text(text)
        return 0
    current = doc.read_text() if doc.exists() else ""
    if current != text:
        print(f"{doc} is out of date. Run: uv run python -m scripts.list_settings", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
