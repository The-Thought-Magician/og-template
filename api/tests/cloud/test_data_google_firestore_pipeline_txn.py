"""Pipelines inside a transaction, through the HTTP door: a new or an open transaction, the reads
a pipeline keeps for its commit, the write stages (delete and update) with autoCommitTransaction,
and each refusal of that rule."""

from .data_google_support import DB, Google, google, google_on  # noqa: F401
from .test_data_google_pipeline import USERS, fn, mapped, num, ref, seed

EXECUTE = f"/v1/{DB}/documents:executePipeline"
COLLECTION = [{"name": "collection", "args": [{"referenceValue": "/users"}]}]


def body(stages: list[dict], **extra: object) -> dict:
    return {"structuredPipeline": {"pipeline": {"stages": stages}}, **extra}


async def answer(google: Google, payload: dict) -> list[dict]:
    return await google.ok("POST", EXECUTE, payload)


async def test_a_new_read_only_transaction_is_answered_with_its_token(google: Google) -> None:
    await seed(google)
    first = await answer(google, body(COLLECTION, newTransaction={"readOnly": {}}))
    assert first[0]["transaction"]
    assert len(first[0]["results"]) == 4


async def test_a_new_read_write_transaction_conflicts_with_a_later_commit(google: Google) -> None:
    """The reads of a pipeline in a read-write transaction are checked at its commit: a document it
    read, changed since, is refused with ABORTED. The second call reads another document, so that
    it does not read the changed one again."""
    await seed(google)
    opened = await answer(
        google,
        body(
            COLLECTION + [{"name": "where", "args": [fn("equal", ref("n"), num(1))]}],
            newTransaction={"readWrite": {}},
        ),
    )
    token = opened[0]["transaction"]
    await google.ok(
        "POST",
        f"/v1/{DB}/documents:commit",
        {"writes": [{"update": {"name": f"{USERS}/p1", "fields": {"n": num(99)}}}]},
    )
    other = [{"name": "documents", "args": [{"referenceValue": f"{USERS}/p2"}]}]
    assert (
        await google.refused(
            "POST", EXECUTE, body(other, transaction=token, autoCommitTransaction=True)
        )
        == "ABORTED"
    )


async def test_an_update_stage_is_written_at_the_end_of_the_transaction(google: Google) -> None:
    await seed(google)
    await answer(
        google,
        body(
            COLLECTION
            + [
                {"name": "where", "args": [fn("equal", ref("n"), num(1))]},
                {"name": "update", "args": [mapped(n=fn("add", ref("n"), num(10)))]},
            ],
            newTransaction={"readWrite": {}},
            autoCommitTransaction=True,
        ),
    )
    after = await google.ok("GET", f"/v1/{USERS}/p1")
    assert after["fields"]["n"] == num(11)


async def test_a_delete_stage_removes_the_documents_it_reached(google: Google) -> None:
    await seed(google)
    await answer(
        google,
        body(
            COLLECTION
            + [
                {"name": "where", "args": [fn("equal", ref("n"), num(2))]},
                {"name": "delete", "args": []},
            ],
            newTransaction={"readWrite": {}},
            autoCommitTransaction=True,
        ),
    )
    assert await google.refused("GET", f"/v1/{USERS}/p2") == "NOT_FOUND"
    assert (await google.ok("GET", f"/v1/{USERS}/p1"))["fields"]["n"] == num(1)


async def test_a_write_stage_inside_an_open_transaction_is_applied_on_its_auto_commit(
    google: Google,
) -> None:
    await seed(google)
    opened = await answer(google, body(COLLECTION, newTransaction={"readWrite": {}}))
    token = opened[0]["transaction"]
    await answer(
        google,
        body(
            COLLECTION
            + [
                {"name": "where", "args": [fn("equal", ref("n"), num(3))]},
                {"name": "delete", "args": []},
            ],
            transaction=token,
            autoCommitTransaction=True,
        ),
    )
    assert await google.refused("GET", f"/v1/{USERS}/p3") == "NOT_FOUND"


async def test_a_write_stage_needs_a_read_write_transaction_and_auto_commit(
    google: Google,
) -> None:
    await seed(google)
    writes = COLLECTION + [{"name": "delete", "args": []}]
    assert await google.refused("POST", EXECUTE, body(writes)) == "INVALID_ARGUMENT"
    assert (
        await google.refused("POST", EXECUTE, body(writes, newTransaction={"readWrite": {}}))
        == "INVALID_ARGUMENT"
    )
    assert (
        await google.refused(
            "POST",
            EXECUTE,
            body(writes, newTransaction={"readOnly": {}}, autoCommitTransaction=True),
        )
        == "INVALID_ARGUMENT"
    )


async def test_auto_commit_needs_a_transaction(google: Google) -> None:
    await seed(google)
    assert (
        await google.refused("POST", EXECUTE, body(COLLECTION, autoCommitTransaction=True))
        == "INVALID_ARGUMENT"
    )


async def test_a_union_takes_no_write_stage(google: Google) -> None:
    await seed(google)
    other = {
        "pipelineValue": {
            "stages": [
                {"name": "collection", "args": [{"referenceValue": "/pets"}]},
                {"name": "delete", "args": []},
            ]
        }
    }
    assert (
        await google.refused(
            "POST",
            EXECUTE,
            body(
                COLLECTION + [{"name": "union", "args": [other]}],
                newTransaction={"readWrite": {}},
                autoCommitTransaction=True,
            ),
        )
        == "INVALID_ARGUMENT"
    )


async def test_a_pipeline_reads_a_transaction_it_was_given(google: Google) -> None:
    await seed(google)
    opened = await answer(google, body(COLLECTION, newTransaction={"readWrite": {}}))
    token = opened[0]["transaction"]
    again = await answer(google, body(COLLECTION, transaction=token))
    assert len(again[0]["results"]) == 4
    assert "transaction" not in again[0]
    assert (
        await google.refused(
            "POST", EXECUTE, body(COLLECTION, transaction="bm90LWEtdHJhbnNhY3Rpb24=")
        )
        == "INVALID_ARGUMENT"
    )
