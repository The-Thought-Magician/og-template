"""Oracle Notifications subscriptions: a delivery policy is a JSON text with an exponential backoff
in whole milliseconds, a subscription keeps the metadata it was made with, the list filters by
topic, id and compartment, a compartment must be an OCID, and a second confirmation of a
confirmed subscription changes nothing."""

import json
from typing import Any

from fastapi import FastAPI

from app import config

from .test_topics_oracle_notify import SUBS, confirm, run_pushes, subscribe, token_in, topic
from .topics_oracle_support import COMPARTMENT, Api, api, fake_sender, oracle_app  # noqa: F401


def policy_text(duration: Any) -> str:
    return json.dumps(
        {"backoffRetryPolicy": {"policyType": "EXPONENTIAL", "maxRetryDuration": duration}}
    )


async def test_a_delivery_policy_is_json_text_with_a_whole_number_of_milliseconds(
    api: Api, oracle_app: FastAPI
) -> None:
    topic_id = await topic(api, "policy")
    sub = await subscribe(api, topic_id)
    not_text = await api.send(
        "PUT", f"{SUBS}/{sub['id']}", {"deliveryPolicy": {"backoffRetryPolicy": {}}}
    )
    assert not_text.status_code == 400
    assert "deliveryPolicy must be a JSON string" in not_text.text
    not_json = await api.send("PUT", f"{SUBS}/{sub['id']}", {"deliveryPolicy": "{"})
    assert not_json.status_code == 400
    assert "not valid JSON" in not_json.text
    as_text = await api.send("PUT", f"{SUBS}/{sub['id']}", {"deliveryPolicy": policy_text("5000")})
    assert as_text.status_code == 400
    assert "whole number of milliseconds" in as_text.text
    zero = await api.send("PUT", f"{SUBS}/{sub['id']}", {"deliveryPolicy": policy_text(0)})
    assert zero.status_code == 400
    assert "from 1 to" in zero.text


async def test_a_subscription_keeps_its_metadata_and_a_compartment_must_be_an_ocid(
    api: Api,
) -> None:
    topic_id = await topic(api, "meta")
    made = await api.send(
        "POST",
        SUBS,
        {
            "topicId": topic_id,
            "compartmentId": COMPARTMENT,
            "protocol": "HTTPS",
            "endpoint": "https://93.184.216.34/hook",
            "metadata": "team=billing",
        },
    )
    assert made.status_code == 200, made.text
    assert made.json()["metadata"] == "team=billing"
    not_ocid = await api.send(
        "POST",
        SUBS,
        {
            "topicId": topic_id,
            "compartmentId": "not-an-ocid",
            "protocol": "HTTPS",
            "endpoint": "https://93.184.216.35/hook",
        },
    )
    assert not_ocid.status_code == 400
    assert "compartmentId must be an OCID" in not_ocid.text


async def test_a_subscription_list_filters_by_topic_id_and_compartment(api: Api) -> None:
    topic_id = await topic(api, "filters")
    other_topic = await topic(api, "filters2")
    first = await subscribe(api, topic_id)
    await subscribe(api, other_topic, "https://93.184.216.35/hook")
    by_topic = await api.send("GET", SUBS, query=f"topicId={topic_id}")
    assert [item["id"] for item in by_topic.json()["items"]] == [first["id"]]
    by_id = await api.send("GET", SUBS, query=f"id={first['id']}")
    assert [item["id"] for item in by_id.json()["items"]] == [first["id"]]
    by_compartment = await api.send("GET", SUBS, query=f"compartmentId={COMPARTMENT}")
    assert len(by_compartment.json()["items"]) == 2
    everything = await api.send("GET", SUBS)
    assert len(everything.json()["items"]) == 2


async def test_an_update_without_a_policy_changes_nothing_and_answers_null(api: Api) -> None:
    topic_id = await topic(api, "keep")
    sub = await subscribe(api, topic_id)
    answered = await api.send("PUT", f"{SUBS}/{sub['id']}", {})
    assert answered.status_code == 200, answered.text
    assert answered.json() == {"deliveryPolicy": None}


async def test_a_compartment_change_must_name_an_ocid(api: Api) -> None:
    topic_id = await topic(api, "move")
    sub = await subscribe(api, topic_id)
    refused = await api.send(
        "POST",
        f"{SUBS}/{sub['id']}/actions/changeCompartment",
        {"compartmentId": "plain-text"},
    )
    assert refused.status_code == 400
    assert "compartmentId must be an OCID" in refused.text


async def test_a_second_confirmation_of_a_confirmed_subscription_keeps_it_active(
    api: Api, oracle_app: FastAPI, cloud_settings: config.Settings, fake_sender: dict[str, Any]
) -> None:
    topic_id = await topic(api, "twice")
    sub = await subscribe(api, topic_id)
    await run_pushes(oracle_app, cloud_settings)
    token = token_in(fake_sender["seen"][0])
    first = await confirm(api, sub, token)
    assert first.status_code == 200, first.text
    again = await confirm(api, sub, token)
    assert again.status_code == 200, again.text
    assert again.json()["message"] == "You are subscribed."
