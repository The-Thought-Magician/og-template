"""Table calls of the Borneo protocol through the HTTP door, on Postgres: the usage of a table is an
empty record list, a table request keeps the limits and the tags it is sent, a limit or tag of the
wrong shape and an unknown capacity mode are refused, a request that is not a table statement is
refused, and an index that is not there is not found."""

import json

import pytest
from fastapi import FastAPI
from sqlalchemy import update

from app.cloud.data.oracle_borneo_codes import (
    ILLEGAL_ARGUMENT,
    NUMBERS,
    OP_GET_INDEXES,
    OP_GET_TABLE,
    OP_GET_TABLE_USAGE,
    OP_LIST_TABLES,
    OP_TABLE_REQUEST,
    OPERATION_NOT_SUPPORTED,
)
from app.models import CloudKey

from .test_data_oracle_borneo import KEY, Borneo, borneo, make_users, refused  # noqa: F401

LIMITS = {"ru": 10, "wu": 10, "sg": 1, "mo": 1}


async def test_the_usage_of_a_table_is_its_name_with_no_records(borneo: Borneo) -> None:
    await make_users(borneo)
    usage = await borneo.op(OP_GET_TABLE_USAGE, "users")
    assert usage == {"e": 0, "n": "users", "li": -1, "tu": []}


async def test_a_list_with_a_start_that_is_not_a_number_is_refused(borneo: Borneo) -> None:
    refusal = await refused(borneo.op(OP_LIST_TABLES, payload={"ls": "first"}))
    assert refusal.number == ILLEGAL_ARGUMENT


async def test_a_table_request_keeps_the_limits_and_the_defined_tags_it_sends(
    borneo: Borneo,
) -> None:
    tags = {"ns": {"owner": "ops"}}
    await borneo.op(
        15,
        payload={
            "st": "CREATE TABLE lim (id INTEGER, PRIMARY KEY (id))",
            "lm": LIMITS,
            "dt": json.dumps(tags),
        },
    )
    got = await borneo.op(OP_GET_TABLE, "lim")
    assert got["lm"]["ru"] == 10 and got["lm"]["mo"] == 1
    assert json.loads(got["dt"]) == tags


async def test_table_limits_that_are_not_a_map_are_refused(borneo: Borneo) -> None:
    refusal = await refused(
        borneo.op(
            OP_TABLE_REQUEST,
            payload={"st": "CREATE TABLE bad1 (id INTEGER, PRIMARY KEY (id))", "lm": "big"},
        )
    )
    assert refusal.number == ILLEGAL_ARGUMENT


async def test_a_capacity_mode_this_machine_does_not_know_is_refused(borneo: Borneo) -> None:
    for mode in (9, True):
        payload = {
            "st": "CREATE TABLE bad2 (id INTEGER, PRIMARY KEY (id))",
            "lm": {"mo": mode},
        }
        refusal = await refused(borneo.op(OP_TABLE_REQUEST, payload=payload))
        assert refusal.number == ILLEGAL_ARGUMENT


async def test_defined_tags_must_be_a_json_object_sent_as_text(borneo: Borneo) -> None:
    for tags in (5, "{", "[1]"):
        payload = {"st": "CREATE TABLE bad3 (id INTEGER, PRIMARY KEY (id))", "dt": tags}
        refusal = await refused(borneo.op(OP_TABLE_REQUEST, payload=payload))
        assert refusal.number == ILLEGAL_ARGUMENT


async def test_a_table_request_with_no_statement_is_refused(borneo: Borneo) -> None:
    refusal = await refused(borneo.op(OP_TABLE_REQUEST, payload={}))
    assert refusal.number == ILLEGAL_ARGUMENT


async def test_a_statement_that_is_not_a_table_statement_is_not_supported(
    borneo: Borneo,
) -> None:
    await make_users(borneo)
    refusal = await refused(borneo.op(OP_TABLE_REQUEST, payload={"st": "SELECT * FROM users"}))
    assert refusal.number == OPERATION_NOT_SUPPORTED


async def test_an_index_that_is_not_on_the_table_is_not_found(borneo: Borneo) -> None:
    await make_users(borneo)
    refusal = await refused(borneo.op(OP_GET_INDEXES, "users", {"m": "nope"}))
    assert refusal.number == NUMBERS["IndexNotFound"]


async def test_a_table_request_with_only_a_capacity_mode_keeps_that_mode(borneo: Borneo) -> None:
    await borneo.op(
        OP_TABLE_REQUEST,
        payload={"st": "CREATE TABLE odm (id INTEGER, PRIMARY KEY (id))", "lm": {"mo": 2}},
    )
    got = await borneo.op(OP_GET_TABLE, "odm")
    assert got["lm"]["mo"] == 2


async def test_a_key_whose_table_prefix_is_not_text_lists_no_tables(
    borneo: Borneo, cloud: FastAPI
) -> None:
    await make_users(borneo)
    async with cloud.state.sessions.begin() as session:
        await session.execute(
            update(CloudKey).where(CloudKey.id == KEY).values(settings={"table_prefix": 5})
        )
    listed = await borneo.op(OP_LIST_TABLES, payload={"ls": 0, "lx": 10})
    assert listed["tb"] == []


async def test_a_table_request_with_only_read_units_keeps_them(borneo: Borneo) -> None:
    await borneo.op(
        OP_TABLE_REQUEST,
        payload={"st": "CREATE TABLE ru_only (id INTEGER, PRIMARY KEY (id))", "lm": {"ru": 7}},
    )
    got = await borneo.op(OP_GET_TABLE, "ru_only")
    assert got["lm"]["ru"] == 7


@pytest.mark.parametrize("limits", [{"ru": "many"}, {"wu": [1]}, {"sg": {"x": 1}}])
async def test_a_table_limit_that_is_not_a_number_is_refused(borneo: Borneo, limits: dict) -> None:
    payload = {"st": "CREATE TABLE badlim (id INTEGER, PRIMARY KEY (id))", "lm": limits}
    refusal = await refused(borneo.op(OP_TABLE_REQUEST, payload=payload))
    assert refusal.number == ILLEGAL_ARGUMENT
