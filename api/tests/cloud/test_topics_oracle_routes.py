"""Oracle's addresses and sign-in: which calls are claimed, how a refusal reads, which calls need no
sign-in, and the work requests the admin calls leave behind."""

from fastapi import FastAPI

from app.cloud import topics
from app.cloud.topics import oracle

from .secrets_support import rsa_pair, store_key
from .topics_oracle_support import (  # noqa: F401
    COMPARTMENT,
    KEY,
    Api,
    api,
    limited_api,
    oracle_app,
    signed,
)

QUEUES = "/20210201/queues"


def test_oracle_addresses_are_claimed_and_the_secrets_ones_are_not() -> None:
    assert topics.claims("/20210201/queues", "", {})
    assert topics.claims("/20181201/topics", "", {})
    assert not topics.claims("/20180608/secrets", "", {})
    assert oracle.matches("/20181201/topics", "", {})
    assert not oracle.matches("/20190301/x", "", {})


async def test_a_call_with_no_signature_is_refused(api: Api) -> None:
    response = await api.send("GET", QUEUES, sign=False)
    assert response.status_code == 401
    assert response.json()["code"] == "NotAuthenticated"
    assert response.headers["opc-request-id"]


async def test_a_wrong_signature_is_refused(api: Api) -> None:
    other, _ = rsa_pair()
    response = await api.http.get(QUEUES, headers=signed(other, KEY, "GET", QUEUES, b""))
    assert response.status_code == 401
    assert response.json()["message"] == "The signature we calculated does not match."


async def test_a_changed_body_is_refused(api: Api) -> None:
    sent = b'{"displayName": "x", "compartmentId": "ocid1.compartment.oc1..c"}'
    headers = signed(api.private, KEY, "POST", QUEUES, sent)
    response = await api.http.post(QUEUES, content=b'{"displayName": "y"}', headers=headers)
    assert response.status_code == 401
    assert response.json()["message"] == "The body does not match its x-content-sha256."


async def test_an_old_date_is_refused(api: Api) -> None:
    headers = signed(api.private, KEY, "GET", QUEUES, b"")
    headers["date"] = "Mon, 01 Jan 2024 00:00:00 GMT"
    response = await api.http.get(QUEUES, headers=headers)
    assert response.status_code == 401
    assert "five minutes" in response.json()["message"]


async def test_a_key_of_another_cloud_is_refused(oracle_app: FastAPI, api: Api) -> None:
    other, public = rsa_pair()
    await store_key(
        oracle_app,
        id="amazon-key",
        cloud="amazon",
        public_key=public,
        queue_prefix="",
        group_prefix="",
    )
    response = await api.http.get(QUEUES, headers=signed(other, "amazon-key", "GET", QUEUES, b""))
    assert response.status_code == 401
    assert response.json()["message"] == "The key in the signature is not known."


async def test_an_unknown_address_and_a_wrong_method_are_refused(api: Api) -> None:
    assert (await api.send("GET", "/20210201/nothing")).status_code == 404
    response = await api.send("DELETE", QUEUES)
    assert response.status_code == 405
    assert response.json()["code"] == "MethodNotAllowed"


async def test_a_body_that_is_not_an_object_is_refused(api: Api) -> None:
    response = await api.send("POST", QUEUES, raw=b"[1]")
    assert response.status_code == 400
    assert response.json()["code"] == "InvalidParameter"
    broken = await api.send("POST", QUEUES, raw=b"{")
    assert broken.status_code == 400


async def test_a_repeated_query_parameter_is_refused(api: Api) -> None:
    response = await api.send("GET", QUEUES, query="limit=1&limit=2")
    assert response.status_code == 400


async def test_sorting_and_conditional_calls_are_refused(api: Api) -> None:
    sorted_ = await api.send("GET", QUEUES, query="sortBy=timeCreated")
    assert sorted_.status_code == 400
    conditional = await api.send(
        "PUT", f"{QUEUES}/ocid1.queue.oc1..x", {"visibilityInSeconds": 1}, headers={"if-match": "e"}
    )
    assert conditional.status_code == 412


async def test_the_certificate_needs_no_sign_in(api: Api) -> None:
    response = await api.send("GET", "/20181201/certificates/oracle.pem", sign=False)
    assert response.status_code == 200
    assert response.text.startswith("-----BEGIN CERTIFICATE-----")
    missing = await api.send("GET", "/20181201/certificates/other.pem", sign=False)
    assert missing.status_code == 404


async def test_a_confirmation_link_needs_its_token_and_a_known_subscription(api: Api) -> None:
    address = "/20181201/subscriptions/ocid1.onssubscription.oc1..x/confirmation"
    response = await api.send("GET", address, query="token=t&protocol=HTTPS", sign=False)
    assert response.status_code == 404


async def test_a_key_is_limited_to_its_prefix(limited_api: Api) -> None:
    body = {"displayName": "other", "compartmentId": COMPARTMENT}
    refused = await limited_api.send("POST", QUEUES, body)
    assert refused.status_code == 404
    assert refused.json()["code"] == "NotAuthorizedOrNotFound"
    made = await limited_api.send(
        "POST", QUEUES, {"displayName": "app-one", "compartmentId": COMPARTMENT}
    )
    assert made.status_code == 200


async def test_a_work_request_is_read_back(api: Api) -> None:
    made = await api.send("POST", QUEUES, {"displayName": "w", "compartmentId": COMPARTMENT})
    work = made.headers["opc-work-request-id"]
    read = await api.send("GET", f"/20210201/workRequests/{work}")
    body = read.json()
    assert body["status"] == "SUCCEEDED"
    assert body["operationType"] == "CREATE_QUEUE"
    assert body["resources"][0]["identifier"] == made.json()["id"]
    logs = await api.send("GET", f"/20210201/workRequests/{work}/logs")
    assert logs.json()["items"]
    errors = await api.send("GET", f"/20210201/workRequests/{work}/errors")
    assert errors.json() == {"items": []}
    listed = await api.send("GET", "/20210201/workRequests", query=f"compartmentId={COMPARTMENT}")
    assert [item["id"] for item in listed.json()["items"]] == [work]
    unknown = await api.send("GET", "/20210201/workRequests/ocid1.queueworkrequest.oc1..x")
    assert unknown.status_code == 404
