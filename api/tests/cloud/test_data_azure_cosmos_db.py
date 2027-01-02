"""Cosmos accounts, databases and containers through the HTTP door to the database: the account
read, the databases and the key's name prefix, the containers and their partition keys, and the
calls that are refused by name. No network is used.
"""

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings

from .data_azure_support import ACCOUNT, Master, cosmos_key, door

COLLS = "/dbs/d1/colls"
ONE_PATH = {"paths": ["/pk"], "kind": "Hash", "version": 2}


@pytest.fixture
async def cosmos(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Master]:
    monkeypatch.setenv("AZURE_COSMOS_ENABLED", "true")
    key = await cosmos_key(cloud, cloud_settings, ACCOUNT)
    async with door(cloud) as http:
        client = Master(http, key, ACCOUNT)
        made = await client.call("POST", "/dbs", {"id": "d1"})
        assert made.status_code == 201, made.text
        yield client


def message(response: httpx.Response) -> str:
    return response.json()["message"]


async def make_container(client: Master, name: str, partition: object = ONE_PATH) -> httpx.Response:
    body = {"id": name, "partitionKey": partition}
    return await client.call("POST", COLLS, body)


async def test_the_account_is_read_and_only_get_is_taken_on_it(cosmos: Master) -> None:
    got = await cosmos.call("GET", "/")
    assert got.status_code == 200
    assert got.json()["id"] == f"cosmos-{ACCOUNT}"
    # The client goes on at this address, so it has to name the account as well.
    [place] = got.json()["writableLocations"]
    assert place["databaseAccountEndpoint"].partition("://")[2] == got.request.headers["host"]
    assert got.json()["readableLocations"] == [place]
    assert got.json()["userConsistencyPolicy"] == {"defaultConsistencyLevel": "Session"}
    posted = await cosmos.call("POST", "/", {})
    assert posted.status_code == 405
    assert message(posted) == "Only GET is allowed on the account."


async def test_topology_and_paths_that_are_not_cosmos_are_refused(cosmos: Master) -> None:
    topology = await cosmos.call("GET", "/topology")
    assert topology.status_code == 400
    assert "one region" in message(topology)
    other = await cosmos.call("GET", "/widgets")
    assert other.status_code == 400
    assert "not a Cosmos resource" in message(other)
    under_db = await cosmos.call("GET", "/dbs/d1/widgets")
    assert under_db.status_code == 400
    assert "not a Cosmos resource" in message(under_db)


async def test_a_database_lists_reads_and_deletes_and_takes_no_other_call(cosmos: Master) -> None:
    listed = await cosmos.call("GET", "/dbs")
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()["Databases"]] == ["d1"]
    one = await cosmos.call("GET", "/dbs/d1")
    assert one.status_code == 200
    assert one.json()["_colls"] == "colls/"
    assert one.json()["_users"] == "users/"
    put = await cosmos.call("PUT", "/dbs/d1", {})
    assert put.status_code == 405
    assert message(put) == "A database takes GET or DELETE."
    put_list = await cosmos.call("PUT", "/dbs", {})
    assert put_list.status_code == 405
    assert message(put_list) == "Databases take GET, POST or a query."
    missing = await cosmos.call("GET", "/dbs/nothing")
    assert missing.status_code == 404
    deleted = await cosmos.call("DELETE", "/dbs/d1")
    assert deleted.status_code == 204
    assert (await cosmos.call("GET", "/dbs/d1")).status_code == 404


async def test_a_database_needs_a_name_and_a_conflict_is_refused(cosmos: Master) -> None:
    again = await cosmos.call("POST", "/dbs", {"id": "d1"})
    assert again.status_code == 409
    no_name = await cosmos.call("POST", "/dbs", {"name": "d2"})
    assert no_name.status_code == 400


async def test_a_database_list_is_a_query_over_the_databases(cosmos: Master) -> None:
    query = {"content-type": "application/query+json", "x-ms-documentdb-isquery": "True"}
    got = await cosmos.call("POST", "/dbs", {"query": "SELECT * FROM c"}, query)
    assert got.status_code == 200, got.text
    assert [row["id"] for row in got.json()["Documents"]] == ["d1"]


