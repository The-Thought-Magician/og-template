"""The Borneo client's protocol through the HTTP door, against Postgres: tables, rows, conditions,
write batches, multi-delete, queries with pages, and each refusal by its client error number.
Two writers run at once where a race could show, and exactly one of them may win.

The requests are NSON, signed as the cloud's signature asks. No cloud and no client library is used.
"""

import asyncio
import struct
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.data import tables_oracle  # noqa: F401  (registers the tables on the shared Base)
from app.cloud.data.oracle_nson import decode, encode

from .secrets_support import body_digest, http_date, oci_signature, rsa_pair, store_key

BORNEO_PATH = "/V2/nosql/data"
TENANCY = "ocid1.tenancy.oc1..aaa"
KEY = f"{TENANCY}/ocid1.user.oc1..bbb/aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:66:77:88:99"
LIMITED = f"{TENANCY}/ocid1.user.oc1..ccc/aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:66:77:88:99"
COMPARTMENT = "ocid1.compartment.oc1..comp"
MESSAGE = "application/octet-stream"
NAMES = ["(request-target)", "date", "host", "content-length", "content-type", "x-content-sha256"]


class Refusal(Exception):
    def __init__(self, number: int, sentence: str) -> None:
        super().__init__(number, sentence)
        self.number = number
        self.sentence = sentence


@dataclass
class Borneo:
    http: httpx.AsyncClient
    private: Any
    key: str

    async def raw(
        self,
        body: bytes,
        *,
        method: str = "POST",
        key: str | None = None,
        sign: bool = True,
        compartment: str | None = COMPARTMENT,
        body_signed: bool = True,
    ) -> httpx.Response:
        headers = {"content-type": MESSAGE}
        if compartment is not None:
            headers["x-nosql-compartment-id"] = compartment
        if sign:
            headers |= self.signed(method, BORNEO_PATH, body, key or self.key, body_signed)
        return await self.http.request(method, BORNEO_PATH, content=body, headers=headers)

    def signed(
        self, method: str, target: str, body: bytes, key: str, body_signed: bool = True
    ) -> dict[str, str]:
        values = {"date": http_date(datetime.now(UTC)), "host": "test"}
        names = NAMES
        if body_signed:
            values |= {
                "content-length": str(len(body)),
                "content-type": MESSAGE,
                "x-content-sha256": body_digest(body),
            }
        else:
            names = ["(request-target)", "date", "host"]
        lines = [("(request-target)", f"{method.lower()} {target}")]
        lines += [(name, values[name]) for name in names[1:]]
        params = (
            f'version="1",keyId="{key}",algorithm="rsa-sha256",headers="{" ".join(names)}",'
            f'signature="{oci_signature(self.private, lines)}"'
        )
        return values | {"authorization": f"Signature {params}"}

    async def op(
        self,
        code: int,
        table: str | None = None,
        payload: dict[str, Any] | None = None,
        *,
        version: int = 4,
        serial: int = 4,
        compartment: str | None = COMPARTMENT,
        body_signed: bool = True,
    ) -> dict[str, Any]:
        header: dict[str, Any] = {"v": version, "o": code, "t": 5000}
        if table is not None:
            header["n"] = table
        body = struct.pack(">h", serial) + encode({"h": header, "p": payload or {}})
        response = await self.raw(body, compartment=compartment, body_signed=body_signed)
        assert response.status_code == 200
        message = decode(response.content)
        assert isinstance(message, dict)
        if message.get("e"):
            raise Refusal(message["e"], message.get("x", ""))
        return message


async def refused(work: Any) -> Refusal:
    with pytest.raises(Refusal) as caught:
        await work
    return caught.value


@pytest.fixture
async def borneo(cloud: FastAPI, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Borneo]:
    """A key that may use every table, and the client that signs with it. The Oracle door is on."""
    monkeypatch.setenv("ORACLE_NOSQL_ENABLED", "true")
    private, public = rsa_pair()
    await store_key(
        cloud, id=KEY, cloud="oracle", public_key=public, queue_prefix="", group_prefix="",
        settings={"table_prefix": ""},
    )  # fmt: skip
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(cloud), base_url="http://test"
    ) as http:
        yield Borneo(http, private, KEY)


