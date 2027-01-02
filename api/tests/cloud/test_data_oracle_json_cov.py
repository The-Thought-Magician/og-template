"""The JSON API of Oracle NoSQL through the signed HTTP door, on Postgres, for the routes the other
Oracle tests do not reach: the door is refused when NoSQL is off, a table is read, refused for a
method it does not take, and dropped (quietly with isIfExists); its indexes are made, read and
dropped; its usage is listed; its replicas, KMS key and hosted setting are refused as not built;
it moves compartment; the configuration is read and checked; work requests are listed and looked up;
a statement is prepared and summarized; and a path that names no operation is a 404."""

from urllib.parse import quote

import pytest

from .test_data_oracle_borneo import COMPARTMENT, KEY, Borneo, borneo, make_users  # noqa: F401
from .test_data_oracle_review import send

TABLE = f"/20190828/tables/users?compartmentId={COMPARTMENT}"
OTHER = "ocid1.compartment.oc1..other"


async def call(api: Borneo, method: str, target: str, body: object = None) -> dict:
    response = await send(api, KEY, api.private, method, target, body)
    return {"status": response.status_code, "json": response.json() if response.content else {}}


async def test_the_json_door_is_refused_while_nosql_is_off(
    borneo: Borneo, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_users(borneo)
    monkeypatch.setenv("ORACLE_NOSQL_ENABLED", "false")
    got = await call(borneo, "GET", TABLE)
    assert got["status"] == 400
    assert got["json"]["code"] == "OperationNotSupported"


async def test_a_table_is_read_by_name_and_refuses_a_method_it_does_not_take(
    borneo: Borneo,
) -> None:
    await make_users(borneo)
    got = await call(borneo, "GET", TABLE)
    assert got["status"] == 200 and got["json"]["name"] == "users"
    refused = await call(borneo, "POST", TABLE)
    assert refused["status"] == 405
    assert refused["json"]["code"] == "MethodNotAllowed"


async def test_a_dropped_table_is_dropped_quietly_again_only_with_is_if_exists(
    borneo: Borneo,
) -> None:
    await borneo.op(15, payload={"st": "CREATE TABLE temp_t (id INTEGER, PRIMARY KEY (id))"})
    drop = f"/20190828/tables/temp_t?compartmentId={COMPARTMENT}"
    assert (await call(borneo, "DELETE", drop))["status"] == 200
    quiet = f"{drop}&isIfExists=true"
    assert (await call(borneo, "DELETE", quiet))["status"] == 200
    loud = await call(borneo, "DELETE", drop)
    assert loud["status"] >= 400


async def test_an_index_is_made_listed_read_and_dropped_over_json(borneo: Borneo) -> None:
    await make_users(borneo)
    body = {
        "name": "name_ix",
        "compartmentId": COMPARTMENT,
        "keys": [{"columnName": "name"}],
    }
    made = await call(
        borneo, "POST", f"{TABLE.split('?')[0]}/indexes?compartmentId={COMPARTMENT}", body
    )
    assert made["status"] == 200, made
    base = "/20190828/tables/users/indexes"
    listed = await call(borneo, "GET", f"{base}?compartmentId={COMPARTMENT}")
    assert [item["name"] for item in listed["json"]["items"]] == ["name_ix"]
    one = await call(borneo, "GET", f"{base}/name_ix?compartmentId={COMPARTMENT}")
    assert one["json"]["name"] == "name_ix"
    drop = f"{base}/name_ix?compartmentId={COMPARTMENT}&isIfExists=true"
    assert (await call(borneo, "DELETE", drop))["status"] == 200
    gone = await call(borneo, "GET", f"{base}/name_ix?compartmentId={COMPARTMENT}")
    assert gone["status"] == 404


async def test_the_usage_of_a_table_lists_no_records(borneo: Borneo) -> None:
    await make_users(borneo)
    usage = await call(borneo, "GET", f"/20190828/tables/users/usage?compartmentId={COMPARTMENT}")
    assert usage["status"] == 200
    assert usage["json"]["items"] == []


async def test_replicas_and_the_kms_key_are_refused_as_not_built(borneo: Borneo) -> None:
    await make_users(borneo)
    replicas = await call(
        borneo, "GET", f"/20190828/tables/users/replicas?compartmentId={COMPARTMENT}"
    )
    assert replicas["status"] == 400
    assert replicas["json"]["code"] == "OperationNotSupported"
    kms = await call(borneo, "POST", "/20190828/configuration/actions/unassignkmskey", {})
    assert kms["status"] == 400
    assert kms["json"]["code"] == "OperationNotSupported"


async def test_a_table_moves_to_another_compartment(borneo: Borneo) -> None:
    await make_users(borneo)
    body = {"fromCompartmentId": COMPARTMENT, "toCompartmentId": OTHER}
    moved = await call(borneo, "POST", "/20190828/tables/users/actions/changeCompartment", body)
    assert moved["status"] == 200, moved
    there = await call(borneo, "GET", f"/20190828/tables/users?compartmentId={OTHER}")
    assert there["status"] == 200 and there["json"]["name"] == "users"


async def test_the_configuration_is_multi_tenancy_and_nothing_else(borneo: Borneo) -> None:
    got = await call(borneo, "GET", "/20190828/configuration")
    assert got["json"] == {"environment": "MULTI_TENANCY"}
    hosted = await call(borneo, "PUT", "/20190828/configuration", {"environment": "HOSTED"})
    assert hosted["status"] == 400
    kms = await call(borneo, "PUT", "/20190828/configuration", {
        "environment": "MULTI_TENANCY",
        "kmsKey": "key",
    })  # fmt: skip
    assert kms["status"] == 400
    kept = await call(borneo, "PUT", "/20190828/configuration", {"environment": "MULTI_TENANCY"})
    assert kept["status"] == 200


async def test_work_requests_are_listed_and_an_unknown_one_is_not_found(borneo: Borneo) -> None:
    listed = await call(borneo, "GET", f"/20190828/workRequests?compartmentId={COMPARTMENT}")
    assert listed["status"] == 200
    missing = await call(borneo, "GET", "/20190828/workRequests/ocid1.workrequest.nope")
    assert missing["status"] == 404
    errors = await call(borneo, "GET", "/20190828/workRequests/ocid1.workrequest.nope/errors")
    assert errors["status"] == 404
    logs = await call(borneo, "GET", "/20190828/workRequests/ocid1.workrequest.nope/logs")
    assert logs["status"] == 404


async def test_a_work_request_path_with_no_operation_is_not_found(borneo: Borneo) -> None:
    got = await call(borneo, "GET", "/20190828/workRequests/ocid1.workrequest.nope/other")
    assert got["status"] == 404
    assert got["json"]["code"] == "NotFound"


async def test_a_statement_is_prepared_and_summarized_over_json(borneo: Borneo) -> None:
    await make_users(borneo)
    text = "SELECT * FROM users WHERE id > 1"
    prepared = await call(borneo, "GET", f"/20190828/query/prepare?statement={quote(text)}")
    assert prepared["status"] == 200
    summary = await call(borneo, "GET", f"/20190828/query/summarize?statement={quote(text)}")
    assert summary["status"] == 200


async def test_a_statement_that_does_not_parse_is_a_400_on_each_query_route(borneo: Borneo) -> None:
    await make_users(borneo)
    body = {"statement": "SELEC nothing", "compartmentId": COMPARTMENT}
    posted = await call(borneo, "POST", "/20190828/query", body)
    assert posted["status"] == 400
    prepared = await call(borneo, "GET", "/20190828/query/prepare?statement=SELEC%20nothing")
    assert prepared["status"] == 400


async def test_a_rows_put_asking_for_an_exact_match_is_refused(borneo: Borneo) -> None:
    await make_users(borneo)
    rows = f"/20190828/tables/users/rows?compartmentId={COMPARTMENT}"
    body = {"value": {"id": 1, "name": "ada"}, "isExactMatch": True}
    refused = await call(borneo, "PUT", rows, body)
    assert refused["status"] == 400
    assert refused["json"]["code"] == "OperationNotSupported"


async def test_a_rows_path_takes_only_get_put_and_delete(borneo: Borneo) -> None:
    await make_users(borneo)
    rows = f"/20190828/tables/users/rows?compartmentId={COMPARTMENT}"
    refused = await call(borneo, "POST", rows, {"value": {"id": 1}})
    assert refused["status"] == 405


async def test_a_table_takes_a_put_to_update_its_tags(borneo: Borneo) -> None:
    await make_users(borneo)
    body = {"compartmentId": COMPARTMENT, "freeformTags": {"team": "ops"}}
    updated = await call(borneo, "PUT", TABLE, body)
    assert updated["status"] == 200, updated
    assert (await call(borneo, "GET", TABLE))["json"]["freeformTags"] == {"team": "ops"}


@pytest.mark.parametrize(
    "method, path",
    [
        ("PUT", "/20190828/tables"),
        ("POST", "/20190828/tables/users/usage"),
        ("DELETE", "/20190828/tables/users/indexes"),
        ("POST", "/20190828/tables/users/indexes/name_ix"),
        ("POST", "/20190828/configuration"),
        ("POST", "/20190828/workRequests/ocid1.workrequest.nope/errors"),
        ("PUT", "/20190828/workRequests/ocid1.workrequest.nope"),
    ],
)
async def test_a_path_with_a_method_it_does_not_take_is_not_found(
    borneo: Borneo, method: str, path: str
) -> None:
    await make_users(borneo)
    got = await call(borneo, method, path)
    assert got["status"] == 404
    assert got["json"]["code"] == "NotFound"


async def test_a_path_with_no_operation_is_not_found(borneo: Borneo) -> None:
    got = await call(borneo, "GET", "/20190828/nothing/here")
    assert got["status"] == 404
    assert got["json"]["code"] == "NotFound"


async def test_deleting_an_unknown_work_request_is_not_found(borneo: Borneo) -> None:
    refused = await call(borneo, "DELETE", "/20190828/workRequests/ocid1.workrequest.nope")
    assert refused["status"] == 404
