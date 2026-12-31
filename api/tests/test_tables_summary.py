"""Summaries of a table: measures of its rows, grouped by a column and split by another, and what
is refused. Every number is checked against the rows that were added."""

import random
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import update
from test_tables_books import column_named, ok
from test_tables_filters import made_table
from test_tables_paging import fill
from test_tables_rows import add_rows, new_column, new_table
from test_teams import Join, add, user_id

from app.config import Settings
from app.models import User
from app.tables import query


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    return settings


async def summarise(client: AsyncClient, table: str, **body: object) -> dict[str, Any]:
    return (await ok(client.post(f"/api/tables/{table}/summary", json=body))).json()


def pairs(answer: dict[str, Any]) -> list[tuple[object, object, int]]:
    """Each group as (key, split, count), in the order the answer gives them."""
    return [(group["key"], group["split"], group["count"]) for group in answer["groups"]]


def count() -> dict[str, str]:
    return {"measure": "count"}


async def test_measures_of_all_rows_are_worked_out_from_the_rows(app: FastAPI, join: Join) -> None:
    ada, _, _, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number", {"decimals": 2}))["id"]
    done = (await new_column(ada, table, "Done", "checkbox"))["id"]
    day = (await new_column(ada, table, "Day", "date"))["id"]
    rows = [
        {name: "a", amount: "1.5", done: True, day: "2026-01-05"},
        {name: "b", amount: "2.25", done: False, day: "2026-03-10"},
        {name: "c", amount: None, done: True, day: None},
        {name: "d", amount: "10", day: "2025-12-31"},
    ]
    await add_rows(
        ada, table, [{"cells": {k: v for k, v in r.items() if v is not None}} for r in rows]
    )
    measures = [
        count(),
        {"measure": "filled", "column": amount},
        {"measure": "empty", "column": amount},
        {"measure": "sum", "column": amount},
        {"measure": "average", "column": amount},
        {"measure": "min", "column": amount},
        {"measure": "max", "column": amount},
        {"measure": "checked", "column": done},
        {"measure": "min", "column": day},
        {"measure": "max", "column": day},
    ]
    answer = await summarise(ada, table, measures=measures)
    assert answer["total"] == 4
    assert answer["more"] == 0
    assert answer["groups"] == [
        {
            "key": None,
            "split": None,
            "count": 4,
            "values": [4, 3, 1, "13.75", "4.583333", "1.5", "10", 2, "2025-12-31", "2026-03-10"],
        }
    ]


