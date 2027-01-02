"""Action groups, as Azure Resource Manager writes them: the group's body and its checks, the calls
that
make, read, change, list and delete a group, test notifications, and enable a receiver.

A group is stored as the body the client sent, with its ID. An alert reads its receivers when the
alert is made (azure_alarms.py). A test notification is queued to the web addresses and the emails
of the group through our own push queue, and is recorded with the state "Queued"; the state does not
change after that, because the sending is not tracked here (see the docs).
"""

import copy
import json
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

from app.cloud.auth import Caller
from app.cloud.call import Call
from app.cloud.monitor import alarms
from app.cloud.monitor.azure_alarms import GROUP_KIND, actions_of
from app.cloud.monitor.azure_auth import allow
from app.cloud.monitor.azure_common import (
    NAME,
    arm_id,
    arm_key,
    find_item,
    list_items,
    list_of,
    object_body,
    text_of,
)
from app.cloud.monitor.azure_time import stamp
from app.cloud.monitor.common import Problem, Reply
from app.cloud.topics import push as topic_push
from app.models import CloudMonitorItem

NOTICE_KIND = "notification"
ARM_TYPE = "Microsoft.Insights/actionGroups"
# The receivers of a group, and the fields each one must have (as the facts list them).
RECEIVERS: dict[str, tuple[str, ...]] = {
    "emailReceivers": ("name", "emailAddress"),
    "smsReceivers": ("name", "countryCode", "phoneNumber"),
    "webhookReceivers": ("name", "serviceUri"),
    "itsmReceivers": ("name", "workspaceId", "connectionId", "ticketConfiguration", "region"),
    "azureAppPushReceivers": ("name", "emailAddress"),
    "automationRunbookReceivers": (
        "automationAccountId",
        "runbookName",
        "webhookResourceId",
        "isGlobalRunbook",
    ),
    "voiceReceivers": ("name", "countryCode", "phoneNumber"),
    "logicAppReceivers": ("name", "resourceId", "callbackUrl"),
    "azureFunctionReceivers": ("name", "functionAppResourceId", "functionName", "httpTriggerUrl"),
    "armRoleReceivers": ("name", "roleId"),
    "eventHubReceivers": ("name", "eventHubNameSpace", "eventHubName", "subscriptionId"),
}


def _checked(body: Mapping[str, Any]) -> dict[str, Any]:
    """The group's properties, checked: a short name, an enabled flag, and each receiver's
    fields."""
    props = body.get("properties")
    if not isinstance(props, dict):
        raise Problem("invalid", "The properties object is required.")
    text_of(props.get("groupShortName"), "group short name")
    if not isinstance(props.get("enabled"), bool):
        raise Problem("invalid", "The enabled flag must be true or false.")
    for key, fields in RECEIVERS.items():
        for receiver in list_of(props.get(key) or [], key):
            if not isinstance(receiver, dict):
                raise Problem("invalid", f"Each receiver in {key} must be an object.")
            for field in fields:
                if field == "isGlobalRunbook":
                    if not isinstance(receiver.get(field), bool):
                        raise Problem("invalid", "isGlobalRunbook must be true or false.")
                else:
                    text_of(receiver.get(field), f"{field} of a receiver")
    return props


def _resource(
    text: str, name: str, body: Mapping[str, Any], props: dict[str, Any]
) -> dict[str, Any]:
    return {
        "id": text,
        "name": name,
        "type": ARM_TYPE,
        "location": body.get("location", "Global"),
        "tags": body.get("tags") or {},
        "properties": props,
    }


def _text_of_path(names: Mapping[str, str]) -> str:
    return arm_id(names["sub"], names["rg"], "actionGroups", names["name"])


async def _item(call: Call, names: Mapping[str, str]) -> tuple[str, str, CloudMonitorItem | None]:
    text = _text_of_path(names)
    scope, key = arm_key(text, "actiongroups")
    return text, key, await find_item(call.session, GROUP_KIND, scope, key)


