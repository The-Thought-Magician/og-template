"""Oracle Notifications over the server: topics, subscriptions and their confirmation, publish, and
the pushes it sends. No address is called for real: the fake sender answers each push."""

import base64
import json
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import FastAPI
from sqlalchemy import select

from app import config
from app.cloud.topics import push
from app.models import CloudPush, CloudSubscription

from .topics_oracle_support import (  # noqa: F401
    COMPARTMENT,
    Api,
    api,
    fail_with,
    fake_sender,
    limited_api,
    oracle_app,
    signed,
)

TOPICS = "/20181201/topics"
SUBS = "/20181201/subscriptions"
HTTPS = "https://93.184.216.34/hook"


async def topic(api: Api, name: str = "news") -> str:
    response = await api.send("POST", TOPICS, {"name": name, "compartmentId": COMPARTMENT})
    assert response.status_code == 200, response.text
    return str(response.json()["topicId"])


async def subscribe(api: Api, topic_id: str, endpoint: str = HTTPS) -> dict[str, Any]:
    body = {
        "topicId": topic_id,
        "compartmentId": COMPARTMENT,
        "protocol": "HTTPS",
        "endpoint": endpoint,
    }
    response = await api.send("POST", SUBS, body)
    assert response.status_code == 200, response.text
    return dict(response.json())


async def publish(api: Api, topic_id: str, text: str = "hello") -> httpx.Response:
    return await api.send("POST", f"/20181201/topics/{topic_id}/messages", {"body": text})


async def run_pushes(app: FastAPI, settings: config.Settings) -> None:
    await push.tick(app.state.sessions, settings, datetime.now(UTC))


async def push_rows(app: FastAPI) -> list[CloudPush]:
    async with app.state.sessions() as session:
        return list((await session.execute(select(CloudPush))).scalars())


def token_in(request: httpx.Request) -> str:
    """The confirmation token, as the endpoint gets it in the ConfirmationURL of the push."""
    url = json.loads(request.content)["ConfirmationURL"]
    return parse_qs(urlsplit(url).query)["token"][0]


async def confirm(api: Api, sub: dict[str, Any], token: str) -> httpx.Response:
    path = f"{SUBS}/{sub['id']}/confirmation"
    return await api.send("GET", path, query=f"token={token}&protocol=HTTPS", sign=False)


async def test_a_topic_is_made_read_changed_listed_and_removed(api: Api) -> None:
    made = await api.send(
        "POST", TOPICS, {"name": "news", "compartmentId": COMPARTMENT, "description": "d"}
    )
    body = made.json()
    assert body["topicId"].startswith("ocid1.onstopic.")
    assert body["apiEndpoint"].startswith("http://127.0.0.1")
    assert (await api.send("GET", f"{TOPICS}/{body['topicId']}")).json()["description"] == "d"
    listed = await api.send("GET", TOPICS, query=f"compartmentId={COMPARTMENT}")
    assert [item["name"] for item in listed.json()["items"]] == ["news"]
    updated = await api.send("PUT", f"{TOPICS}/{body['topicId']}", {"description": "e"})
    assert updated.json()["description"] == "e"
    assert (await api.send("PUT", f"{TOPICS}/{body['topicId']}", {})).status_code == 400
    moved = await api.send(
        "POST",
        f"{TOPICS}/{body['topicId']}/actions/changeCompartment",
        {"compartmentId": "ocid1.compartment.oc1..other"},
    )
    assert moved.status_code == 204
    assert (await api.send("DELETE", f"{TOPICS}/{body['topicId']}")).status_code == 204
    assert (await api.send("GET", f"{TOPICS}/{body['topicId']}")).status_code == 404


async def test_a_topic_name_is_unique_and_a_key_sees_its_prefix(api: Api, limited_api: Api) -> None:
    await topic(api, "dup")
    again = await api.send("POST", TOPICS, {"name": "dup", "compartmentId": COMPARTMENT})
    assert again.status_code == 409
    refused = await limited_api.send(
        "POST", TOPICS, {"name": "other", "compartmentId": COMPARTMENT}
    )
    assert refused.status_code == 404
    made = await limited_api.send(
        "POST", TOPICS, {"name": "app-news", "compartmentId": COMPARTMENT}
    )
    assert made.status_code == 200


