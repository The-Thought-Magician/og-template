"""Row calls of the Borneo protocol through the HTTP door, on Postgres: a conditional put needs its
version, a version or a time to live of the wrong type is refused, a row with a time to live tells
its expiry, a write batch checks its count, its size and each entry, a batch delete removes its row,
and a multi-delete checks its key and its range, and pages through more rows than one call deletes.
"""

from app.cloud.data.oracle_borneo_codes import (
    ILLEGAL_ARGUMENT,
    OP_DELETE,
    OP_GET,
    OP_MULTI_DELETE,
    OP_PUT,
    OP_PUT_IF_VERSION,
    OP_WRITE_MULTIPLE,
    OPERATION_NOT_SUPPORTED,
)

from .test_data_oracle_borneo import Borneo, borneo, make_users, refused  # noqa: F401

BATCH_ERROR = 7
PAIRS = "CREATE TABLE logs (k STRING, seq INTEGER, PRIMARY KEY (SHARD (k), seq))"


async def put_logs(api: Borneo, rows: list[tuple[str, int]]) -> None:
    for k, seq in rows:
        await api.op(OP_PUT, "logs", {"l": {"k": k, "seq": seq}})


async def test_a_conditional_put_without_a_version_is_refused(borneo: Borneo) -> None:
    await make_users(borneo)
    body = {"l": {"id": 1, "name": "ada"}}
    assert (await refused(borneo.op(OP_PUT_IF_VERSION, "users", body))).number == ILLEGAL_ARGUMENT


async def test_a_version_that_is_not_bytes_is_refused(borneo: Borneo) -> None:
    await make_users(borneo)
    body = {"l": {"id": 1, "name": "ada"}, "rv": 5}
    assert (await refused(borneo.op(OP_PUT, "users", body))).number == ILLEGAL_ARGUMENT


async def test_a_version_that_is_not_text_bytes_is_refused(borneo: Borneo) -> None:
    await make_users(borneo)
    body = {"l": {"id": 1, "name": "ada"}, "rv": b"\xff\xfe"}
    assert (await refused(borneo.op(OP_PUT, "users", body))).number == ILLEGAL_ARGUMENT


async def test_a_time_to_live_that_is_not_text_is_refused(borneo: Borneo) -> None:
    await make_users(borneo)
    body = {"l": {"id": 1, "name": "ada"}, "tt": 5}
    assert (await refused(borneo.op(OP_PUT, "users", body))).number == ILLEGAL_ARGUMENT


async def test_a_put_whose_value_is_not_a_map_is_refused(borneo: Borneo) -> None:
    await make_users(borneo)
    assert (await refused(borneo.op(OP_PUT, "users", {"l": 5}))).number == ILLEGAL_ARGUMENT


async def test_a_key_that_is_not_a_map_is_refused(borneo: Borneo) -> None:
    await make_users(borneo)
    assert (await refused(borneo.op(OP_GET, "users", {"k": 5}))).number == ILLEGAL_ARGUMENT


async def test_a_row_with_a_time_to_live_reports_when_it_expires(borneo: Borneo) -> None:
    await make_users(borneo)
    await borneo.op(OP_PUT, "users", {"l": {"id": 1, "name": "ada"}, "tt": "2 DAYS"})
    got = await borneo.op(OP_GET, "users", {"k": {"id": 1}})
    assert "xp" in got["r"]


async def test_a_put_with_an_identity_cache_size_is_refused_as_not_built(borneo: Borneo) -> None:
    await make_users(borneo)
    body = {"l": {"id": 1, "name": "ada"}, "ic": 5}
    refusal = await refused(borneo.op(OP_PUT, "users", body))
    assert refusal.number == OPERATION_NOT_SUPPORTED


async def test_a_batch_without_its_operation_list_is_refused(borneo: Borneo) -> None:
    await make_users(borneo)
    assert (await refused(borneo.op(OP_WRITE_MULTIPLE, "users", {"no": 0}))).number == (
        ILLEGAL_ARGUMENT
    )


async def test_a_batch_whose_count_does_not_match_is_refused(borneo: Borneo) -> None:
    await make_users(borneo)
    entry = {"o": OP_PUT, "l": {"id": 1, "name": "ada"}}
    body = {"os": [entry], "no": 2}
    assert (await refused(borneo.op(OP_WRITE_MULTIPLE, "users", body))).number == ILLEGAL_ARGUMENT


async def test_a_batch_over_the_operation_limit_is_refused_with_its_own_number(
    borneo: Borneo,
) -> None:
    await make_users(borneo)
    entries = [{"o": OP_PUT, "l": {"id": n, "name": "x"}} for n in range(51)]
    refusal = await refused(borneo.op(OP_WRITE_MULTIPLE, "users", {"os": entries, "no": 51}))
    assert refusal.number == BATCH_ERROR


async def test_a_batch_entry_that_is_not_a_map_is_refused(borneo: Borneo) -> None:
    await make_users(borneo)
    refusal = await refused(borneo.op(OP_WRITE_MULTIPLE, "users", {"os": [5], "no": 1}))
    assert refusal.number == ILLEGAL_ARGUMENT