async def test_a_group_with_no_rows_has_a_sum_of_zero_and_empty_averages_and_extremes(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    answer = await summarise(
        ada,
        table,
        measures=[
            count(),
            {"measure": "sum", "column": amount},
            {"measure": "average", "column": amount},
            {"measure": "min", "column": amount},
        ],
    )
    assert answer == {
        "groups": [{"key": None, "split": None, "count": 0, "values": [0, "0", None, None]}],
        "more": 0,
        "total": 0,
    }


async def test_sums_match_sums_worked_out_in_python_over_random_rows(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number", {"decimals": 6}))["id"]
    rng = random.Random(20261231)
    values = [Decimal(rng.randrange(-(10**15) + 1, 10**15)) / Decimal(10**6) for _ in range(300)]
    cells = [{name: f"row {i}", amount: format(v, "f")} for i, v in enumerate(values)]
    for start in range(0, len(cells), 500):
        await add_rows(ada, table, [{"cells": c} for c in cells[start : start + 500]])
    answer = await summarise(
        ada,
        table,
        measures=[{"measure": "sum", "column": amount}, {"measure": "average", "column": amount}],
    )
    total = sum(values, Decimal(0))
    assert Decimal(answer["groups"][0]["values"][0]) == total
    average = (total / len(values)).quantize(Decimal("0.000001"), rounding="ROUND_HALF_UP")
    assert Decimal(answer["groups"][0]["values"][1]) == average


async def test_a_sum_of_big_numbers_does_not_overflow(app: FastAPI, join: Join) -> None:
    ada, _, _, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number", {"decimals": 6}))["id"]
    big = "999999999999999.999999"
    await add_rows(ada, table, [{"cells": {amount: big}} for _ in range(40)])
    answer = await summarise(ada, table, measures=[{"measure": "sum", "column": amount}])
    assert Decimal(answer["groups"][0]["values"][0]) == Decimal(big) * 40


async def test_a_measure_is_refused_when_its_column_or_kind_does_not_fit(
    app: FastAPI, join: Join
) -> None:
    ada, _, book, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    other = await new_table(ada, book, "Other")
    foreign = await column_named(app, other, "Name")
    bad = [
        [{"measure": "count", "column": amount}],
        [{"measure": "filled"}],
        [{"measure": "sum", "column": name}],
        [{"measure": "average", "column": name}],
        [{"measure": "min", "column": name}],
        [{"measure": "checked", "column": amount}],
        [{"measure": "max", "column": foreign}],
        [{"measure": "bogus"}],
        [{"measure": "count"}] * 21,
        [],
    ]
    for measures in bad:
        response = await ada.post(f"/api/tables/{table}/summary", json={"measures": measures})
        assert response.status_code == 422, measures


async def test_grouping_is_refused_for_long_text_and_unknown_columns_and_bad_steps(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    notes = (await new_column(ada, table, "Notes", "long_text"))["id"]
    day = (await new_column(ada, table, "Day", "date"))["id"]
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    bad = [
        {"by": notes},
        {"by": name, "step": "week"},
        {"by": day},
        {"by": day, "step": "fortnight"},
        {"by": str(UUID(int=1))},
        {"split": str(UUID(int=1))},
        {"by": amount, "step": "month"},
    ]
    for body in bad:
        response = await ada.post(
            f"/api/tables/{table}/summary", json={"measures": [count()], **body}
        )
        assert response.status_code == 422, body
    zoned = {"measures": [count()], "zone": "Mars/Base"}
    assert (await ada.post(f"/api/tables/{table}/summary", json=zoned)).status_code == 422


async def test_the_viewer_reads_and_outsiders_and_unknown_tables_do_not(
    app: FastAPI, join: Join
) -> None:
    ada, team, _, table, _ = await made_table(app, join)
    viewer = await join("vic")
    await add(app, team, "vic", "viewer")
    body = {"measures": [count()]}
    assert (await viewer.post(f"/api/tables/{table}/summary", json=body)).status_code == 200
    mallory = await join("mallory")
    assert (await mallory.post(f"/api/tables/{table}/summary", json=body)).status_code == 404
    gone = f"/api/tables/{UUID(int=5)}/summary"
    assert (await ada.post(gone, json=body)).status_code == 404


async def test_choices_are_grouped_in_the_order_of_their_choices_with_empty_last(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    pick = await new_column(
        ada,
        table,
        "Pick",
        "choice",
        {"choices": [{"name": n, "colour": "red"} for n in ("Red", "Blue", "Green")]},
    )
    red, blue, green = (c["id"] for c in pick["options"]["choices"])
    values = [green, red, red, None, blue, red]
    cells = [{name: f"r{i}", **({pick["id"]: v} if v else {})} for i, v in enumerate(values)]
    await add_rows(ada, table, [{"cells": c} for c in cells])
    answer = await summarise(ada, table, by=pick["id"], measures=[count()])
    assert pairs(answer) == [(red, None, 3), (blue, None, 1), (green, None, 1), (None, None, 1)]


async def test_text_is_grouped_by_count_then_name_and_numbers_ascending(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number", {"decimals": 1}))["id"]
    rows = [("b", "10"), ("a", "2.5"), ("a", "2.50"), ("c", None), ("c", "9")]
    cells = [{name: n, **({amount: v} if v else {})} for n, v in rows]
    await add_rows(ada, table, [{"cells": c} for c in cells])
    by_name = await summarise(ada, table, by=name, measures=[count()])
    assert pairs(by_name) == [("a", None, 2), ("c", None, 2), ("b", None, 1)]
    by_amount = await summarise(ada, table, by=amount, measures=[count()])
    assert pairs(by_amount) == [("2.5", None, 2), ("9", None, 1), ("10", None, 1), (None, None, 1)]


async def test_a_checkbox_is_true_or_false_and_never_empty(app: FastAPI, join: Join) -> None:
    ada, _, _, table, name = await made_table(app, join)
    done = (await new_column(ada, table, "Done", "checkbox"))["id"]
    values = [True, False, True, None]
    cells = [{name: f"r{i}", **({done: v} if v is not None else {})} for i, v in enumerate(values)]
    await add_rows(ada, table, [{"cells": c} for c in cells])
    answer = await summarise(
        ada,
        table,
        by=done,
        measures=[
            count(),
            {"measure": "empty", "column": done},
            {"measure": "checked", "column": done},
        ],
    )
    assert pairs(answer) == [(False, None, 2), (True, None, 2)]
    assert answer["groups"][0]["values"] == [2, 0, 0]
    assert answer["groups"][1]["values"] == [2, 0, 2]


async def test_dates_are_grouped_by_day_week_month_and_year(app: FastAPI, join: Join) -> None:
    ada, _, _, table, name = await made_table(app, join)
    day = (await new_column(ada, table, "Day", "date"))["id"]
    days = ["2026-01-05", "2026-01-07", "2026-02-01", "2025-12-31"]
    cells = [{name: f"r{i}", day: v} for i, v in enumerate(days)]
    await add_rows(ada, table, [{"cells": c} for c in cells])
    expect = {
        "day": [("2025-12-31", 1), ("2026-01-05", 1), ("2026-01-07", 1), ("2026-02-01", 1)],
        "week": [("2025-12-29", 1), ("2026-01-05", 2), ("2026-01-26", 1)],
        "month": [("2025-12-01", 1), ("2026-01-01", 2), ("2026-02-01", 1)],
        "year": [("2025-01-01", 1), ("2026-01-01", 3)],
    }
    for step, rows in expect.items():
        answer = await summarise(ada, table, by=day, step=step, measures=[count()])
        assert [(key, n) for key, _, n in pairs(answer)] == rows, step


async def test_a_date_with_time_is_grouped_by_its_day_in_the_zone(app: FastAPI, join: Join) -> None:
    ada, _, _, table, name = await made_table(app, join)
    moment = (await new_column(ada, table, "Seen", "date", {"time": True}))["id"]
    await add_rows(ada, table, [{"cells": {name: "x", moment: "2026-03-01T23:30:00Z"}}])
    utc = await summarise(ada, table, by=moment, step="day", measures=[count()])
    assert pairs(utc) == [("2026-03-01", None, 1)]
    kolkata = await summarise(
        ada,
        table,
        by=moment,
        step="day",
        zone="Asia/Kolkata",
        measures=[count(), {"measure": "min", "column": moment}],
    )
    assert pairs(kolkata) == [("2026-03-02", None, 1)]
    assert kolkata["groups"][0]["values"] == [1, "2026-03-02T05:00:00+05:30"]


async def test_a_link_counts_a_row_once_in_each_linked_row(app: FastAPI, join: Join) -> None:
    ada, _, book, table, name = await made_table(app, join)
    projects = await new_table(ada, book, "Projects")
    project_name = await column_named(app, projects, "Name")
    first = (await add_rows(ada, projects, [{"cells": {project_name: "Beta"}}])).json()[0]["id"]
    second = (await add_rows(ada, projects, [{"cells": {project_name: "Alpha"}}])).json()[0]["id"]
    link = (await new_column(ada, table, "Project", "link", {"table": projects}))["id"]
    cells = [
        {name: "one", link: [first, second]},
        {name: "two", link: [first, second]},
        {name: "three"},
    ]
    await add_rows(ada, table, [{"cells": c} for c in cells])
    answer = await summarise(ada, table, by=link, measures=[count()])
    assert [(g["key"], g["count"]) for g in answer["groups"]] == [
        ({"id": second, "name": "Alpha"}, 2),
        ({"id": first, "name": "Beta"}, 2),
        (None, 1),
    ]


async def test_choices_count_a_row_once_in_each_of_its_values(app: FastAPI, join: Join) -> None:
    ada, _, _, table, name = await made_table(app, join)
    tags = await new_column(
        ada,
        table,
        "Tags",
        "choices",
        {"choices": [{"name": n, "colour": "red"} for n in ("X", "Y")]},
    )
    x, y = (c["id"] for c in tags["options"]["choices"])
    await add_rows(
        ada,
        table,
        [
            {"cells": {name: "a", tags["id"]: [y, x]}},
            {"cells": {name: "b", tags["id"]: [x]}},
            {"cells": {name: "c"}},
        ],
    )
    answer = await summarise(ada, table, by=tags["id"], measures=[count()])
    assert pairs(answer) == [(x, None, 2), (y, None, 1), (None, None, 1)]


async def test_people_with_equal_counts_are_ordered_by_name_and_no_name_is_team_member(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    owner = (await new_column(ada, table, "Owner", "person"))["id"]
    ada_id, bob_id = await user_id(app, "ada"), await user_id(app, "bob")
    big, small = sorted([ada_id, bob_id], reverse=True)
    async with app.state.sessions.begin() as session:
        await session.execute(update(User).where(User.id == big).values(name="Ann"))
    cells = [{name: "a", owner: str(small)}, {name: "b", owner: str(big)}, {name: "c"}]
    await add_rows(ada, table, [{"cells": c} for c in cells])
    answer = await summarise(ada, table, by=owner, measures=[count()])
    assert pairs(answer) == [(str(big), None, 1), (str(small), None, 1), (None, None, 1)]


async def test_a_split_gives_a_group_for_each_pair_of_values(app: FastAPI, join: Join) -> None:
    ada, _, _, table, name = await made_table(app, join)
    pick = await new_column(
        ada, table, "Pick", "choice", {"choices": [{"name": "Red", "colour": "red"}]}
    )
    done = (await new_column(ada, table, "Done", "checkbox"))["id"]
    red = pick["options"]["choices"][0]["id"]
    rows = [(red, True), (red, False), (None, True), (red, True)]
    cells = [
        {name: f"r{i}", **({pick["id"]: p} if p else {}), done: d} for i, (p, d) in enumerate(rows)
    ]
    await add_rows(ada, table, [{"cells": c} for c in cells])
    answer = await summarise(ada, table, by=pick["id"], split=done, measures=[count()])
    assert pairs(answer) == [
        (red, False, 1),
        (red, True, 2),
        (None, True, 1),
    ]
    assert answer["more"] == 0


async def test_a_split_alone_gives_one_group_per_split_value(app: FastAPI, join: Join) -> None:
    ada, _, _, table, name = await made_table(app, join)
    done = (await new_column(ada, table, "Done", "checkbox"))["id"]
    values = [True, True, False]
    cells = [{name: f"r{i}", done: v} for i, v in enumerate(values)]
    await add_rows(ada, table, [{"cells": c} for c in cells])
    answer = await summarise(ada, table, split=done, measures=[count()])
    assert pairs(answer) == [(None, False, 1), (None, True, 2)]


async def test_more_than_200_groups_are_counted_and_not_listed(app: FastAPI, join: Join) -> None:
    ada, _, _, table, name = await made_table(app, join)
    cells = [{name: f"row {i:03d}"} for i in range(201)]
    await add_rows(ada, table, [{"cells": c} for c in cells[:500]])
    answer = await summarise(ada, table, by=name, measures=[count()])
    assert len(answer["groups"]) == 200
    assert answer["more"] == 1


async def test_more_than_50_split_values_leave_their_groups_out_and_count_them(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    cells = [{name: f"split {i:02d}"} for i in range(51)]
    await add_rows(ada, table, [{"cells": c} for c in cells])
    answer = await summarise(ada, table, by=name, split=name, measures=[count()])
    assert len(answer["groups"]) == 50
    assert answer["more"] == 1


async def test_a_filter_and_a_search_count_the_rows_the_query_route_shows(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    rows = [("Apple", "1"), ("apricot", "2"), ("Banana", "4")]
    cells = [{name: n, amount: v} for n, v in rows]
    await add_rows(ada, table, [{"cells": c} for c in cells])
    filtered = {"column": amount, "op": ">=", "value": "2"}
    answer = await summarise(
        ada,
        table,
        filter=filtered,
        search="AP",
        measures=[count(), {"measure": "sum", "column": amount}],
    )
    assert answer["total"] == 1
    assert answer["groups"][0]["values"] == [1, "2"]
    everything = await summarise(ada, table, search="ap", measures=[count()])
    assert everything["total"] == 2
    assert everything["groups"][0]["count"] == 2


async def test_min_and_max_of_numbers_are_the_least_and_the_greatest(
    app: FastAPI, join: Join
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    await add_rows(
        ada, table, [{"cells": {name: "x", amount: "3.5"}}, {"cells": {name: "y", amount: "1"}}]
    )
    answer = await summarise(
        ada,
        table,
        measures=[{"measure": "min", "column": amount}, {"measure": "max", "column": amount}],
    )
    assert answer["groups"][0]["values"] == ["1", "3.5"]


async def test_rows_of_another_table_are_not_counted_in_this_one(app: FastAPI, join: Join) -> None:
    ada, _, book, table, _ = await made_table(app, join)
    other = await new_table(ada, book, "Other")
    await add_rows(ada, other, [{"cells": {}}])
    answer = await summarise(ada, table, measures=[count()])
    assert answer["total"] == 0


async def test_a_lookup_cannot_be_grouped_by(app: FastAPI, join: Join) -> None:
    ada, _, book, table, name = await made_table(app, join)
    other = await new_table(ada, book, "Other")
    link = (await new_column(ada, table, "Other link", "link", {"table": other}))["id"]
    target = await column_named(app, other, "Name")
    lookup = await new_column(ada, table, "Names", "lookup", {"link": link, "column": target})
    response = await ada.post(
        f"/api/tables/{table}/summary", json={"by": lookup["id"], "measures": [count()]}
    )
    assert response.status_code == 422
    assert "Names" in response.text


async def test_a_summary_that_takes_too_long_is_refused(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada, _, _, table, name = await made_table(app, join)
    amount = (await new_column(ada, table, "Amount", "number"))["id"]
    await fill(app, table, amount, name, 50_000)
    monkeypatch.setattr(query, "STATEMENT_TIMEOUT", "1ms")
    response = await ada.post(
        f"/api/tables/{table}/summary", json={"by": name, "measures": [count()]}
    )
    assert (response.status_code, response.json()) == (
        422,
        {"detail": "That query took too long. Narrow the filter or the sort."},
    )


def test_the_page_limits_are_the_ones_the_contract_names() -> None:
    from app.tables import summary

    assert summary.MAX_GROUPS == 200
    assert summary.MAX_SPLIT == 50
    assert summary.MAX_MEASURES == 20
