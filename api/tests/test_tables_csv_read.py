"""Reading a CSV file before it is imported: encoding, separator, titles, the kind each column is
guessed to be, and who may look at a file."""

import csv
import io

import pytest
from fastapi import FastAPI, HTTPException
from httpx import AsyncClient, Response
from test_teams import Join, add, make_team

from app.config import Settings
from app.imports import MAX_FILE_BYTES
from app.tables import csv_read
from app.tables.csv_read import (
    decode,
    options_of,
    pad,
    read_sheet,
    rows_of,
    separator_of,
    titles_of,
)

EMPTY_FILE = "The file is empty."
NOT_TEXT = "The file is not text we can read."
NOT_CSV = "The file is not a CSV file we can read."
NO_TITLES = "The first line holds the titles, and it is empty."
TOO_MANY = "A table holds 100 columns. This file has 101."
TOO_LARGE = "The file is larger than 20 MB."
NOT_MEMBER = "Your role in this team does not allow that."


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    return settings


def text_of(columns: dict[str, list[str]]) -> str:
    """A CSV file with one column per key and the values of each down the rows. A shorter
    column is blank below its last value."""
    height = max(len(values) for values in columns.values())
    padded = [[*values, *[""] * (height - len(values))] for values in columns.values()]
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(columns.keys())
    for row in zip(*padded, strict=True):
        writer.writerow(row)
    return out.getvalue()


def kinds_of(columns: dict[str, list[str]]) -> dict[str, str]:
    return {column.title: column.kind for column in read_sheet(text_of(columns).encode()).columns}


def column_named(columns: dict[str, list[str]], title: str) -> csv_read.Column:
    sheet = read_sheet(text_of(columns).encode())
    return next(column for column in sheet.columns if column.title == title)


def test_text_is_decoded_whatever_its_encoding() -> None:
    assert decode(b"\xef\xbb\xbfa") == "a"
    assert decode(b"\xff\xfe" + "a".encode("utf-16-le")) == "a"
    assert decode(b"\xfe\xff" + "a".encode("utf-16-be")) == "a"
    assert decode("a,b".encode("utf-16-le")) == "a,b"
    assert decode("a,b".encode("utf-16-be")) == "a,b"
    assert decode("é".encode()) == "é"
    assert decode("€".encode("cp1252")) == "€"


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"\xff\xfe" + b"a",
        b"\xef\xbb\xbf\xff",
        b"\x81",
    ],
    ids=["empty", "odd utf-16", "bad utf-8 with mark", "undefined in windows-1252"],
)
def test_text_that_cannot_be_read_is_refused(raw: bytes) -> None:
    with pytest.raises(HTTPException) as refused:
        decode(raw)
    assert refused.value.status_code == 422
    assert refused.value.detail == (EMPTY_FILE if raw == b"" else NOT_TEXT)


def test_the_separator_is_the_one_that_gives_the_title_line_most_fields() -> None:
    assert separator_of("a;b;c\n1;2;3") == ";"
    assert separator_of("a\tb\tc") == "\t"
    assert separator_of("a,b\n") == ","
    assert separator_of("only") == ","
    assert separator_of("") == ","


def test_a_cell_too_long_for_the_csv_reader_is_refused() -> None:
    with pytest.raises(HTTPException) as refused:
        rows_of("a\n" + "x" * 200_000, ",")
    assert (refused.value.status_code, refused.value.detail) == (422, NOT_CSV)


def test_titles_are_filled_and_made_unique_whatever_the_case() -> None:
    assert titles_of(["Name", "", "name", "Name", "Column 3"]) == [
        "Name",
        "Column 2",
        "name 2",
        "Name 3",
        "Column 3",
    ]
    long = "x" * 250
    assert titles_of([long, long]) == ["x" * 200, "x" * 198 + " 2"]


def test_a_short_row_is_filled_and_a_long_one_is_cut() -> None:
    assert pad(["a"], 3) == ["a", "", ""]
    assert pad([" a ", "b", "c"], 2) == ["a", "b"]


def test_a_text_column_of_one_use_each_is_text() -> None:
    assert kinds_of({"Name": ["a", "b"]}) == {"Name": "text"}


def test_each_kind_is_guessed_from_every_value() -> None:
    kinds = kinds_of(
        {
            "Name": ["Ann", "Bob", "Cy", "Dee"],
            "Flag": ["yes", "No", "TRUE", ""],
            "Num": ["1", "2.5", "-3", ""],
            "Day": ["2026-01-02", "2026-12-31", ""],
            "Moment": ["2026-01-02T10:00:00+02:00", "2026-01-02T10:00:00Z", ""],
            "Site": ["https://a.example", "http://b.example/x", ""],
            "Mail": ["a@b.example", "c@d.example", ""],
            "Pick": ["Red", "Blue", "red", "Blue"],
            "Note": ["line one\nline two", "x", ""],
            "Long": ["x" * 1001, "y", ""],
            "Empty": ["", "", "", ""],
        }
    )
    assert kinds == {
        "Name": "text",
        "Flag": "checkbox",
        "Num": "number",
        "Day": "date",
        "Moment": "date",
        "Site": "url",
        "Mail": "email",
        "Pick": "choice",
        "Note": "long_text",
        "Long": "long_text",
        "Empty": "text",
    }