async def get(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> dict[str, Any]:
    text, _, item = await _item(call, names)
    allow(caller, text.lower())
    if item is None:
        raise Problem("missing", "The action group does not exist.")
    return item.settings["resource"]


async def put(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> Reply:
    """Makes the group, or changes it. Answers 201 when it makes the group, and 200 when it changes
    it."""
    text = _text_of_path(names)
    allow(caller, text.lower())
    body = object_body(call.request)
    resource = _resource(text, names["name"], body, _checked(body))
    scope, key = arm_key(text, "actiongroups")
    item = await find_item(call.session, GROUP_KIND, scope, key)
    if item is None:
        call.session.add(
            CloudMonitorItem(
                cloud=NAME,
                scope=scope,
                kind=GROUP_KIND,
                name=key,
                settings={"id": text, "resource": resource},
            )
        )
        return Reply(201, body=resource)
    item.settings = {"id": text, "resource": resource}
    return Reply(200, body=resource)


async def patch(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> dict[str, Any]:
    """Turns the group on or off: the body's `enabled` flag."""
    text, _, item = await _item(call, names)
    allow(caller, text.lower())
    if item is None:
        raise Problem("missing", "The action group does not exist.")
    body = object_body(call.request)
    if not isinstance(body.get("enabled"), bool):
        raise Problem("invalid", "The enabled flag must be true or false.")
    settings = copy.deepcopy(item.settings)
    settings["resource"]["properties"]["enabled"] = body["enabled"]
    item.settings = settings
    return settings["resource"]


async def delete(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> Reply:
    text, _, item = await _item(call, names)
    allow(caller, text.lower())
    if item is None:
        raise Problem("missing", "The action group does not exist.")
    await call.session.delete(item)
    return Reply(200)


async def list_in_subscription(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> dict[str, Any]:
    return await list_items(
        call, caller, GROUP_KIND, f"/subscriptions/{names['sub'].lower()}", exact=False
    )


async def list_in_group(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> dict[str, Any]:
    scope = f"/subscriptions/{names['sub'].lower()}/resourcegroups/{names['rg'].lower()}"
    return await list_items(call, caller, GROUP_KIND, scope, exact=True)


async def create_notifications(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> Reply:
    """Queues a test notification to the group's web addresses and emails. Answers 202 with the
    address where its state is read."""
    text, key, item = await _item(call, names)
    allow(caller, text.lower())
    if item is None:
        raise Problem("missing", "The action group does not exist.")
    body = object_body(call.request)
    alert_type = text_of(body.get("alertType"), "alert type")
    notice = uuid4().hex
    scope, _ = arm_key(text, "actiongroups")
    message = json.dumps(
        {"alertType": alert_type, "group": key, "notificationId": notice, "at": stamp(call.now)},
        sort_keys=True,
    ).encode("utf-8")
    details: list[dict[str, str]] = []
    for action in actions_of([item.settings["resource"]["properties"]]):
        if action.kind not in ("push", "email"):
            details.append(
                {"receiver": action.target, "status": "Not sent: this server has no service for it"}
            )
            continue
        # One receiver that cannot be sent to is recorded in its detail; the others are still
        # queued.
        request = {"url": action.target} if action.kind == "push" else {"email": action.target}
        try:
            await _queue(call, request, message)
            details.append({"receiver": action.target, "status": "Queued"})
        except Problem as problem:
            details.append({"receiver": action.target, "status": f"Not sent: {problem.message}"})
    call.session.add(
        CloudMonitorItem(
            cloud=NAME,
            scope=scope,
            kind=NOTICE_KIND,
            name=notice,
            settings={
                "group": key,
                "state": "Queued",
                "createdTime": stamp(call.now),
                "actionDetails": details,
                "groupResourceId": text,
            },
        )
    )
    location = f"{text}/notificationStatus/{notice}"
    return Reply(202, body=None, headers={"Location": location})


async def _queue(call: Call, request: dict[str, str], message: bytes) -> None:
    """Puts one message in our push queue. A refusal of the address is the alert's refusal."""
    try:
        await topic_push.enqueue(
            call.session,
            cloud=NAME,
            request=request,
            body=message,
            retry=alarms.DEFAULT_RETRY,
            answers=alarms.DEFAULT_ANSWERS,
            settings=call.settings,
            now=call.now,
        )
    except topic_push.PushRefused as refused:
        raise Problem("invalid", str(refused)) from None


async def notification_status(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> dict[str, Any]:
    text, key, item = await _item(call, names)
    allow(caller, text.lower())
    scope, _ = arm_key(text, "actiongroups")
    notice = await find_item(call.session, NOTICE_KIND, scope, names["notificationId"])
    if item is None or notice is None or notice.settings.get("group") != key:
        raise Problem("missing", "The notification does not exist.")
    settings = notice.settings
    answer: dict[str, Any] = {
        "state": settings["state"],
        "context": {"groupResourceId": text},
        "createdTime": settings["createdTime"],
        "actionDetails": settings.get("actionDetails", []),
    }
    return answer


async def subscribe(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> Reply:
    """Turns on one receiver of the group, by its name."""
    text, _, item = await _item(call, names)
    allow(caller, text.lower())
    if item is None:
        raise Problem("missing", "The action group does not exist.")
    receiver_name = text_of(object_body(call.request).get("receiverName"), "receiver name")
    settings = copy.deepcopy(item.settings)
    props = settings["resource"]["properties"]
    found = False
    for key in RECEIVERS:
        for receiver in props.get(key) or []:
            if isinstance(receiver, dict) and receiver.get("name") == receiver_name:
                receiver["status"] = "Enabled"
                found = True
    if not found:
        raise Problem("invalid", "The group has no receiver with that name.")
    item.settings = settings
    return Reply(200)
