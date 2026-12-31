"""Ask your data: a question about a book, answered by one query that our code runs. The rows reach
the model only when the team's owner turned that on. The writer is a script of answers, so no model
is called."""

import json
from datetime import date
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select
from test_ai_requests import Scripted
from test_automations_runs import add_column
from test_tables_describe import made_book
from test_teams import Join, add, make_team, user_id

from app.ai import as_content
from app.config import Settings
from app.models import BookAsk, BookTable, TableColumn, TableView
from app.platforms import PlatformError
from app.tables import ask as ask_route
from app.tables.ask_plan import AskPlan, ask_prompt, earlier_of, outline_of
from app.tables.ask_words import (
    draft_of,
    filter_words,
    how_of,
    measure_label,
    value_words,
)
from app.tables.query import SortBy
from app.tables.reads import Context
from app.tables.shape import RowOut, context_of
from app.tables.summary import MeasureIn

CANNOT = "This book cannot answer that."
CLAUDE = "claude_cli"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.ai_text_provider = CLAUDE
    settings.claude_cli_owner_email = "owner@example.com"
    settings.free_team_ai_requests = 50
    return settings


def plan(**fields: object) -> str:
    """A model's answer: the query shape, with the fields given changed."""
    base: dict[str, object] = {
        "answerable": True,
        "table": None,
        "filter": None,
        "sort": [],
        "measures": [],
        "by": None,
        "split": None,
        "step": None,
    }
    return json.dumps({**base, **fields})


async def setup(app: FastAPI, owner: AsyncClient) -> tuple[str, str, dict[str, Any]]:
    """A team and a book made from the sample plan, with the book as the owner reads it."""
    team = await make_team(owner)
    book = str(await made_book(app, owner, team))
    shape = (await owner.get(f"/api/books/{book}")).json()
    return team, book, shape


def column_of(shape: dict[str, Any], table: str, title: str) -> dict[str, Any]:
    found = next(t for t in shape["tables"] if t["title"] == table)
    return next(c for c in found["columns"] if c["title"] == title)


def table_of(shape: dict[str, Any], title: str) -> str:
    return next(t["id"] for t in shape["tables"] if t["title"] == title)


async def ask(client: AsyncClient, book: str, text: str = "How many members?") -> Response:
    return await client.post(f"/api/books/{book}/ask", json={"text": text})