async def make_users(api: Borneo) -> None:
    await api.op(
        15, payload={"st": "CREATE TABLE users (id INTEGER, name STRING, PRIMARY KEY (id))"}
    )


async def test_a_table_is_made_read_listed_and_dropped(borneo: Borneo) -> None:
    made = await borneo.op(
        15, payload={"st": "CREATE TABLE users (id INTEGER, name STRING, PRIMARY KEY (id))"}
    )
    assert made["n"] == "users"
    assert made["as"] == 0
    got = await borneo.op(11, "users")
    assert got["n"] == "users" and isinstance(got["ac"], str)
    listed = await borneo.op(14, payload={"ls": 0, "lx": 10})
    assert "users" in listed["tb"]
    dropped = await borneo.op(15, payload={"st": "DROP TABLE users"})
    assert dropped["as"] == 2
    assert (await refused(borneo.op(11, "users"))).number == 2


async def test_a_row_is_put_read_and_deleted_with_its_version(borneo: Borneo) -> None:
    await make_users(borneo)
    put = await borneo.op(3, "users", {"l": {"id": 1, "name": "ann"}, "rr": True})
    version = put["rv"]
    got = await borneo.op(2, "users", {"k": {"id": 1}})
    assert got["r"]["l"] == {"id": 1, "name": "ann"}
    assert got["r"]["rv"] == version
    again = await borneo.op(4, "users", {"l": {"id": 1, "name": "bob"}, "rr": True})
    assert "rv" not in again and "ri" in again
    stale = await borneo.op(1, "users", {"k": {"id": 1}, "rv": b"row-99"})
    assert stale["ss"] is False
    removed = await borneo.op(0, "users", {"k": {"id": 1}})
    assert removed["ss"] is True
    assert "r" not in await borneo.op(2, "users", {"k": {"id": 1}})


async def test_two_writers_at_once_only_one_creates_the_row(borneo: Borneo) -> None:
    await make_users(borneo)
    first, second = await asyncio.gather(
        borneo.op(4, "users", {"l": {"id": 7, "name": "a"}}),
        borneo.op(4, "users", {"l": {"id": 7, "name": "b"}}),
    )
    assert ("rv" in first) + ("rv" in second) == 1


async def test_two_writers_with_one_version_only_one_wins(borneo: Borneo) -> None:
    await make_users(borneo)
    version = (await borneo.op(3, "users", {"l": {"id": 1, "name": "x"}}))["rv"]
    first, second = await asyncio.gather(
        borneo.op(6, "users", {"l": {"id": 1, "name": "y"}, "rv": version}),
        borneo.op(6, "users", {"l": {"id": 1, "name": "z"}, "rv": version}),
    )
    assert ("rv" in first) + ("rv" in second) == 1


async def test_a_write_batch_that_aborts_leaves_nothing(borneo: Borneo) -> None:
    await make_users(borneo)
    reply = await borneo.op(
        9,
        "users",
        {
            "no": 2,
            "os": [
                {"o": 3, "l": {"id": 2, "name": "a"}, "rr": False, "a": False},
                {"o": 6, "l": {"id": 3, "name": "b"}, "rv": b"row-404", "a": True},
            ],
        },
    )
    assert reply["wf"]["wi"] == 1
    assert "r" not in await borneo.op(2, "users", {"k": {"id": 2}})


async def test_a_write_batch_that_succeeds_reports_each_operation(borneo: Borneo) -> None:
    await make_users(borneo)
    reply = await borneo.op(
        9,
        "users",
        {
            "no": 2,
            "os": [{"o": 3, "l": {"id": 1, "name": "a"}}, {"o": 3, "l": {"id": 2, "name": "b"}}],
        },
    )
    assert len(reply["ws"]) == 2
    assert all(result["ss"] for result in reply["ws"])