async def test_sms_and_functions_are_refused_and_email_needs_its_switch(api: Api) -> None:
    t = await topic(api)
    for protocol in ("SMS", "ORACLE_FUNCTIONS", "SLACK", "PAGERDUTY", "EMAIL", "WEIRD"):
        response = await api.send(
            "POST",
            SUBS,
            {"topicId": t, "compartmentId": COMPARTMENT, "protocol": protocol, "endpoint": "x@y"},
        )
        assert response.status_code == 400, protocol
    plain = await api.send(
        "POST",
        SUBS,
        {
            "topicId": t,
            "compartmentId": COMPARTMENT,
            "protocol": "HTTPS",
            "endpoint": "http://x.example/h",
        },
    )
    assert plain.status_code == 400


async def test_an_https_subscription_waits_for_its_confirmation(
    api: Api, oracle_app: FastAPI, cloud_settings: config.Settings, fake_sender: dict[str, Any]
) -> None:
    t = await topic(api)
    sub = await subscribe(api, t)
    assert sub["lifecycleState"] == "PENDING"
    await run_pushes(oracle_app, cloud_settings)
    asked = fake_sender["seen"][0]
    assert asked.headers["X-OCI-NS-State"] == "Pending"
    assert asked.headers["X-OCI-NS-MessageType"] == "SubscriptionConfirmation"
    await publish(api, t, "early")
    await run_pushes(oracle_app, cloud_settings)
    assert len(fake_sender["seen"]) == 1, "nothing is delivered before the confirmation"
    confirmed = await confirm(api, sub, token_in(asked))
    assert confirmed.status_code == 200
    assert confirmed.json()["topicName"] == "news"
    await publish(api, t, "hello")
    await run_pushes(oracle_app, cloud_settings)
    delivered = fake_sender["seen"][-1]
    assert delivered.content == b"hello"
    certificate = await api.send("GET", "/20181201/certificates/oracle.pem", sign=False)
    public = x509.load_pem_x509_certificate(certificate.content).public_key()
    assert isinstance(public, rsa.RSAPublicKey)
    signed = f"{delivered.headers['X-OCI-NS-Timestamp']}\n".encode() + delivered.content
    public.verify(
        base64.b64decode(delivered.headers["X-OCI-NS-Signature"]),
        signed,
        padding.PKCS1v15(),
        hashes.SHA256(),
    )
    assert delivered.headers["X-OCI-NS-SignatureVersion"] == "1.0"


async def test_a_failed_push_is_kept_to_be_tried_again(
    api: Api, oracle_app: FastAPI, cloud_settings: config.Settings, fake_sender: dict[str, Any]
) -> None:
    t = await topic(api)
    sub = await subscribe(api, t)
    await run_pushes(oracle_app, cloud_settings)
    await confirm(api, sub, token_in(fake_sender["seen"][0]))
    fake_sender["handler"] = fail_with(500)
    await publish(api, t)
    await run_pushes(oracle_app, cloud_settings)
    rows = await push_rows(oracle_app)
    assert len(rows) == 1
    assert rows[0].state == "waiting"
    # One immediate try again is made in the same run, as Oracle's delivery policy says.
    assert rows[0].attempts == 2
    assert rows[0].last_status == 500


async def test_a_redirect_is_not_followed(
    api: Api, oracle_app: FastAPI, cloud_settings: config.Settings, fake_sender: dict[str, Any]
) -> None:
    fake_sender["handler"] = lambda request: httpx.Response(
        302, headers={"Location": "https://10.0.0.9/elsewhere"}
    )
    await subscribe(api, await topic(api))
    await run_pushes(oracle_app, cloud_settings)
    # The 302 is tried again, and every try goes to the subscriber, never to the redirect's address.
    assert fake_sender["seen"]
    assert all(request.url.host != "10.0.0.9" for request in fake_sender["seen"])
    rows = await push_rows(oracle_app)
    assert rows[0].last_status == 302


async def test_a_private_address_is_never_called(
    api: Api, oracle_app: FastAPI, cloud_settings: config.Settings, fake_sender: dict[str, Any]
) -> None:
    await subscribe(api, await topic(api), "https://10.0.0.5/hook")
    await run_pushes(oracle_app, cloud_settings)
    assert fake_sender["seen"] == []
    rows = await push_rows(oracle_app)
    assert rows[0].state == "dead"