async def test_a_question_counts_the_rows_and_says_how(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    _, book, shape = await setup(app, owner)
    members = table_of(shape, "Members")
    app.state.writer = Scripted(plan(table=members))
    response = await ask(owner, book)
    assert response.status_code == 200
    body = response.json()
    assert body["sentence"] == "Found 1 row in Members."
    assert body["number"] == 1
    assert body["table"] == members
    assert body["how"] == ["Table: Members.", "Rows: every row."]
    assert body["draft"] == {"filter": {"all": []}, "sort": []}
    assert len(body["rows"]) == 1
    assert body["groups"] is None
    assert body["labels"] == []


async def test_a_filter_on_a_choice_is_said_in_words_and_opens_as_a_view(
    app: FastAPI, join: Join
) -> None:
    owner = await join("owner")
    _, book, shape = await setup(app, owner)
    members = table_of(shape, "Members")
    plan_column = column_of(shape, "Members", "Plan")
    monthly = plan_column["options"]["choices"][0]["id"]
    condition = {"column": plan_column["id"], "op": "any_of", "value": [monthly]}
    app.state.writer = Scripted(plan(table=members, filter=condition))
    body = (await ask(owner, book)).json()
    assert body["number"] == 1
    assert body["how"][1] == "Rows: Plan is any of Monthly."
    assert body["draft"] == {"filter": {"all": [condition]}, "sort": []}


async def test_a_sort_is_kept_for_the_view(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    _, book, shape = await setup(app, owner)
    members = table_of(shape, "Members")
    name = column_of(shape, "Members", "Name")["id"]
    app.state.writer = Scripted(plan(table=members, sort=[{"column": name, "dir": "desc"}]))
    body = (await ask(owner, book)).json()
    assert body["how"][2] == "Sort: Name descending."
    assert body["draft"]["sort"] == [{"column": name, "dir": "desc"}]


async def test_counts_grouped_by_a_column_come_as_groups(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    _, book, shape = await setup(app, owner)
    members = table_of(shape, "Members")
    plan_column = column_of(shape, "Members", "Plan")["id"]
    app.state.writer = Scripted(plan(table=members, by=plan_column, step=None))
    body = (await ask(owner, book)).json()
    assert body["sentence"] == "Found 1 row in Members, in 1 group."
    assert body["labels"] == ["Count"]
    assert body["by"] == plan_column
    assert body["split"] is None
    assert body["rows"] == []
    assert body["groups"]["groups"][0]["values"] == [1]
    assert body["how"][-1] == "Grouped by Plan."


async def test_a_split_is_said_and_counted_in_groups(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    _, book, shape = await setup(app, owner)
    members = table_of(shape, "Members")
    plan_column = column_of(shape, "Members", "Plan")["id"]
    fee = column_of(shape, "Members", "Fee")["id"]
    app.state.writer = Scripted(
        plan(
            table=members,
            by=plan_column,
            split=plan_column,
            measures=[{"measure": "sum", "column": fee}],
        )
    )
    body = (await ask(owner, book)).json()
    assert body["labels"] == ["Sum of Fee"]
    assert body["split"] == plan_column
    assert body["how"][-2:] == ["Grouped by Plan.", "Split by Plan."]


async def test_one_measure_without_groups_is_the_number(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    _, book, shape = await setup(app, owner)
    members = table_of(shape, "Members")
    fee = column_of(shape, "Members", "Fee")["id"]
    app.state.writer = Scripted(plan(table=members, measures=[{"measure": "sum", "column": fee}]))
    body = (await ask(owner, book)).json()
    assert body["number"] == "10"
    assert body["sentence"] == "Sum of Fee in Members: 10."
    assert body["labels"] == ["Sum of Fee"]
    assert body["groups"]["total"] == 1


async def test_a_question_the_book_cannot_answer_is_said_so(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    _, book, _ = await setup(app, owner)
    app.state.writer = Scripted(plan(answerable=False))
    body = (await ask(owner, book, "Who is the best member?")).json()
    assert body["sentence"] == CANNOT
    assert body["table"] is None
    assert body["how"] == []
    turns = (await owner.get(f"/api/books/{book}/asks")).json()
    assert [turn["question"] for turn in turns] == ["Who is the best member?"]
    assert turns[0]["sentence"] == CANNOT


async def test_a_table_that_is_not_in_the_book_is_not_used(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    _, book, _ = await setup(app, owner)
    app.state.writer = Scripted(plan(table=str(uuid4())))
    assert (await ask(owner, book)).json()["sentence"] == CANNOT


async def test_a_query_the_checks_refuse_is_said_with_the_reason(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    _, book, shape = await setup(app, owner)
    members = table_of(shape, "Members")
    name = column_of(shape, "Members", "Name")["id"]
    condition = {"column": name, "op": "any_of", "value": ["x"]}
    app.state.writer = Scripted(plan(table=members, filter=condition))
    body = (await ask(owner, book)).json()
    assert body["sentence"] == f"{CANNOT} The Name column does not take any_of."
    assert body["number"] is None
    turns = (await owner.get(f"/api/books/{book}/asks")).json()
    assert turns[0]["sentence"] == body["sentence"]


async def test_a_column_the_model_was_not_given_gets_only_the_sentence(
    app: FastAPI, join: Join
) -> None:
    owner = await join("owner")
    _, book, shape = await setup(app, owner)
    members = table_of(shape, "Members")
    condition = {"column": str(uuid4()), "op": "is", "value": "x"}
    app.state.writer = Scripted(plan(table=members, filter=condition))
    body = (await ask(owner, book)).json()
    assert body["sentence"] == CANNOT
    assert body["number"] is None


async def test_rows_go_to_the_model_only_when_the_owner_allows_it(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    team, book, shape = await setup(app, owner)
    members = table_of(shape, "Members")
    allowed = await owner.post(f"/api/teams/{team}/ai-reads-rows", json={"on": True})
    assert allowed.status_code == 204
    writer = Scripted(plan(table=members), json.dumps({"sentence": "Ana is on the monthly plan."}))
    app.state.writer = writer
    body = (await ask(owner, book)).json()
    assert body["sentence"] == "Ana is on the monthly plan."
    assert body["number"] == 1
    assert "Name: Ana" in writer.prompts[1].messages[0].content


async def test_the_sentence_is_ours_when_the_model_cannot_write_it(
    app: FastAPI, join: Join
) -> None:
    owner = await join("owner")
    team, book, shape = await setup(app, owner)
    members = table_of(shape, "Members")
    await owner.post(f"/api/teams/{team}/ai-reads-rows", json={"on": True})
    app.state.writer = Scripted(plan(table=members), PlatformError(CLAUDE, code="timeout"))
    body = (await ask(owner, book)).json()
    assert body["sentence"] == "Found 1 row in Members."


async def test_a_person_who_is_not_the_owner_is_refused(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    bob = await join("bob")
    team, book, _ = await setup(app, owner)
    await add(app, team, "bob", "member")
    app.state.writer = Scripted(plan(answerable=False))
    response = await ask(bob, book)
    assert response.status_code == 403
    assert response.json()["detail"] == "AI is set up for its owner only here."


async def test_outsiders_and_unknown_books_get_not_found(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    eve = await join("eve")
    _, book, _ = await setup(app, owner)
    app.state.writer = Scripted(plan(answerable=False))
    assert (await ask(eve, book)).status_code == 404
    assert (await eve.get(f"/api/books/{book}/asks")).status_code == 404
    assert (await ask(owner, str(uuid4()))).status_code == 404
    assert (await owner.delete(f"/api/books/{book}/asks")).status_code == 204
    assert (await eve.delete(f"/api/books/{book}/asks")).status_code == 404


async def test_a_viewer_may_ask(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    ada = await join("ada")
    team, book, _ = await setup(app, owner)
    await add(app, team, "ada", "owner")
    demoted = await ada.post(
        f"/api/teams/{team}/people/{await user_id(app, 'owner')}", json={"role": "viewer"}
    )
    assert demoted.status_code == 204
    app.state.writer = Scripted(plan(answerable=False))
    assert (await ask(owner, book)).status_code == 200
    assert len((await owner.get(f"/api/books/{book}/asks")).json()) == 1
    # Another member of the team reads no question of this person.
    assert (await ada.get(f"/api/books/{book}/asks")).json() == []
    settled = await owner.post(f"/api/teams/{team}/ai-reads-rows", json={"on": True})
    assert settled.status_code == 403


async def test_with_ai_off_there_is_no_answer(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    _, book, _ = await setup(app, owner)
    app.state.writer = None
    assert (await ask(owner, book)).status_code == 404


async def test_the_last_five_questions_are_kept_for_their_person(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    _, book, shape = await setup(app, owner)
    members = table_of(shape, "Members")
    app.state.writer = Scripted(*[plan(table=members) for _ in range(6)])
    for number in range(6):
        await ask(owner, book, f"Question {number}")
    turns = (await owner.get(f"/api/books/{book}/asks")).json()
    assert [turn["question"] for turn in turns] == [f"Question {n}" for n in range(1, 6)]
    assert all(set(turn) == {"id", "question", "sentence", "created_at"} for turn in turns)


async def test_clearing_removes_the_persons_questions(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    _, book, shape = await setup(app, owner)
    app.state.writer = Scripted(plan(table=table_of(shape, "Members")))
    await ask(owner, book)
    cleared = await owner.delete(f"/api/books/{book}/asks")
    assert cleared.status_code == 204
    assert (await owner.get(f"/api/books/{book}/asks")).json() == []


async def test_the_owner_sets_whether_the_model_reads_rows(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    bob = await join("bob")
    team, _, _ = await setup(app, owner)
    await add(app, team, "bob", "member")
    assert (await owner.get(f"/api/teams/{team}")).json()["ai_reads_rows"] is False
    assert (
        await owner.post(f"/api/teams/{team}/ai-reads-rows", json={"on": True})
    ).status_code == 204
    assert (await owner.get(f"/api/teams/{team}")).json()["ai_reads_rows"] is True
    assert (
        await bob.post(f"/api/teams/{team}/ai-reads-rows", json={"on": False})
    ).status_code == 403
    assert (await owner.get(f"/api/teams/{team}")).json()["ai_reads_rows"] is True


def column(
    title: str, kind: str, options: dict[str, Any] | None = None, position: int = 0
) -> TableColumn:
    return TableColumn(
        id=uuid4(),
        table_id=uuid4(),
        title=title,
        kind=kind,
        options=options or {},
        position=position,
    )


def ctx_of(*columns: TableColumn) -> Context:
    return context_of(list(columns), ZoneInfo("UTC"))


def by_id(*columns: TableColumn) -> dict[str, TableColumn]:
    return {str(item.id): item for item in columns}


def test_values_are_said_by_kind() -> None:
    tags = column("Tags", "choices", {"choices": [{"id": "r", "name": "Red"}]})
    owners = column("Owner", "person")
    assert value_words(tags, "choices", "any_of", ["r", "gone"]) == "Red, a removed choice"
    assert value_words(owners, "person", "any_of", ["a", "b"]) == "2 chosen"
    assert value_words(tags, "choices", "empty", None) == ""
    assert value_words(column("Paid", "date"), "date", "within", "last_7_days") == "last 7 days"
    assert value_words(column("Name", "text"), "text", "is", "Ana") == '"Ana"'
    assert value_words(column("Fee", "number"), "number", "<", 5) == "5"


def test_conditions_and_groups_read_as_sentences() -> None:
    name = column("Name", "text")
    fee = column("Fee", "number")
    done = column("Done", "checkbox")
    columns = by_id(name, fee, done)
    context = ctx_of(name, fee, done)
    contains = {"column": str(name.id), "op": "contains", "value": "Ana"}
    small = {"column": str(fee.id), "op": "<", "value": 5}
    ticked = {"column": str(done.id), "op": "is", "value": True}
    unticked = {"column": str(done.id), "op": "is", "value": False}
    assert filter_words(contains, columns, context) == 'Name contains "Ana"'
    assert filter_words(ticked, columns, context) == "Done is ticked"
    assert filter_words(unticked, columns, context) == "Done is not ticked"
    nested = {"all": [contains, {"any": [small, ticked]}]}
    assert (
        filter_words(nested, columns, context)
        == 'Name contains "Ana" and (Fee is less than 5 or Done is ticked)'
    )
    assert filter_words({"all": [{"any": []}]}, columns, context) == "every row"
    assert filter_words({"all": []}, columns, context) == "every row"


def test_measures_are_named_with_their_column() -> None:
    fee = column("Fee", "number")
    columns = by_id(fee)
    assert measure_label(MeasureIn(measure="count"), columns) == "Count"
    assert measure_label(MeasureIn(measure="sum", column=fee.id), columns) == "Sum of Fee"


def test_the_query_reads_in_plain_lines() -> None:
    name = column("Name", "text")
    plan_column = column("Plan", "text")
    fee = column("Fee", "number")
    columns = by_id(name, plan_column, fee)
    context = ctx_of(name, plan_column, fee)
    answer = AskPlan(
        answerable=True,
        table=uuid4(),
        filter=None,
        sort=[SortBy(column=name.id, dir="asc"), SortBy(column=fee.id, dir="desc")],
        measures=[MeasureIn(measure="sum", column=fee.id)],
        by=plan_column.id,
        split=plan_column.id,
        step=None,
    )
    assert how_of("Members", answer, columns, context) == [
        "Table: Members.",
        "Rows: every row.",
        "Sort: Name ascending, then Fee descending.",
        "Counts: Sum of Fee.",
        "Grouped by Plan.",
        "Split by Plan.",
    ]
    dated = AskPlan(answerable=True, by=plan_column.id, step="month")
    assert how_of("Members", dated, columns, context)[-1] == "Grouped by Plan by month."


def test_the_view_draft_wraps_one_condition_and_keeps_the_sort() -> None:
    condition = {"column": str(uuid4()), "op": "is", "value": "x"}
    answer = AskPlan(answerable=True)
    assert draft_of(None, answer) == {"filter": {"all": []}, "sort": []}
    assert draft_of(condition, answer) == {"filter": {"all": [condition]}, "sort": []}
    group = {"any": [condition]}
    assert draft_of(group, answer) == {"filter": group, "sort": []}


def test_rows_for_the_model_leave_out_people_and_files() -> None:
    name = column("Name", "text")
    owner = column("Owner", "person")
    file = column("Scan", "file")
    tags = column("Tags", "choices", {"choices": [{"id": "r", "name": "Red"}]})
    columns = [name, owner, file, tags]
    context = ctx_of(*columns)
    rows = [
        RowOut(id=uuid4(), cells={str(name.id): "Ana", str(tags.id): ["r"], str(owner.id): "x"})
    ]
    text = ask_route.rows_text(columns, context, rows, ZoneInfo("UTC"))
    assert text == "Name: Ana; Tags: Red"
    assert ask_route.rows_text(columns, context, [], ZoneInfo("UTC")) == "No row matches."


def test_the_outline_lists_ids_kinds_and_choices() -> None:
    tags = column("Tags", "choices", {"choices": [{"id": "r", "name": "Red"}]})
    empty = column("Stage", "choice", {"choices": []})
    table = BookTable(id=uuid4(), book_id=uuid4(), title="Members", position=0)
    lines = outline_of([(table, [tags, empty])]).splitlines()
    assert lines == [
        f"Table {table.id}: Members",
        f"  Column {tags.id}: Tags, choices, choices: r = Red",
        f"  Column {empty.id}: Stage, choice, choices: none",
    ]
    assert outline_of([]) == "The book has no tables."


def test_the_earlier_questions_are_listed_with_their_query() -> None:
    kept = BookAsk(question="How many?", plan={"answerable": True})
    assert earlier_of([]) == "No earlier questions."
    assert earlier_of([kept]) == 'Question: How many?\nQuery: {"answerable": true}'


def test_the_prompt_holds_the_date_and_marks_the_question_as_content() -> None:
    text = ask_prompt("Who paid?", [], [], date(2026, 12, 31))
    assert "Today is 2026-12-31." in text
    assert as_content("question", "Who paid?") in text
    assert as_content("book", "The book has no tables.") in text


def test_the_model_answer_defaults_are_empty_queries() -> None:
    answer = AskPlan(answerable=False)
    assert answer.table is None and answer.sort == [] and answer.measures == []


async def add_row_to(client: AsyncClient, table: str, cells: dict[str, str]) -> None:
    made = await client.post(f"/api/tables/{table}/rows", json={"rows": [{"cells": cells}]})
    assert made.status_code == 201, made.text


async def test_email_and_phone_columns_never_reach_the_model(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    team, book, shape = await setup(app, owner)
    members = table_of(shape, "Members")
    name = column_of(shape, "Members", "Name")["id"]
    mail = await add_column(app, members, "Mail", "email")
    phone = await add_column(app, members, "Phone", "phone")
    await owner.post(f"/api/teams/{team}/ai-reads-rows", json={"on": True})
    await add_row_to(owner, members, {name: "Bo", mail: "bo@example.com", phone: "+1 415 555 0100"})
    writer = Scripted(plan(table=members), json.dumps({"sentence": "Two members."}))
    app.state.writer = writer
    assert (await ask(owner, book)).status_code == 200
    outline, rows = writer.prompts[0].messages[0].content, writer.prompts[1].messages[0].content
    assert f"Column {mail}" not in outline and f"Column {phone}" not in outline
    assert "bo@example.com" not in rows and "415 555" not in rows
    assert "Mail:" not in rows and "Phone:" not in rows


async def test_columns_hidden_in_the_first_view_never_reach_the_model(
    app: FastAPI, join: Join
) -> None:
    owner = await join("owner")
    team, book, shape = await setup(app, owner)
    members = table_of(shape, "Members")
    name = column_of(shape, "Members", "Name")["id"]
    secret = await add_column(app, members, "Secret", "text")
    async with app.state.sessions.begin() as session:
        first = await session.scalar(
            select(TableView)
            .where(TableView.table_id == UUID(members))
            .order_by(TableView.position, TableView.id)
            .limit(1)
        )
        assert first is not None
        first.options = {**first.options, "hidden": [secret]}
    await owner.post(f"/api/teams/{team}/ai-reads-rows", json={"on": True})
    await add_row_to(owner, members, {name: "Bo", secret: "classified"})
    writer = Scripted(plan(table=members), json.dumps({"sentence": "Two members."}))
    app.state.writer = writer
    assert (await ask(owner, book)).status_code == 200
    outline, rows = writer.prompts[0].messages[0].content, writer.prompts[1].messages[0].content
    assert f"Column {secret}" not in outline
    assert "classified" not in rows and "Secret:" not in rows


async def test_a_column_the_model_was_not_given_is_not_answered(app: FastAPI, join: Join) -> None:
    owner = await join("owner")
    _, book, shape = await setup(app, owner)
    members = table_of(shape, "Members")
    mail = await add_column(app, members, "Mail", "email")
    app.state.writer = Scripted(plan(table=members, sort=[{"column": mail, "dir": "asc"}]))
    body = (await ask(owner, book)).json()
    assert body["sentence"] == CANNOT
    assert body["number"] is None


async def test_one_question_is_deleted_by_its_person_and_others_are_not_found(
    app: FastAPI, join: Join
) -> None:
    owner = await join("owner")
    stranger = await join("stranger")
    _, book, shape = await setup(app, owner)
    app.state.writer = Scripted(*[plan(table=table_of(shape, "Members")) for _ in range(2)])
    await ask(owner, book, "First")
    await ask(owner, book, "Second")
    turns = (await owner.get(f"/api/books/{book}/asks")).json()
    first = turns[0]["id"]
    assert (await stranger.delete(f"/api/books/{book}/asks/{first}")).status_code == 404
    assert (await owner.delete(f"/api/books/{book}/asks/{uuid4()}")).status_code == 404
    deleted = await owner.delete(f"/api/books/{book}/asks/{first}")
    assert deleted.status_code == 204
    left = (await owner.get(f"/api/books/{book}/asks")).json()
    assert [turn["question"] for turn in left] == ["Second"]


def test_the_ids_a_plan_names_are_all_the_columns_it_uses() -> None:
    filtered, sorted_by, measured, by, split = (uuid4() for _ in range(5))
    answer = AskPlan(
        answerable=True,
        filter={"all": [{"column": str(filtered), "op": "is", "value": "x"}, {"any": []}]},
        sort=[SortBy(column=sorted_by)],
        measures=[MeasureIn(measure="sum", column=measured), MeasureIn(measure="count")],
        by=by,
        split=split,
    )
    assert ask_route.named_ids(answer) == {
        str(item) for item in (filtered, sorted_by, measured, by, split)
    }
    assert ask_route.named_ids(AskPlan(answerable=False)) == set()
