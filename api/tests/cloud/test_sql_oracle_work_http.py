"""Work requests of Oracle's SQL part, the keys that see no names, and the two failures the server
answers for any call: a value the database will not hold, and a fault of the server itself."""

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.sql import oracle

from .secrets_support import rsa_pair, store_key
from .sql_support import CLUSTER, COMPARTMENT, DATABASE, Api, FakeDriver
from .test_sql_oracle_backups_http import api, driver, http, sql_on  # noqa: F401  (the fixtures)

WORK = "/20160918/workRequests"
DB = "/20160918/autonomousDatabases"
CLUSTERS = "/20220315/redisClusters"


async def _database(api: Api) -> dict:
    response = await api.send("POST", DB, DATABASE)
    assert response.status_code == 202, response.text
    return response.json()


async def test_work_requests_list_and_page(api: Api, driver: FakeDriver) -> None:
    first = await _database(api)
    second = await _database(api)
    listed = await api.send("GET", WORK, query=f"compartmentId={COMPARTMENT}")
    assert len(listed.json()) == 2
    one = listed.json()[0]
    assert one["status"] == "SUCCEEDED"
    assert one["resources"][0]["entityType"] == "autonomousDatabase"
    assert one["resources"][0]["identifier"] == first["id"]
    page = await api.send("GET", WORK, query=f"compartmentId={COMPARTMENT}&limit=1")
    assert len(page.json()) == 1
    following = await api.send(
        "GET",
        WORK,
        query=f"compartmentId={COMPARTMENT}&limit=1&page={page.headers['opc-next-page']}",
    )
    assert following.json()[0]["resources"][0]["identifier"] == second["id"]
    missing_scope = await api.send("GET", WORK)
    assert missing_scope.status_code == 400


async def test_one_work_request_and_its_logs_and_errors(api: Api, driver: FakeDriver) -> None:
    made = await api.send("POST", DB, DATABASE)
    work_id = made.headers["opc-work-request-id"]
    got = await api.send("GET", f"{WORK}/{work_id}")
    assert got.json()["operationType"] == "CREATE_AUTONOMOUS_DATABASE"
    assert got.json()["percentComplete"] == 100.0
    logs = await api.send("GET", f"{WORK}/{work_id}/logs")
    assert logs.json() == []
    errors = await api.send("GET", f"{WORK}/{work_id}/errors")
    assert errors.json() == []
    cancelled = await api.send("DELETE", f"{WORK}/{work_id}")
    assert cancelled.status_code == 409
    assert cancelled.json()["code"] == "IncorrectState"
    unknown = await api.send("GET", f"{WORK}/ocid1.workrequest.oc1..ff")
    assert unknown.status_code == 404
    not_ours = await api.send("GET", f"{WORK}/ocid1.autonomousdatabase.oc1..1")
    assert not_ours.status_code == 404


async def test_a_key_without_a_prefix_sees_no_names(
    cloud: FastAPI, http: httpx.AsyncClient, api: Api, driver: FakeDriver
) -> None:
    made = await api.send("POST", DB, DATABASE)
    work_id = made.headers["opc-work-request-id"]
    private, public = rsa_pair()
    await store_key(cloud, id="none", cloud="oracle", public_key=public, sql_prefix=None)
    blind = Api(http, private, "none")
    assert (await blind.send("GET", f"{DB}/{made.json()['id']}")).status_code == 404
    assert (await blind.send("GET", f"{WORK}/{work_id}")).status_code == 404
    assert (await blind.send("GET", f"{WORK}/{work_id}/logs")).status_code == 404
    assert (await blind.send("GET", DB, query=f"compartmentId={COMPARTMENT}")).json() == []
    assert (await blind.send("GET", WORK, query=f"compartmentId={COMPARTMENT}")).json() == []
    assert (await blind.send("GET", "/20220315/redisClusters")).json() == {"items": []}


async def test_a_value_the_database_will_not_hold_is_refused(api: Api, driver: FakeDriver) -> None:
    response = await api.send("POST", DB, DATABASE | {"freeformTags": {"bad\x00tag": "v"}})
    assert response.status_code == 400
    assert response.json()["code"] == "InvalidParameter"
    assert "\x00" not in response.text


async def test_a_server_fault_answers_500_without_the_detail(
    api: Api, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("the secret detail")

    monkeypatch.setattr(oracle.auth, "oracle_caller", broken)
    response = await api.send("POST", CLUSTERS, CLUSTER)
    assert response.status_code == 500
    assert response.json() == {
        "code": "InternalServerError",
        "message": "The server failed. Try again.",
    }