async def test_a_subscription_is_read_changed_resent_and_removed(
    api: Api, oracle_app: FastAPI, cloud_settings: config.Settings, fake_sender: dict[str, Any]
) -> None:
    t = await topic(api)
    sub = await subscribe(api, t)
    # The first confirmation goes out before the resend, so the last push holds the live token.
    await run_pushes(oracle_app, cloud_settings)
    got = await api.send("GET", f"{SUBS}/{sub['id']}")
    assert got.json()["lifecycleState"] == "PENDING"
    listed = await api.send("GET", SUBS, query=f"topicId={t}")
    assert (
        listed.json()["items"][0]["deliveryPolicy"]["backoffRetryPolicy"]["maxRetryDuration"]
        == 7200000
    )
    policy = '{"backoffRetryPolicy": {"policyType": "EXPONENTIAL", "maxRetryDuration": 60000}}'
    updated = await api.send("PUT", f"{SUBS}/{sub['id']}", {"deliveryPolicy": policy})
    assert updated.json() == {"deliveryPolicy": policy}
    bad = await api.send("PUT", f"{SUBS}/{sub['id']}", {"deliveryPolicy": "{}"})
    assert bad.status_code == 400
    resent = await api.send("POST", f"{SUBS}/{sub['id']}/resendConfirmation")
    assert resent.status_code == 204
    await run_pushes(oracle_app, cloud_settings)
    token = token_in(fake_sender["seen"][-1])
    done = await confirm(api, sub, token)
    unsubscribe = done.json()["unsubscribeUrl"]
    assert (await api.send("POST", f"{SUBS}/{sub['id']}/resendConfirmation")).status_code == 400
    link = urlsplit(unsubscribe)
    wrong = await api.send(
        "GET", f"{SUBS}/{sub['id']}/unsubscription", query="token=x&protocol=HTTPS", sign=False
    )
    assert wrong.status_code == 400
    query = link.query
    gone = await api.send("GET", f"{SUBS}/{sub['id']}/unsubscription", query=query, sign=False)
    assert gone.status_code == 200
    assert (await api.send("GET", f"{SUBS}/{sub['id']}")).status_code == 404


async def test_a_subscription_can_be_moved_and_deleted(api: Api) -> None:
    t = await topic(api)
    sub = await subscribe(api, t)
    moved = await api.send(
        "POST",
        f"{SUBS}/{sub['id']}/actions/changeCompartment",
        {"compartmentId": "ocid1.compartment.oc1..other"},
    )
    assert moved.status_code == 204
    assert (await api.send("DELETE", f"{SUBS}/{sub['id']}")).status_code == 204


async def test_a_confirmation_needs_the_right_token_protocol_and_time(
    api: Api, oracle_app: FastAPI, cloud_settings: config.Settings, fake_sender: dict[str, Any]
) -> None:
    t = await topic(api)
    sub = await subscribe(api, t)
    await run_pushes(oracle_app, cloud_settings)
    token = token_in(fake_sender["seen"][0])
    wrong_token = await confirm(api, sub, "nope")
    assert wrong_token.status_code == 400
    wrong_protocol = await api.send(
        "GET",
        f"{SUBS}/{sub['id']}/confirmation",
        query=f"token={token}&protocol=CUSTOM_HTTPS",
        sign=False,
    )
    assert wrong_protocol.status_code == 400
    unknown = await api.send(
        "GET", f"{SUBS}/ocid1.onssubscription.oc1..no/confirmation", query="token=t", sign=False
    )
    assert unknown.status_code == 404
    async with oracle_app.state.sessions.begin() as session:
        row = (await session.execute(select(CloudSubscription))).scalars().one()
        row.token_until = datetime(2000, 1, 1, tzinfo=UTC)
    late = await confirm(api, sub, token)
    assert late.status_code == 400


async def test_publish_checks_its_message(api: Api) -> None:
    t = await topic(api)
    too_big = await publish(api, t, "x" * (65 * 1024))
    assert too_big.status_code == 400
    missing = await api.send("POST", f"/20181201/topics/{t}/messages", {})
    assert missing.status_code == 400
    path = f"/20181201/topics/{t}/messages"
    for raw, kind, status in ((b'{"body": "b"}', "XML", 400), (b'{"body": "{}"}', "JSON", 200)):
        headers = {"messageType": kind, **signed(api.private, api.key, "POST", path, raw)}
        response = await api.http.post(path, content=raw, headers=headers)
        assert response.status_code == status, kind
    assert response.json()["messageId"]