async def test_a_key_with_a_name_prefix_sees_and_makes_only_its_databases(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AZURE_COSMOS_ENABLED", "true")
    key = await cosmos_key(cloud, cloud_settings, "prefixed", "pre-")
    async with door(cloud) as http:
        client = Master(http, key, "prefixed")
        assert (await client.call("POST", "/dbs", {"id": "pre-one"})).status_code == 201
        assert (await client.call("POST", "/dbs", {"id": "other"})).status_code == 403
        listed = await client.call("GET", "/dbs")
        assert [row["id"] for row in listed.json()["Databases"]] == ["pre-one"]
        hidden = await client.call("GET", "/dbs/other")
        assert hidden.status_code == 404


async def test_a_database_list_past_the_scan_cap_is_refused(
    cosmos: Master, monkeypatch: pytest.MonkeyPatch
) -> None:
    query = {"content-type": "application/query+json", "x-ms-documentdb-isquery": "True"}
    monkeypatch.setenv("AZURE_DATA_SCAN_ROWS", "100")
    for number in range(100):
        assert (await cosmos.call("POST", "/dbs", {"id": f"d{number:03d}"})).status_code == 201
    got = await cosmos.call("POST", "/dbs", {"query": "SELECT * FROM c"}, query)
    assert got.status_code == 400
    assert "more databases than one call allows" in message(got)


async def test_a_container_is_made_listed_read_replaced_and_deleted(cosmos: Master) -> None:
    body = {
        "id": "c1",
        "partitionKey": ONE_PATH,
        "defaultTtl": 90,
        "indexingPolicy": {"indexingMode": "consistent"},
    }
    made = await cosmos.call("POST", COLLS, body, {"x-ms-offer-throughput": "800"})
    assert made.status_code == 201, made.text
    assert made.json()["defaultTtl"] == 90
    assert made.json()["partitionKey"] == {"paths": ["/pk"], "kind": "Hash", "version": 2}
    listed = await cosmos.call("GET", COLLS)
    assert [row["id"] for row in listed.json()["DocumentCollections"]] == ["c1"]
    one = await cosmos.call("GET", f"{COLLS}/c1")
    assert one.json()["indexingPolicy"] == {"indexingMode": "consistent"}
    put = await cosmos.call("PUT", f"{COLLS}/c1", {**body, "defaultTtl": 120})
    assert put.status_code == 200, put.text
    assert put.json()["defaultTtl"] == 120
    put_list = await cosmos.call("PUT", COLLS, {})
    assert put_list.status_code == 405
    assert message(put_list) == "Containers take GET or POST."
    put_one = await cosmos.call("POST", f"{COLLS}/c1", {})
    assert put_one.status_code == 405
    assert message(put_one) == "A container takes GET, PUT or DELETE."
    deleted = await cosmos.call("DELETE", f"{COLLS}/c1")
    assert deleted.status_code == 204
    assert (await cosmos.call("GET", f"{COLLS}/c1")).status_code == 404
    assert (await cosmos.call("DELETE", f"{COLLS}/c1")).status_code == 404


async def test_a_container_that_is_not_valid_is_refused(cosmos: Master) -> None:
    as_list = await cosmos.call("POST", COLLS, [1])
    assert as_list.status_code == 400
    assert message(as_list) == "A container is a JSON object."
    underscore = await make_container(cosmos, "_c")
    assert underscore.status_code == 400
    no_partition = await cosmos.call("POST", COLLS, {"id": "c1"})
    assert no_partition.status_code == 400
    assert "needs a partitionKey" in message(no_partition)
    not_list = await make_container(cosmos, "c1", {"paths": "/pk"})
    assert not_list.status_code == 400
    assert "list of paths" in message(not_list)


async def test_a_partition_key_is_one_path_or_a_multihash_of_two_or_three(cosmos: Master) -> None:
    hash_two = await make_container(cosmos, "c1", {"paths": ["/a", "/b"], "kind": "Hash"})
    assert hash_two.status_code == 400
    assert "one path" in message(hash_two)
    other_kind = await make_container(cosmos, "c1", {"paths": ["/a"], "kind": "Range"})
    assert other_kind.status_code == 400
    multi_v1 = await make_container(
        cosmos, "c1", {"paths": ["/a", "/b"], "kind": "MultiHash", "version": 1}
    )
    assert multi_v1.status_code == 400
    assert "version 2 only" in message(multi_v1)
    multi_one = await make_container(cosmos, "c1", {"paths": ["/a"], "kind": "MultiHash"})
    assert multi_one.status_code == 400
    multi_four = await make_container(
        cosmos, "c1", {"paths": ["/a", "/b", "/c", "/d"], "kind": "MultiHash"}
    )
    assert multi_four.status_code == 400
    bad_path = await make_container(cosmos, "c1", {"paths": ["a"], "kind": "Hash"})
    assert bad_path.status_code == 400
    star = await make_container(cosmos, "c1", {"paths": ["/a/*"], "kind": "Hash"})
    assert star.status_code == 400
    repeated = await make_container(cosmos, "c1", {"paths": ["/a", "/a"], "kind": "MultiHash"})
    assert repeated.status_code == 400
    assert "named once" in message(repeated)
    multi = await make_container(cosmos, "c2", {"paths": ["/a", "/b"], "kind": "MultiHash"})
    assert multi.status_code == 201
    assert multi.json()["partitionKey"]["kind"] == "MultiHash"


async def test_a_container_name_is_made_once(cosmos: Master) -> None:
    assert (await make_container(cosmos, "c1")).status_code == 201
    again = await make_container(cosmos, "c1")
    assert again.status_code == 409


async def test_a_container_keeps_its_partition_key_and_unique_keys(cosmos: Master) -> None:
    unique = {"uniqueKeyPolicy": {"uniqueKeys": [{"paths": ["/email"]}]}}
    made = await cosmos.call("POST", COLLS, {"id": "c1", "partitionKey": ONE_PATH} | unique)
    assert made.status_code == 201, made.text
    assert made.json()["uniqueKeyPolicy"] == {"uniqueKeys": [{"paths": ["/email"]}]}
    wrong_id = await cosmos.call("PUT", f"{COLLS}/c1", {"id": "other", "partitionKey": ONE_PATH})
    assert wrong_id.status_code == 400
    moved = await cosmos.call(
        "PUT",
        f"{COLLS}/c1",
        {"id": "c1", "partitionKey": {"paths": ["/other"], "kind": "Hash", "version": 2}} | unique,
    )
    assert moved.status_code == 400
    assert "partition key of a container cannot change" in message(moved)
    changed = await cosmos.call("PUT", f"{COLLS}/c1", {"id": "c1", "partitionKey": ONE_PATH})
    assert changed.status_code == 400
    assert "unique keys" in message(changed)


async def test_a_container_has_its_partition_key_ranges(cosmos: Master) -> None:
    assert (await make_container(cosmos, "c1")).status_code == 201
    ranges = await cosmos.call("GET", f"{COLLS}/c1/pkranges")
    assert ranges.status_code == 200
    assert ranges.json()["PartitionKeyRanges"][0]["id"] == "0"
    posted = await cosmos.call("POST", f"{COLLS}/c1/pkranges", {})
    assert posted.status_code == 400
    assert "not a Cosmos resource" in message(posted)


async def test_a_container_refuses_the_code_it_does_not_run(cosmos: Master) -> None:
    assert (await make_container(cosmos, "c1")).status_code == 201
    for kind in ("sprocs", "triggers", "udfs"):
        got = await cosmos.call("GET", f"{COLLS}/c1/{kind}/x")
        assert got.status_code == 400
        assert "not built on this server" in message(got)
    other = await cosmos.call("GET", f"{COLLS}/c1/conflicts")
    assert other.status_code == 400
    assert "not a Cosmos resource" in message(other)


async def test_a_database_is_deleted_with_what_is_in_it(cosmos: Master) -> None:
    assert (await make_container(cosmos, "c1")).status_code == 201
    body = {"id": "u1"}
    assert (await cosmos.call("POST", "/dbs/d1/users", body)).status_code == 201
    doc = {"id": "x", "pk": "p"}
    assert (
        await cosmos.call(
            "POST", "/dbs/d1/colls/c1/docs", doc, {"x-ms-documentdb-partitionkey": '["p"]'}
        )
    ).status_code == 201
    assert (await cosmos.call("DELETE", "/dbs/d1")).status_code == 204
    assert (await cosmos.call("POST", "/dbs", {"id": "d1"})).status_code == 201
    assert (await cosmos.call("GET", f"{COLLS}/c1")).status_code == 404
    assert (await cosmos.call("GET", "/dbs/d1/users/u1")).status_code == 404
