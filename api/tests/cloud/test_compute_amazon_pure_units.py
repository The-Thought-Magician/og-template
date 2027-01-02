"""Units of the Lambda build and code rules, and of the event filters: the buildspec's limits, the
code zip's limits and links, and the filter's numbers and bodies. No database, no container and no
network are used here."""

import base64
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.compute import amazon_event_filter as event_filter
from app.cloud.compute import amazon_functions_buildspec as buildspec
from app.cloud.compute import amazon_functions_code as code_files

MIB = 1024 * 1024


def plan(**phases: Any) -> str:
    return json.dumps({"version": "0.2", "phases": phases})


def json_with_env(env: Any) -> str:
    return json.dumps(
        {"version": "0.2", "env": env, "phases": {"build": {"commands": ["echo hi"]}}}
    )


def zip_of(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "x" * (64 * 1024 + 1),
        "version: 0.2\nphases: {}\n",
        "[1]",
        plan(build={"commands": []}),
        plan(build={"commands": ["echo"] * 201}),
        plan(build={"commands": [" "]}),
        plan(build={"commands": [7]}),
        plan(build={"commands": ["x" * 4097]}),
        plan(build="echo"),
        plan(),
        json_with_env({"variables": {str(i): "v" for i in range(65)}}),
        json_with_env({"variables": {"A": 7}}),
        json_with_env({"variables": {"": "v"}}),
        json_with_env("not-a-section"),
        json_with_env({"variables": "not-a-map"}),
    ],
)
def test_a_buildspec_outside_its_limits_is_refused(text: str) -> None:
    with pytest.raises(Refused):
        buildspec.parse(text)


def test_a_buildspec_keeps_its_phases_in_order_and_its_variables() -> None:
    text = json_with_env({"variables": {"MODE": "fast"}})
    parsed = buildspec.parse(text)
    assert parsed.variables == {"MODE": "fast"}
    assert [name for name, _ in parsed.phases] == ["build"]
    assert parsed.phases[0][1] == ("echo hi",)


def test_a_code_zip_is_limited_in_its_encoded_size() -> None:
    big = base64.b64encode(b"x" * (2 * MIB)).decode("ascii")
    with pytest.raises(Refused):
        code_files.decode(big, 1)


def test_a_code_zip_holds_a_limited_number_of_entries() -> None:
    entries = {f"f{i}": b"" for i in range(code_files.MAX_ENTRIES + 1)}
    with pytest.raises(Refused, match="entries"):
        code_files.open_zip(zip_of(entries), 100)


def test_folders_in_a_code_zip_are_not_files() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("folder/", b"")
        archive.writestr("folder/app.py", b"x")
    _, files = code_files.open_zip(buffer.getvalue(), 10)
    assert [rel for _, rel, _ in files] == ["folder/app.py"]


def test_a_code_zip_unpacked_past_its_limit_is_refused() -> None:
    data = zip_of({"big.bin": b"x" * (2 * MIB)})
    with pytest.raises(Refused, match="larger than 1 MB"):
        code_files.open_zip(data, 1)


def test_a_code_file_that_leads_out_of_the_folder_through_a_link_is_refused(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    (target / "link").symlink_to(outside, target_is_directory=True)
    archive, files = code_files.open_zip(zip_of({"link/evil.txt": b"x"}), 10)
    with pytest.raises(Refused, match="not allowed"):
        code_files.unpack(archive, files, target)
    assert not (outside / "evil.txt").exists()


def test_a_numeric_rule_must_be_finite() -> None:
    pattern = '{"body": {"Temp": [Infinity]}}'
    with pytest.raises(event_filter.FilterError, match="finite"):
        event_filter.from_criteria({"Filters": [{"Pattern": pattern}]})


def test_the_numeric_operators_less_than_and_at_least_match() -> None:
    below = '{"body": {"Temp": [{"numeric": ["<", 5]}]}}'
    at_least = '{"body": {"Temp": [{"numeric": [">=", 5]}]}}'
    compiled = event_filter.compile_all([below, at_least])
    assert event_filter.keep(compiled, {"body": '{"Temp": 3}'})
    assert event_filter.keep(compiled, {"body": '{"Temp": 5}'})
    only_below = event_filter.compile_all([below])
    assert not event_filter.keep(only_below, {"body": '{"Temp": 7}'})


def test_a_body_that_is_json_is_read_as_json_and_a_plain_one_is_not() -> None:
    compiled = event_filter.compile_all(['{"body": {"City": ["Seattle"]}}'])
    assert event_filter.keep(compiled, {"body": '{"City": "Seattle"}'})
    assert not event_filter.keep(compiled, {"body": "Seattle, in words"})
    assert event_filter.sqs_event({"body": "words"})["body"] == "words"


def test_a_record_with_no_body_passes_the_filter_as_it_is() -> None:
    assert event_filter.sqs_event({"body": None}) == {"body": None}