async def test_multi_delete_removes_one_shard_key_and_keeps_the_rest(borneo: Borneo) -> None:
    await borneo.op(
        15,
        payload={"st": "CREATE TABLE logs (k STRING, seq INTEGER, PRIMARY KEY (SHARD (k), seq))"},
    )
    for k, seq in (("a", 1), ("a", 2), ("b", 1)):
        await borneo.op(3, "logs", {"l": {"k": k, "seq": seq}})
    reply = await borneo.op(10, "logs", {"k": {"k": "a"}})
    assert reply["nd"] == 2
    assert "r" in await borneo.op(2, "logs", {"k": {"k": "b", "seq": 1}})


async def test_a_query_is_prepared_and_paged_by_its_token(borneo: Borneo) -> None:
    await make_users(borneo)
    for number in (1, 2, 3):
        await borneo.op(3, "users", {"l": {"id": number, "name": f"n{number}"}})
    prepared = await borneo.op(8, payload={"st": "SELECT * FROM users", "qv": 4})
    assert prepared["n"] == "users"
    first = await borneo.op(7, payload={"qv": 4, "is": True, "pq": prepared["pq"], "nl": 2})
    assert len(first["qr"]) == 2 and first["re"] is True
    second = await borneo.op(
        7, payload={"qv": 4, "is": True, "pq": prepared["pq"], "ck": first["ck"]}
    )
    assert len(second["qr"]) == 1 and second["re"] is False


async def test_an_index_is_made_read_and_dropped(borneo: Borneo) -> None:
    await make_users(borneo)
    await borneo.op(15, payload={"st": "CREATE INDEX name_ix ON users (name)"})
    found = await borneo.op(12, "users", {"m": "name_ix"})
    assert found["ix"][0]["m"] == "name_ix"
    await borneo.op(15, payload={"st": "DROP INDEX name_ix ON users"})
    assert await borneo.op(12, "users", {}) == {"e": 0, "ix": []}


async def test_a_failed_refusal_keeps_the_rest_of_the_transaction(borneo: Borneo) -> None:
    await make_users(borneo)
    await borneo.op(3, "users", {"l": {"id": 1, "name": "kept"}})
    assert (await refused(borneo.op(3, "users", {"l": {"id": 2, "nope": 1}}))).number == 4
    assert (await borneo.op(2, "users", {"k": {"id": 1}}))["r"]["l"]["name"] == "kept"


@pytest.mark.parametrize(
    ("code", "number"),
    [(16, 21), (17, 21), (18, 21), (23, 21), (24, 21), (33, 21), (34, 21), (35, 21), (99, 1)],
)
async def test_an_op_this_machine_does_not_run_is_refused_by_number(
    borneo: Borneo, code: int, number: int
) -> None:
    assert (await refused(borneo.op(code, "users", {}))).number == number


async def test_an_old_serial_version_is_refused_as_unsupported(borneo: Borneo) -> None:
    assert (await refused(borneo.op(2, "users", {}, serial=3))).number == 24


async def test_an_old_header_version_is_refused_as_unsupported(borneo: Borneo) -> None:
    assert (await refused(borneo.op(2, "users", {}, version=3))).number == 24


async def test_a_query_version_this_machine_lacks_is_refused(borneo: Borneo) -> None:
    await make_users(borneo)
    prepared = await borneo.op(8, payload={"st": "SELECT * FROM users", "qv": 4})
    refusal = await refused(borneo.op(7, payload={"qv": 2, "is": True, "pq": prepared["pq"]}))
    assert refusal.number == 27


async def test_a_query_with_a_forged_prepared_blob_is_refused(borneo: Borneo) -> None:
    await make_users(borneo)
    forged = b"x" * 40 + b"SELECT * FROM users"
    refusal = await refused(borneo.op(7, payload={"qv": 4, "is": True, "pq": forged}))
    assert refusal.number == 4


