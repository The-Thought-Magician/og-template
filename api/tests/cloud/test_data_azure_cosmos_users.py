"""Cosmos users, their permissions and the offers of containers, through the HTTP door to the
database. A user is made and read with the master key; a permission is answered with a resource
token for its link. No network is used.
"""

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings

from .data_azure_support import ACCOUNT, Master, cosmos_key, door

USER = "/dbs/d1/users"


@pytest.fixture
async def cosmos(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Master]:
    monkeypatch.setenv("AZURE_COSMOS_ENABLED", "true")
    key = await cosmos_key(cloud, cloud_settings, ACCOUNT)
    async with door(cloud) as http:
        client = Master(http, key, ACCOUNT)
        made = await client.send("POST", "/dbs", "dbs", "", {"id": "d1"})
        assert made.status_code == 201, made.text
        body = {"id": "c1", "partitionKey": {"paths": ["/pk"], "kind": "Hash", "version": 2}}
        made = await client.send("POST", "/dbs/d1/colls", "colls", "dbs/d1", body)
        assert made.status_code == 201, made.text
        yield client


async def user(client: Master, name: str) -> httpx.Response:
    return await client.send("POST", USER, "users", "dbs/d1", {"id": name})


def message(response: httpx.Response) -> str:
    return response.json()["message"]


async def test_a_user_is_made_listed_read_and_deleted(cosmos: Master) -> None:
    made = await user(cosmos, "u1")
    assert made.status_code == 201, made.text
    assert made.json()["id"] == "u1"
    assert made.json()["_permissions"] == "permissions/"
    again = await user(cosmos, "u1")
    assert again.status_code == 409
    listed = await cosmos.send("GET", USER, "users", "dbs/d1")
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()["Users"]] == ["u1"]
    assert listed.json()["_count"] == 1
    one = await cosmos.send("GET", f"{USER}/u1", "users", "dbs/d1/users/u1")
    assert one.status_code == 200
    assert one.json()["id"] == "u1"
    missing = await cosmos.send("GET", f"{USER}/nobody", "users", "dbs/d1/users/nobody")
    assert missing.status_code == 404
    put = await cosmos.send("PUT", f"{USER}/u1", "users", "dbs/d1/users/u1", {})
    assert put.status_code == 405
    assert message(put) == "A user takes GET or DELETE."
    put_list = await cosmos.send("PUT", USER, "users", "dbs/d1", {})
    assert put_list.status_code == 405
    assert message(put_list) == "Users take GET or POST."
    deleted = await cosmos.send("DELETE", f"{USER}/u1", "users", "dbs/d1/users/u1")
    assert deleted.status_code == 204
    gone = await cosmos.send("GET", f"{USER}/u1", "users", "dbs/d1/users/u1")
    assert gone.status_code == 404


async def test_a_user_path_that_is_not_permissions_is_refused(cosmos: Master) -> None:
    assert (await user(cosmos, "u1")).status_code == 201
    got = await cosmos.send("GET", f"{USER}/u1/other", "other", "dbs/d1/users/u1")
    assert got.status_code == 400


async def test_a_user_without_an_id_is_refused(cosmos: Master) -> None:
    got = await cosmos.send("POST", USER, "users", "dbs/d1", {"name": "x"})
    assert got.status_code == 400


