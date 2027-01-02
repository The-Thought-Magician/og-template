"""Google Pub/Sub and Cloud Tasks. The request's address picks the API, and the API's address is
the token's audience: `pubsub` or `cloudtasks` at googleapis.com, or our own host.

The REST form only: the official clients are told `transport="rest"`, because gRPC is not
served, so StreamingPull is refused, and the docs show the loop with pull.

Also served here: /google/push/keys, the key set that checks our pushes' tokens.
"""

import json
import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from urllib.parse import unquote

from starlette.responses import Response

from app.cloud import auth, google_hosts
from app.cloud.call import Call, Refused
from app.cloud.topics import feeds
from app.cloud.topics import google_pubsub as pubsub
from app.cloud.topics import google_push as push_keys
from app.cloud.topics import google_schema as schemas
from app.cloud.topics import google_subs as subs
from app.cloud.topics import google_tasks as tasks
from app.cloud.topics import google_values as v

PUBSUB = re.compile(r"/v1/projects/[^/]+/(topics|subscriptions|snapshots|schemas)(/|:|$)")
TASKS = re.compile(r"/v2/projects/[^/]+/locations(/|:|$)")
KEYS = "/google/push/keys"
INTERNAL = Refused("INTERNAL", "The server failed. Try again.", 500)
STORE = Refused("INVALID_ARGUMENT", "A value holds a character that cannot be stored.", 400)
IAM = "Access policies are not built: this server has no IAM, so no policy is kept."
CMEK = "Customer keys are not built: Google keeps the keys of this server's data."
IAM_VERBS = ("getIamPolicy", "setIamPolicy", "testIamPermissions")
# Tasks are not filtered by a queue prefix: their names are task IDs, not queue names.
LISTS = ("topics", "subscriptions", "snapshots", "queues")
Handler = Callable[[Call, str, str], Awaitable[dict[str, Any]]]

# Pub/Sub calls by `METHOD shape`: a verb is joined to the shape with a colon.
PUBSUB_TABLE: dict[str, Handler] = {
    "PUT topics/{}": pubsub.create_topic,
    "GET topics/{}": pubsub.get_topic,
    "PATCH topics/{}": pubsub.patch_topic,
    "DELETE topics/{}": pubsub.delete_topic,
    "POST topics/{}:publish": pubsub.publish,
    "GET topics/{}/subscriptions": pubsub.topic_subscriptions,
    "GET topics/{}/snapshots": pubsub.topic_snapshots,
    "PUT subscriptions/{}": subs.create_subscription,
    "GET subscriptions/{}": subs.get_subscription,
    "PATCH subscriptions/{}": subs.patch_subscription,
    "DELETE subscriptions/{}": subs.delete_subscription,
    "POST subscriptions/{}:pull": subs.pull,
    "POST subscriptions/{}:acknowledge": subs.acknowledge,
    "POST subscriptions/{}:modifyAckDeadline": subs.modify_ack_deadline,
    "POST subscriptions/{}:modifyPushConfig": subs.modify_push_config,
    "POST subscriptions/{}:detach": subs.detach,
    "POST subscriptions/{}:seek": subs.seek,
    "PUT snapshots/{}": pubsub.create_snapshot,
    "GET snapshots/{}": pubsub.get_snapshot,
    "PATCH snapshots/{}": pubsub.patch_snapshot,
    "DELETE snapshots/{}": pubsub.delete_snapshot,
}


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    if PUBSUB.match(raw_path) is not None:
        return google_hosts.only(headers, "pubsub")
    if TASKS.match(raw_path) is not None:
        return google_hosts.only(headers, "cloudtasks")
    return raw_path == KEYS


def _parts(raw: str) -> tuple[list[str], str]:
    """The decoded segments of an address, and the verb of its last one (`name:verb`)."""
    head, _, last = raw.rpartition("/")
    name, _, verb = last.partition(":")
    segments = (head + "/" + name).split("/")[1:]
    return [unquote(part) for part in segments], verb


def _shape(parts: list[str]) -> str:
    """The names are the odd segments: `queues/q/tasks/t` becomes `queues/{}/tasks/{}`."""
    return "/".join("{}" if index % 2 else part for index, part in enumerate(parts))


def _unknown() -> Refused:
    return Refused("NOT_FOUND", "This Pub/Sub or Cloud Tasks call is not known.", 404)


def _visible(prefix: str | None, name: str) -> None:
    """A key with a prefix may use only the names that start with it."""
    if not feeds.allowed(prefix, name):
        raise Refused("PERMISSION_DENIED", "This key may not use that name.", 403)


def _leaf(item: Any) -> str:
    text = item if isinstance(item, str) else str(item.get("name", ""))
    return text.rsplit("/", 1)[-1]


def _filter(result: dict[str, Any], prefix: str | None) -> dict[str, Any]:
    """A list shows only the names the key may see."""
    for key in LISTS:
        if key in result:
            result[key] = [item for item in result[key] if feeds.allowed(prefix, _leaf(item))]
    return result