async def test_a_batch_entry_whose_table_name_is_not_text_is_refused(borneo: Borneo) -> None:
    await make_users(borneo)
    entry = {"n": 5, "o": OP_PUT, "l": {"id": 1, "name": "ada"}}
    refusal = await refused(borneo.op(OP_WRITE_MULTIPLE, "users", {"os": [entry], "no": 1}))
    assert refusal.number == ILLEGAL_ARGUMENT


async def test_a_batch_entry_that_is_not_a_write_is_refused(borneo: Borneo) -> None:
    await make_users(borneo)
    entry = {"o": OP_GET, "k": {"id": 1}}
    refusal = await refused(borneo.op(OP_WRITE_MULTIPLE, "users", {"os": [entry], "no": 1}))
    assert refusal.number == ILLEGAL_ARGUMENT


async def test_a_batch_delete_removes_its_row_and_reports_it(borneo: Borneo) -> None:
    await make_users(borneo)
    await borneo.op(OP_PUT, "users", {"l": {"id": 1, "name": "ada"}})
    entries = [{"o": OP_DELETE, "k": {"id": 1}}]
    reply = await borneo.op(OP_WRITE_MULTIPLE, "users", {"os": entries, "no": 1})
    assert reply["ws"][0]["ss"] is True
    assert "r" not in await borneo.op(OP_GET, "users", {"k": {"id": 1}})


async def test_a_multi_delete_key_must_hold_some_but_not_all_of_the_key(borneo: Borneo) -> None:
    await borneo.op(15, payload={"st": PAIRS})
    await put_logs(borneo, [("a", 1)])
    empty = await refused(borneo.op(OP_MULTI_DELETE, "logs", {"k": {}}))
    whole = await refused(borneo.op(OP_MULTI_DELETE, "logs", {"k": {"k": "a", "seq": 1}}))
    assert empty.number == ILLEGAL_ARGUMENT
    assert whole.number == ILLEGAL_ARGUMENT


async def test_a_multi_delete_key_must_name_the_first_columns(borneo: Borneo) -> None:
    await borneo.op(15, payload={"st": PAIRS})
    await put_logs(borneo, [("a", 1)])
    later = await refused(borneo.op(OP_MULTI_DELETE, "logs", {"k": {"seq": 1}}))
    assert later.number == ILLEGAL_ARGUMENT


async def test_a_multi_delete_range_must_be_a_map_on_the_next_column(borneo: Borneo) -> None:
    await borneo.op(15, payload={"st": PAIRS})
    await put_logs(borneo, [("a", 1)])
    not_a_map = {"k": {"k": "a"}, "rg": 5}
    wrong_column = {"k": {"k": "a"}, "rg": {"rp": "k", "s": {"l": "a"}}}
    no_value = {"k": {"k": "a"}, "rg": {"rp": "seq", "s": {"x": 1}}}
    for body in (not_a_map, wrong_column, no_value):
        assert (await refused(borneo.op(OP_MULTI_DELETE, "logs", body))).number == (
            ILLEGAL_ARGUMENT
        )


async def test_a_multi_delete_range_deletes_only_the_rows_between_its_ends(
    borneo: Borneo,
) -> None:
    await borneo.op(15, payload={"st": PAIRS})
    await put_logs(borneo, [("a", n) for n in range(1, 5)])
    body = {
        "k": {"k": "a"},
        "rg": {"rp": "seq", "s": {"l": 1, "in": False}, "e": {"l": 4, "in": False}},
    }
    reply = await borneo.op(OP_MULTI_DELETE, "logs", body)
    assert reply["nd"] == 2
    assert "r" in await borneo.op(OP_GET, "logs", {"k": {"k": "a", "seq": 1}})
    assert "r" in await borneo.op(OP_GET, "logs", {"k": {"k": "a", "seq": 4}})
    assert "r" not in await borneo.op(OP_GET, "logs", {"k": {"k": "a", "seq": 2}})


async def test_a_multi_delete_range_with_only_a_start_keeps_the_rows_below_it(
    borneo: Borneo,
) -> None:
    await borneo.op(15, payload={"st": PAIRS})
    await put_logs(borneo, [("a", n) for n in range(1, 4)])
    body = {"k": {"k": "a"}, "rg": {"rp": "seq", "s": {"l": 2}}}
    assert (await borneo.op(OP_MULTI_DELETE, "logs", body))["nd"] == 2
    assert "r" in await borneo.op(OP_GET, "logs", {"k": {"k": "a", "seq": 1}})


async def test_a_multi_delete_of_more_rows_than_one_call_deletes_pages_by_token(
    borneo: Borneo,
) -> None:
    await borneo.op(15, payload={"st": PAIRS})
    rows = [("big", n) for n in range(1, 1002)]
    for start in range(0, len(rows), 50):
        batch = [{"o": OP_PUT, "l": {"k": k, "seq": n}} for k, n in rows[start : start + 50]]
        await borneo.op(OP_WRITE_MULTIPLE, "logs", {"os": batch, "no": len(batch)})
    first = await borneo.op(OP_MULTI_DELETE, "logs", {"k": {"k": "big"}})
    assert first["nd"] == 1000 and "ck" in first
    second = await borneo.op(OP_MULTI_DELETE, "logs", {"k": {"k": "big"}, "ck": first["ck"]})
    assert second["nd"] == 1 and "ck" not in second