async def test_a_permission_is_made_listed_read_and_deleted(cosmos: Master) -> None:
    assert (await user(cosmos, "u1")).status_code == 201
    path = f"{USER}/u1/permissions"
    link = "dbs/d1/users/u1"
    body = {"id": "p1", "permissionMode": "Read", "resource": "/dbs/d1/colls/c1/"}
    made = await cosmos.send("POST", path, "permissions", link, body)
    assert made.status_code == 201, made.text
    assert made.json()["resource"] == "dbs/d1/colls/c1"
    assert made.json()["permissionMode"] == "Read"
    assert made.json()["_token"]
    again = await cosmos.send("POST", path, "permissions", link, body)
    assert again.status_code == 409
    listed = await cosmos.send("GET", path, "permissions", link)
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()["Permissions"]] == ["p1"]
    one = await cosmos.send("GET", f"{path}/p1", "permissions", f"{link}/permissions/p1")
    assert one.status_code == 200
    assert one.json()["id"] == "p1"
    missing = await cosmos.send("GET", f"{path}/p9", "permissions", f"{link}/permissions/p9")
    assert missing.status_code == 404
    put = await cosmos.send("PUT", f"{path}/p1", "permissions", f"{link}/permissions/p1", {})
    assert put.status_code == 405
    assert message(put) == "A permission takes GET or DELETE."
    put_list = await cosmos.send("PUT", path, "permissions", link, {})
    assert put_list.status_code == 405
    assert message(put_list) == "Permissions take GET or POST."
    deleted = await cosmos.send("DELETE", f"{path}/p1", "permissions", f"{link}/permissions/p1")
    assert deleted.status_code == 204
    gone = await cosmos.send("GET", f"{path}/p1", "permissions", f"{link}/permissions/p1")
    assert gone.status_code == 404


async def test_a_permission_needs_an_object_a_mode_and_a_resource(cosmos: Master) -> None:
    assert (await user(cosmos, "u1")).status_code == 201
    path = f"{USER}/u1/permissions"
    link = "dbs/d1/users/u1"
    as_list = await cosmos.send("POST", path, "permissions", link, [1])
    assert as_list.status_code == 400
    assert message(as_list) == "A permission is a JSON object."
    bad_mode = {"id": "p1", "permissionMode": "Write", "resource": "dbs/d1/colls/c1"}
    assert (await cosmos.send("POST", path, "permissions", link, bad_mode)).status_code == 400
    no_resource = {"id": "p1", "permissionMode": "All"}
    assert (await cosmos.send("POST", path, "permissions", link, no_resource)).status_code == 400


async def test_a_permission_of_a_missing_user_is_not_found(cosmos: Master) -> None:
    path = f"{USER}/nobody/permissions"
    got = await cosmos.send("GET", path, "permissions", "dbs/d1/users/nobody")
    assert got.status_code == 404


async def offer_rid(client: Master) -> str:
    listed = await client.send("GET", "/offers", "offers", "")
    assert listed.status_code == 200, listed.text
    offers = listed.json()["Offers"]
    assert len(offers) == 1
    return str(offers[0]["id"])


async def test_an_offer_is_listed_read_and_replaced(cosmos: Master) -> None:
    rid = await offer_rid(cosmos)
    link = f"offers/{rid}"
    one = await cosmos.send("GET", f"/offers/{rid}", "offers", link)
    assert one.status_code == 200
    assert one.json()["content"] == {"offerThroughput": 400}
    assert one.json()["resource"] == "dbs/d1/colls/c1/"
    put = {"content": {"offerThroughput": 1000}}
    replaced = await cosmos.send("PUT", f"/offers/{rid}", "offers", link, put)
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["content"] == {"offerThroughput": 1000}
    again = await cosmos.send("GET", f"/offers/{rid}", "offers", link)
    assert again.json()["content"] == {"offerThroughput": 1000}


async def test_an_offer_put_without_a_throughput_is_refused(cosmos: Master) -> None:
    rid = await offer_rid(cosmos)
    link = f"offers/{rid}"
    no_content = await cosmos.send("PUT", f"/offers/{rid}", "offers", link, {"other": 1})
    assert no_content.status_code == 400
    bad = {"content": {"offerThroughput": 5}}
    assert (await cosmos.send("PUT", f"/offers/{rid}", "offers", link, bad)).status_code == 400


async def test_offers_refuse_the_calls_they_do_not_take(cosmos: Master) -> None:
    rid = await offer_rid(cosmos)
    post = await cosmos.send("POST", "/offers", "offers", "", {})
    assert post.status_code == 405
    assert message(post) == "Offers take GET here."
    unknown = await cosmos.send("GET", "/offers/nothing", "offers", "offers/nothing")
    assert unknown.status_code == 404
    post_one = await cosmos.send("POST", f"/offers/{rid}", "offers", f"offers/{rid}", {})
    assert post_one.status_code == 405
    assert message(post_one) == "An offer takes GET or PUT."