async def _pubsub(call: Call, prefix: str | None) -> dict[str, Any]:
    segments, verb = _parts(call.request.raw_path)
    project, kind = segments[2], segments[3]
    if verb in IAM_VERBS:
        raise v.later(IAM)
    if kind == "schemas":
        return await schemas.route(call, project, segments, verb, prefix)
    if len(segments) == 4:
        if call.request.method != "GET":
            raise _unknown()
        lists = {
            "topics": pubsub.list_topics,
            "subscriptions": subs.list_subscriptions,
            "snapshots": pubsub.list_snapshots,
        }
        return _filter(await lists[kind](call, project), prefix)
    name = v.name_of(v.TOPIC_ID if kind == "topics" else v.SUB_ID, segments[4], "The name")
    _visible(prefix, name)
    shape = f"{kind}/{{}}" + (f"/{segments[5]}" if len(segments) > 5 else "")
    key = f"{call.request.method} {shape}" + (f":{verb}" if verb else "")
    handler = PUBSUB_TABLE.get(key)
    if handler is None:
        raise _unknown()
    return await handler(call, project, name)


async def _tasks(call: Call, prefix: str | None) -> dict[str, Any]:
    segments, verb = _parts(call.request.raw_path)
    project = segments[2]
    tail = segments[3:]
    method = call.request.method
    region = call.settings.cloud_region
    if len(tail) <= 2:
        # The location list, or one location.
        if method != "GET":
            raise _unknown()
        if len(tail) == 1:
            return tasks.list_locations(project, region)
        return tasks.get_location(project, tail[1], region)
    location, rest = tail[1], tail[2:]
    if location != region:
        raise v.missing(f"Location not found: projects/{project}/locations/{location}.")
    if rest[0] == "cmekConfig":
        raise v.later(CMEK)
    if rest[0] == "operations":
        raise v.missing("Operation not found: batch operations are answered done and not kept.")
    if verb in IAM_VERBS:
        raise v.later(IAM)
    if rest[0] != "queues":
        raise _unknown()
    return _filter(await _queues(call, project, location, rest, method, verb, prefix), prefix)


async def _queues(
    call: Call,
    project: str,
    location: str,
    rest: list[str],
    method: str,
    verb: str,
    prefix: str | None,
) -> dict[str, Any]:
    if method == "POST" and rest == ["queues"]:
        body = v.parse(call.request.body)
        start = f"projects/{project}/locations/{location}/queues/"
        given = v.text_of(body.get("name"), "name")
        if not given.startswith(start):
            raise v.bad("The queue's name must be a queue of this parent.")
        queue = v.name_of(v.QUEUE_ID, given[len(start) :], "The queue name")
        _visible(prefix, queue)
        return await tasks.create_queue(call, project, location, queue)
    if method == "GET" and rest == ["queues"]:
        if v.query_of(call.request.query).get("filter"):
            raise v.later("Queue filters are not built: every queue is listed.")
        return await tasks.list_queues(call, project, location)
    queue = v.name_of(v.QUEUE_ID, rest[1], "The queue name") if len(rest) > 1 else ""
    _visible(prefix, queue)
    task = rest[3] if len(rest) > 3 else ""
    key = f"{method} {_shape(rest)}" + (f":{verb}" if verb else "")
    calls: dict[str, Callable[[], Awaitable[dict[str, Any]]]] = {
        "PATCH queues/{}": lambda: tasks.patch_queue(call, project, location, queue),
        "GET queues/{}": lambda: tasks.get_queue(call, project, location, queue),
        "DELETE queues/{}": lambda: tasks.delete_queue(call, project, location, queue),
        "POST queues/{}:pause": lambda: tasks.set_state(call, project, location, queue, "paused"),
        "POST queues/{}:resume": lambda: tasks.set_state(call, project, location, queue, "running"),
        "POST queues/{}:purge": lambda: tasks.purge_queue(call, project, location, queue),
        "POST queues/{}/tasks": lambda: tasks.create_task(call, project, location, queue),
        "POST queues/{}/tasks:buffer": lambda: tasks.buffer_task(
            call, project, location, queue, ""
        ),
        "POST queues/{}/tasks/{}:buffer": lambda: tasks.buffer_task(
            call, project, location, queue, task
        ),
        "GET queues/{}/tasks": lambda: tasks.list_tasks(call, project, location, queue),
        "POST queues/{}/tasks:batchCreate": lambda: tasks.batch_create(
            call, project, location, queue
        ),
        "POST queues/{}/tasks:batchDelete": lambda: tasks.batch_delete(
            call, project, location, queue
        ),
        "GET queues/{}/tasks/{}": lambda: tasks.get_task(call, project, location, queue, task),
        "DELETE queues/{}/tasks/{}": lambda: tasks.delete_task(
            call, project, location, queue, task
        ),
        "POST queues/{}/tasks/{}:run": lambda: tasks.run_task(call, project, location, queue, task),
    }
    if key not in calls:
        raise _unknown()
    return await calls[key]()


async def answer(call: Call) -> Response:
    raw = call.request.raw_path
    if raw == KEYS:
        keys = await push_keys.signing_keys(call.session, call.settings)
        return Response(json.dumps(keys), 200, media_type="application/json")
    api = "pubsub" if PUBSUB.match(raw) else "cloudtasks"
    caller = await auth.google_caller(call, api)  # raises Refused when the token is wrong
    if api == "pubsub":
        result = await _pubsub(call, caller.queue_prefix)
    else:
        result = await _tasks(call, caller.queue_prefix)
    return Response(json.dumps(result), 200, media_type="application/json")


def render(refused: Refused, request_id: str) -> Response:
    body = {"error": {"code": refused.status, "message": refused.message, "status": refused.code}}
    return Response(json.dumps(body), refused.status, media_type="application/json")