@pytest.mark.parametrize(
    "values",
    [
        ["01/02/2026", "03/04/2026"],
        ["2026-13-01", "2026-01-02"],
        ["1969-01-01", "2026-01-02"],
        ["2026-01-02", "2026-01-02T10:00:00Z"],
        ["2026-01-02T10:00:00"],
        ["ftp://x.example", "https://a.example"],
        ["a@b", "c@d.example"],
        ["Red", "Blue", "Green"],
        ["v" + str(number) for number in range(21)] * 2,
        ["x" * 61, "x" * 61],
        ["a\x01b", "a\x01b"],
    ],
    ids=[
        "american date",
        "month 13",
        "before 1970",
        "day and moment",
        "moment without zone",
        "ftp address",
        "email without a dot",
        "choices used once each",
        "more than 20 choices",
        "choice name too long",
        "choice name not readable",
    ],
)
def test_a_value_that_its_kind_would_refuse_leaves_the_column_text(values: list[str]) -> None:
    assert kinds_of({"Name": ["a"] * len(values), "Col": values})["Col"] == "text"


def test_a_name_column_is_text_whatever_its_values_say() -> None:
    assert kinds_of({"Flag": ["yes", "no"], "Num": ["1", "2"]})["Flag"] == "text"
    assert kinds_of({"Day": ["2026-01-02", "2026-03-04"]})["Day"] == "date"
    assert kinds_of({"Num": ["1", "2"]})["Num"] == "number"


def test_the_options_of_a_guessed_kind_say_how_it_is_shown() -> None:
    assert column_named({"Name": ["a"], "Num": ["1", "2.50", ""]}, "Num").options == {
        "decimals": 1,
        "sign": "",
    }
    assert column_named({"Name": ["a"], "Num": ["1", "1e5"]}, "Num").options == {
        "decimals": 0,
        "sign": "",
    }
    assert column_named({"Name": ["a"], "Day": ["2026-01-02"]}, "Day").options == {"time": False}
    moment = column_named({"Name": ["a"], "M": ["2026-01-02T10:00:00+00:00"]}, "M")
    assert moment.options == {"time": True}
    pick = column_named({"Name": ["a", "b"], "Pick": ["Red", "Blue", "red", "Blue"]}, "Pick")
    assert [choice["name"] for choice in pick.options["choices"]] == ["Red", "Blue"]
    assert {choice["colour"] for choice in pick.options["choices"]} <= {
        "blue",
        "green",
        "yellow",
        "orange",
        "red",
        "purple",
        "pink",
        "grey",
    }
    assert options_of("text", ["a"]) == {}


def test_each_value_is_read_and_blank_rows_are_not_rows() -> None:
    sheet = read_sheet(b"Name,Qty\nAnn,1\n\n,\nBob\n")
    assert sheet.rows == 2
    assert [column.values for column in sheet.columns] == [["Ann", "Bob"], ["1", ""]]


def test_a_sample_is_the_first_three_values_that_are_not_empty() -> None:
    sheet = read_sheet(b"Name\na\n\nb\nc\nd\n")
    assert sheet.columns[0].samples == ["a", "b", "c"]


def test_a_first_line_with_no_fields_is_refused() -> None:
    with pytest.raises(HTTPException) as refused:
        read_sheet(b"\n\n")
    assert (refused.value.status_code, refused.value.detail) == (422, NO_TITLES)


def test_more_than_a_hundred_columns_are_refused() -> None:
    header = ",".join(f"C{number}" for number in range(101))
    with pytest.raises(HTTPException) as refused:
        read_sheet(header.encode())
    assert (refused.value.status_code, refused.value.detail) == (422, TOO_MANY)


def test_a_file_with_no_rows_has_its_columns() -> None:
    sheet = read_sheet(b"Name,Notes\n")
    assert sheet.rows == 0
    assert [column.kind for column in sheet.columns] == ["text", "text"]


def test_a_moment_needs_its_zone_and_a_year_we_keep() -> None:
    assert csv_read.moment_ok("9000-12-31T10:00:00+00:00") is True
    assert csv_read.moment_ok("9001-01-01T00:00:00+00:00") is False
    assert csv_read.moment_ok("0999-01-01T00:00:00+00:00") is False
    assert csv_read.moment_ok("2026-01-02T10:00:00") is False
    assert csv_read.moment_ok("not a time") is False


async def look(client: AsyncClient, team: str, raw: bytes) -> Response:
    return await client.post(
        f"/api/teams/{team}/import/csv/look",
        content=raw,
        headers={"Content-Type": "text/csv"},
    )


async def test_a_file_is_looked_at_with_its_columns_kinds_samples_and_rows(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    raw = text_of(
        {"Name": ["Ann", "Bob"], "Flag": ["yes", "no"], "Site": ["https://a.example", ""]}
    )
    response = await look(ada, team, raw.encode())
    assert response.status_code == 200
    assert response.json() == {
        "columns": [
            {"title": "Name", "kind": "text", "samples": ["Ann", "Bob"]},
            {"title": "Flag", "kind": "checkbox", "samples": ["yes", "no"]},
            {"title": "Site", "kind": "url", "samples": ["https://a.example"]},
        ],
        "rows": 2,
    }


async def test_a_viewer_looks_in_vain_and_outsiders_are_not_found(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    vic = await join("vic")
    await add(app, team, "vic", "viewer")
    refused = await look(vic, team, b"Name\na\n")
    assert (refused.status_code, refused.json()) == (403, {"detail": NOT_MEMBER})
    outsider = await join("cy")
    assert (await look(outsider, team, b"Name\na\n")).status_code == 404
    assert (
        await look(ada, "00000000-0000-0000-0000-000000000000", b"Name\na\n")
    ).status_code == 404


async def test_a_file_that_is_too_large_or_empty_is_refused_before_it_is_read(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    large = await look(ada, team, b" " * (MAX_FILE_BYTES + 1))
    assert (large.status_code, large.json()) == (413, {"detail": TOO_LARGE})
    empty = await look(ada, team, b"")
    assert (empty.status_code, empty.json()) == (422, {"detail": EMPTY_FILE})