async def test_an_option_this_machine_does_not_build_is_refused(borneo: Borneo) -> None:
    await make_users(borneo)
    assert (await refused(borneo.op(3, "users", {"l": {"id": 1}, "ec": True}))).number == 21
    assert (await refused(borneo.op(3, "users", {"l": {"id": 1}, "ut": True}))).number == 21
    assert (await refused(borneo.op(3, "users", {"l": {"id": 1}, "tt": "3 HOURS"}))).number == 21


async def test_a_table_statement_with_no_key_is_refused_in_a_sentence(borneo: Borneo) -> None:
    refusal = await refused(borneo.op(15, payload={"st": "CREATE TABLE bad (a INTEGER)"}))
    assert refusal.number == 4
    assert refusal.sentence


async def test_a_key_that_names_no_column_is_refused(borneo: Borneo) -> None:
    await make_users(borneo)
    assert (await refused(borneo.op(2, "users", {"k": {"nope": 1}}))).number == 4


async def test_a_call_with_no_compartment_is_refused(borneo: Borneo) -> None:
    await make_users(borneo)
    assert (await refused(borneo.op(14, payload={}, compartment=None))).number == 4


async def test_a_garbage_body_is_refused_as_a_bad_message(borneo: Borneo) -> None:
    response = await borneo.raw(b"\x00\x04" + b"\xff\xff\xff")
    assert response.status_code == 200
    body = decode(response.content)
    assert isinstance(body, dict)
    assert body["e"] == 17


async def test_a_get_on_the_protocol_path_is_refused_with_405(borneo: Borneo) -> None:
    response = await borneo.raw(b"", method="GET")
    assert response.status_code == 405


async def test_a_list_whose_body_is_left_out_of_the_signature_is_answered(borneo: Borneo) -> None:
    # The Borneo client signs a data call without its body headers, and the door must answer it.
    await make_users(borneo)
    listed = await borneo.op(14, payload={"ls": 0, "lx": 10}, body_signed=False)
    assert "users" in listed["tb"]


async def test_a_list_with_a_size_of_zero_gets_the_default_page(borneo: Borneo) -> None:
    # The Borneo client sends a list size of 0 when the caller names none, and 0 means the default.
    await make_users(borneo)
    listed = await borneo.op(14, payload={"ls": 0, "lx": 0})
    assert "users" in listed["tb"]


async def test_a_signed_body_header_that_does_not_match_the_body_is_refused(
    borneo: Borneo,
) -> None:
    # A body left out of the signature is optional, but one that is signed must still match.
    body = struct.pack(">h", 4) + encode({"h": {"v": 4, "o": 14, "t": 5000}, "p": {"ls": 0}})
    other = struct.pack(">h", 4) + encode({"h": {"v": 4, "o": 14, "t": 5000}, "p": {"ls": 1}})
    headers = {"content-type": MESSAGE, "x-nosql-compartment-id": COMPARTMENT}
    headers |= borneo.signed("POST", BORNEO_PATH, other, borneo.key)
    response = await borneo.http.request("POST", BORNEO_PATH, content=body, headers=headers)
    assert response.status_code == 401


async def test_an_unsigned_call_is_refused(borneo: Borneo) -> None:
    response = await borneo.raw(struct.pack(">h", 4) + encode({"h": {"v": 4, "o": 14}}), sign=False)
    assert response.status_code >= 400


async def test_a_limited_key_does_not_see_other_tables(
    cloud: FastAPI, borneo: Borneo, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_users(borneo)
    private, public = rsa_pair()
    await store_key(
        cloud, id=LIMITED, cloud="oracle", public_key=public, queue_prefix="app-",
        group_prefix="app-", settings={"table_prefix": "app_"},
    )  # fmt: skip
    limited = Borneo(borneo.http, private, LIMITED)
    assert (await refused(limited.op(11, "users"))).number == 2
    assert "users" not in (await limited.op(14, payload={"ls": 0, "lx": 10}))["tb"]
