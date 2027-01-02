"""Prepare and query calls of the Borneo protocol through the HTTP door, on Postgres: the bind
variables must be a list of named values, a prepared blob must be long enough, signed by this
server and hold text this machine can parse, a query must be prepared, a schema request is not
built, and a prepare that asks for the query's plan gets the plan text."""

import hashlib
import hmac

from app.cloud.auth import server_secret
from app.cloud.data.oracle_borneo_codes import (
    ILLEGAL_ARGUMENT,
    OP_PREPARE,
    OP_QUERY,
    OPERATION_NOT_SUPPORTED,
)
from app.cloud.data.oracle_borneo_query import SELECT_OPERATION
from app.config import Settings

from .test_data_oracle_borneo import Borneo, borneo, make_users, refused  # noqa: F401

SELECT = "SELECT * FROM users WHERE id > $min"


def blob_for(settings: Settings, text: bytes) -> bytes:
    """A blob signed with this server's secret, as a prepare would make it, for any text."""
    tag = hmac.new(server_secret(settings).encode("utf-8"), text, hashlib.sha256).digest()
    return tag + text


async def prepared_blob(api: Borneo, text: str) -> bytes:
    reply = await api.op(OP_PREPARE, payload={"st": text, "qv": 4})
    return bytes(reply["pq"])


async def test_bind_variables_must_be_a_list(borneo: Borneo) -> None:
    await make_users(borneo)
    blob = await prepared_blob(borneo, SELECT)
    body = {"qv": 4, "is": True, "pq": blob, "bv": "min"}
    assert (await refused(borneo.op(OP_QUERY, payload=body))).number == ILLEGAL_ARGUMENT


async def test_a_bind_variable_needs_a_name(borneo: Borneo) -> None:
    await make_users(borneo)
    blob = await prepared_blob(borneo, SELECT)
    body = {"qv": 4, "is": True, "pq": blob, "bv": [{"l": 1}]}
    assert (await refused(borneo.op(OP_QUERY, payload=body))).number == ILLEGAL_ARGUMENT


async def test_a_bind_variable_with_a_name_sets_the_condition(borneo: Borneo) -> None:
    await make_users(borneo)
    for number in (1, 2, 3):
        await borneo.op(3, "users", {"l": {"id": number, "name": f"n{number}"}})
    blob = await prepared_blob(borneo, SELECT)
    body = {"qv": 4, "is": True, "pq": blob, "bv": [{"m": "min", "l": 2}]}
    reply = await borneo.op(OP_QUERY, payload=body)
    assert len(reply["qr"]) == 1
    assert "n3" in str(reply["qr"])


async def test_a_prepared_blob_shorter_than_its_tag_is_refused(borneo: Borneo) -> None:
    body = {"qv": 4, "is": True, "pq": b"short"}
    assert (await refused(borneo.op(OP_QUERY, payload=body))).number == ILLEGAL_ARGUMENT


async def test_a_blob_signed_for_text_that_is_not_utf8_is_refused(
    borneo: Borneo, cloud_settings: Settings
) -> None:
    blob = blob_for(cloud_settings, b"\xff\xfe\xfd")
    body = {"qv": 4, "is": True, "pq": blob}
    assert (await refused(borneo.op(OP_QUERY, payload=body))).number == ILLEGAL_ARGUMENT


async def test_a_blob_signed_for_a_statement_this_machine_cannot_parse_is_refused(
    borneo: Borneo, cloud_settings: Settings
) -> None:
    blob = blob_for(cloud_settings, b"SELEC nothing")
    body = {"qv": 4, "is": True, "pq": blob}
    assert (await refused(borneo.op(OP_QUERY, payload=body))).number == ILLEGAL_ARGUMENT


async def test_a_prepare_with_no_statement_is_refused(borneo: Borneo) -> None:
    assert (await refused(borneo.op(OP_PREPARE, payload={"qv": 4}))).number == ILLEGAL_ARGUMENT


async def test_a_prepare_that_asks_for_a_result_schema_is_not_supported(borneo: Borneo) -> None:
    await make_users(borneo)
    body = {"st": SELECT, "qv": 4, "gs": True}
    assert (await refused(borneo.op(OP_PREPARE, payload=body))).number == (OPERATION_NOT_SUPPORTED)


async def test_a_prepare_that_asks_for_the_query_plan_gets_it(borneo: Borneo) -> None:
    await make_users(borneo)
    reply = await borneo.op(OP_PREPARE, payload={"st": SELECT, "qv": 4, "gq": True})
    assert isinstance(reply["qs"], str) and reply["qs"]


async def test_a_query_sent_as_text_runs_and_returns_its_prepared_blob(borneo: Borneo) -> None:
    # The Borneo client sends an unprepared query as text, and reads the blob back from the reply.
    await make_users(borneo)
    for number in (1, 2):
        await borneo.op(3, "users", {"l": {"id": number, "name": f"n{number}"}})
    reply = await borneo.op(OP_QUERY, payload={"qv": 4, "st": "SELECT * FROM users"})
    assert len(reply["qr"]) == 2
    assert reply["n"] == "users" and reply["qo"] == SELECT_OPERATION
    assert bytes(reply["pq"]).endswith(b"SELECT * FROM users")


async def test_a_query_with_neither_text_nor_blob_is_refused(borneo: Borneo) -> None:
    body = {"qv": 4, "is": False}
    assert (await refused(borneo.op(OP_QUERY, payload=body))).number == ILLEGAL_ARGUMENT


async def test_a_query_with_no_prepared_blob_is_refused(borneo: Borneo) -> None:
    body = {"qv": 4, "is": True, "pq": 5}
    assert (await refused(borneo.op(OP_QUERY, payload=body))).number == ILLEGAL_ARGUMENT
