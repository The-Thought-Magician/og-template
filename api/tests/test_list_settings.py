import ast
import runpy
from pathlib import Path

import pytest
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.platforms import PlatformSettings
from scripts.list_settings import (
    Row,
    area_of,
    class_rows,
    default_text,
    env_name,
    field_text,
    is_secret,
    load_rows,
    main,
    render,
)


class Nested(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="NESTED_")

    inside: bool = False


class Sample(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SAMPLE_", env_file=".env", extra="ignore", env_ignore_empty=True
    )

    # Turns the sample on.
    on: bool = False
    limit: int = Field(default=3, validation_alias="LIMIT_HERE")
    token: SecretStr = SecretStr("")
    name: str = Field(default="", description="A name | with a pipe.")
    home_dir: Path = Path.home() / "sample"
    items: list[int] = Field(default_factory=list)
    nothing: str = ""
    # The comment wins.
    both: bool = Field(default=True, description="Not shown.")
    needed: str
    maybe: str | None = None
    # First line.
    # Second line.
    multi: int = 1

    # Not this one, a blank line is between.

    spaced: int = 2
    child: Nested = Field(default_factory=Nested)

    def helper(self) -> int:
        return 1


class SampleChild(Sample):
    extra: bool = True


class PlatformSample(PlatformSettings):
    plain: str = ""


class Plain(BaseSettings):
    x: int = 1


def test_a_secret_is_recognised_even_inside_an_optional() -> None:
    assert is_secret(SecretStr)
    assert is_secret(SecretStr | None)
    assert not is_secret(str)


def test_area_follows_the_folder_and_the_assistant_fields_of_the_config() -> None:
    assert area_of("app.platforms.alerts.slack", "x", PlatformSample) == "Platforms"
    assert area_of("app.config", "assistant_key", Sample) == "Assistant"
    assert area_of("app.config", "database_url", Sample) == "App"
    assert area_of("app.cloud.data.tables", "x", Sample) == "Cloud data"
    assert area_of("app.mailserver.settings_mail", "x", Sample) == "Mail server"
    assert area_of("app.store.settings_store", "x", Sample) == "Store"
    assert area_of("app.errors.settings_errors", "x", Sample) == "Errors"
    assert area_of("app.dns", "x", Sample) == "App"


def test_env_name_is_the_alias_or_the_prefix_and_the_field_name() -> None:
    assert env_name(Sample, "on", Sample.model_fields["on"]) == "SAMPLE_ON"
    assert env_name(Sample, "limit", Sample.model_fields["limit"]) == "LIMIT_HERE"
    assert env_name(Plain, "x", Plain.model_fields["x"]) == "X"


def test_default_text_hides_a_secret_and_writes_the_home_folder_as_tilde() -> None:
    fields = Sample.model_fields
    assert default_text(fields["token"]) == "empty"
    assert default_text(fields["needed"]) == "required"
    assert default_text(fields["maybe"]) == "unset"
    assert default_text(fields["on"]) == "false"
    assert default_text(fields["both"]) == "true"
    assert default_text(fields["nothing"]) == '""'
    assert default_text(fields["name"]) == '""'
    assert default_text(fields["home_dir"]) == "~/sample"
    assert default_text(fields["items"]) == "[]"


def test_field_text_takes_the_comment_above_else_the_description() -> None:
    source = ["# Above.", "x: int = 1"]
    assert field_text(source, 2, None) == "Above."
    assert field_text(source, 3, None) == ""
    assert field_text(["a: int = 1"], 1, None) == ""


def test_field_text_reads_a_description_only_when_it_is_a_text() -> None:
    call = ast.parse("Field(description=text)", mode="eval").body
    assert isinstance(call, ast.Call)
    assert field_text([""], 1, call) == ""
    literal = ast.parse("Field(description='A | B')", mode="eval").body
    assert isinstance(literal, ast.Call)
    assert field_text([""], 1, literal) == "A \\| B"


def test_class_rows_lists_only_the_fields_the_class_declares() -> None:
    source = Path(__file__).read_text()
    rows = {row.variable: row for row in class_rows("app.cloud.data.sample", source, Sample)}
    assert rows["SAMPLE_ON"] == Row("Cloud data", "SAMPLE_ON", "false", "Turns the sample on.")
    assert rows["LIMIT_HERE"].default == "3"
    assert rows["SAMPLE_NAME"].text == "A name \\| with a pipe."
    assert rows["SAMPLE_BOTH"].text == "The comment wins."
    assert rows["SAMPLE_MULTI"].text == "First line. Second line."
    assert rows["SAMPLE_SPACED"].text == ""
    assert rows["SAMPLE_NEEDED"].default == "required"
    assert rows["SAMPLE_MAYBE"].default == "unset"
    assert "SAMPLE_CHILD" not in rows
    assert "SAMPLE_HELPER" not in rows


def test_a_child_class_lists_only_its_own_fields() -> None:
    source = Path(__file__).read_text()
    rows = class_rows("app.cloud.data.sample", source, SampleChild)
    assert [row.variable for row in rows] == ["SAMPLE_EXTRA"]


def test_render_sorts_the_areas_and_the_rows() -> None:
    text = render(
        [
            Row("Store", "STORE_B", "1", "Second."),
            Row("App", "APP_Z", "true", ""),
            Row("App", "APP_A", "required", "First."),
        ]
    )
    assert text.startswith("# Settings\n")
    assert text.index("## App") < text.index("## Store")
    assert text.index("| APP_A |") < text.index("| APP_Z |")
    assert "| APP_A | required | First. |" in text
    assert text.endswith("| STORE_B | 1 | Second. |\n")


def test_the_real_settings_are_listed_once_and_secrets_show_empty() -> None:
    rows = load_rows()
    by_variable = {row.variable: row for row in rows}
    assert by_variable["DATABASE_URL"].default == "required"
    assert by_variable["CLOUD_SECRET"].default == "empty"
    assert by_variable["STORE_KEY"].default == "empty"
    assert by_variable["ERRORS_ENABLED"].area == "Errors"
    assert sum(row.variable == "ERRORS_ENABLED" for row in rows) == 1
    assert str(Path.home()) not in render(rows)


def test_write_then_check_passes(tmp_path: Path) -> None:
    doc = tmp_path / "settings.md"
    assert main([], doc=doc) == 0
    assert main(["--check"], doc=doc) == 0


def test_check_fails_when_the_file_is_stale(tmp_path: Path) -> None:
    doc = tmp_path / "settings.md"
    assert main(["--check"], doc=doc) == 1
    doc.write_text("old\n")
    assert main(["--check"], doc=doc) == 1


def test_the_committed_page_is_up_to_date() -> None:
    assert main(["--check"]) == 0


def test_main_reads_the_arguments_when_none_are_given(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("sys.argv", ["list_settings", "--check"])
    assert main(doc=tmp_path / "settings.md") == 1


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
def test_runs_as_a_script(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["list_settings", "--check"])
    with pytest.raises(SystemExit) as caught:
        runpy.run_module("scripts.list_settings", run_name="__main__")
    assert caught.value.code == 0
