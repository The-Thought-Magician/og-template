"""Cloud Tasks queues, tasks, batches and locations. A queue is a feed row whose scope is
`project/location`. A task is a waiting push row of its queue, with its name in the request, so
a task is dispatched by the topics' sender with Cloud Tasks' retry rules.

A task that is done or has used up its retries is not listed: its row stays dead and hidden.
"""

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select

from app.cloud.call import Call
from app.cloud.topics import feeds, google_push, push
from app.cloud.topics import google_values as v
from app.cloud.topics.google_tasks_target import http_request, target_json, target_of
from app.models import CloudFeed, CloudPush

MAX_AHEAD = timedelta(days=30)
BATCH_CREATE_TYPE = "type.googleapis.com/google.cloud.tasks.v2.BatchCreateTasksResponse"
QUEUE_REFUSED = {
    "stackdriverLoggingConfig": "Cloud Logging is not built: this server writes no task logs.",
    "appEngineRoutingOverride": "App Engine queues are not built.",
}
TASK_REFUSED = {
    "appEngineHttpRequest": "App Engine tasks are not built: send an HTTP request instead.",
    "retryConfig": "Retry settings on one task are not built: the queue's retry settings apply.",
}
QUEUE_MASK = {"rateLimits", "retryConfig", "httpTarget"}
DEFAULT_RATE = {"maxDispatchesPerSecond": 500.0, "maxConcurrentDispatches": 1000}


def _refuse_set(body: dict[str, Any], why: dict[str, str]) -> None:
    """Refuses a field that is sent, even as an empty object: an empty message is still set.
    A task that sends appEngineHttpRequest: {} must not go to the queue's HTTP target instead."""
    for field, sentence in why.items():
        if body.get(field) is not None:
            raise v.later(sentence)


def queue_name(project: str, location: str, queue: str) -> str:
    return f"projects/{project}/locations/{location}/queues/{queue}"


def task_name(project: str, location: str, queue: str, task: str) -> str:
    return f"{queue_name(project, location, queue)}/tasks/{task}"


def _scope(project: str, location: str) -> str:
    return f"{project}/{location}"


async def _queue_row(call: Call, project: str, location: str, queue: str) -> CloudFeed | None:
    row = await feeds.feed(call.session, "google", _scope(project, location), queue)
    return row if row is not None and row.settings.get("kind") == "queue" else None


async def _queue_or_missing(call: Call, project: str, location: str, queue: str) -> CloudFeed:
    row = await _queue_row(call, project, location, queue)
    if row is None:
        raise v.missing(f"Queue not found: {queue_name(project, location, queue)}.")
    return row


def queue_json(project: str, location: str, queue: str, settings: dict[str, Any]) -> dict[str, Any]:
    """The queue as Cloud Tasks shows it. Rate and pause come from the sender's limits, so what
    the sender dispatches and what the queue says are the same numbers."""
    limits = push.limits(settings)
    out: dict[str, Any] = {
        "name": queue_name(project, location, queue),
        "state": "PAUSED" if limits.paused else "RUNNING",
        "rateLimits": {
            "maxDispatchesPerSecond": limits.per_second,
            "maxConcurrentDispatches": limits.concurrent,
            "maxBurstSize": limits.burst,
        },
        "retryConfig": _retry_json(settings["retry"]),
    }
    if settings.get("target") is not None:
        out["httpTarget"] = target_json(settings["target"])
    return out


def _retry_json(retry: dict[str, Any]) -> dict[str, Any]:
    """The retry config as JSON: each duration is a string such as 3600s, as Cloud Tasks writes."""
    out = dict(retry)
    for key in ("minBackoff", "maxBackoff", "maxRetryDuration"):
        out[key] = v.duration_text(retry[key])
    return out


def _default_settings() -> dict[str, Any]:
    return {
        "kind": "queue",
        "state": "running",
        "rate": dict(DEFAULT_RATE),
        "retry": dict(google_push.TASK_RETRY),
    }


def _queue_settings(body: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    _refuse_set(body, QUEUE_REFUSED)
    out = {**base, "rate": dict(base["rate"]), "retry": dict(base["retry"])}
    if "rateLimits" in body:
        rate = body["rateLimits"] or {}
        if "maxDispatchesPerSecond" in rate:
            out["rate"]["maxDispatchesPerSecond"] = _rate(rate["maxDispatchesPerSecond"])
        if "maxConcurrentDispatches" in rate:
            out["rate"]["maxConcurrentDispatches"] = v.whole(
                rate["maxConcurrentDispatches"], "maxConcurrentDispatches", 1, 5000, 1000
            )
    if "retryConfig" in body:
        out["retry"] = _retry(body["retryConfig"] or {}, out["retry"])
    if "httpTarget" in body:
        out["target"] = target_of(body["httpTarget"])
    # The sender reads the limits by its own names (push.limits), so they are kept beside the rate.
    out["max_per_second"] = float(out["rate"]["maxDispatchesPerSecond"])
    out["max_concurrent"] = int(out["rate"]["maxConcurrentDispatches"])
    return out


def _rate(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 500:
        raise v.bad("maxDispatchesPerSecond must be above 0 and at most 500.")
    return float(value)


def _retry(given: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    if "maxAttempts" in given:
        out["maxAttempts"] = v.whole(given["maxAttempts"], "maxAttempts", -1, 100000, -1)
    if "maxRetryDuration" in given:
        window = v.seconds_of(given["maxRetryDuration"], "maxRetryDuration", timedelta(0), v.MONTH)
        out["maxRetryDuration"] = window or 0
    for key in ("minBackoff", "maxBackoff"):
        if key in given:
            # Not 0: a zero wait would send the retries back to back, with no pause at all.
            seconds = v.seconds_of(given[key], key, timedelta(seconds=0.1), timedelta(hours=1))
            out[key] = seconds or 0.1
    if "maxDoublings" in given:
        out["maxDoublings"] = v.whole(given["maxDoublings"], "maxDoublings", 0, 100, 16)
    return out


async def create_queue(call: Call, project: str, location: str, queue: str) -> dict[str, Any]:
    if await _queue_row(call, project, location, queue) is not None:
        raise v.exists(f"Queue already exists: {queue_name(project, location, queue)}.")
    body = v.parse(call.request.body)
    _check_name(body.get("name"), project, location, queue, "queues")
    row = CloudFeed(
        cloud="google",
        scope=_scope(project, location),
        name=queue,
        settings=_queue_settings(body, _default_settings()),
    )
    call.session.add(row)
    await call.session.flush()
    return queue_json(project, location, queue, row.settings)


def _check_name(given: Any, project: str, location: str, queue: str, kind: str) -> None:
    """A body's name, when sent, must be the resource the path names."""
    if given is None or given == "":
        return
    if given != f"projects/{project}/locations/{location}/{kind}/{queue}":
        raise v.bad("The name in the body must be the resource in the address.")


async def patch_queue(call: Call, project: str, location: str, queue: str) -> dict[str, Any]:
    """Updates the queue, or creates it when it is not there, as Cloud Tasks' patch does."""
    body = v.parse(call.request.body)
    _check_name(body.get("name"), project, location, queue, "queues")
    mask = v.query_of(call.request.query).get("updateMask", "")
    names = v.mask_of(mask) if mask.strip() else None
    for name in names or ():
        if name == "state":
            raise v.bad("The state of a queue changes only by pause and resume.")
        if name not in QUEUE_MASK and name not in QUEUE_REFUSED:
            raise v.bad(f"{name} cannot be changed.")
    if names and "httpTarget" in names and "httpTarget" not in body:
        raise v.bad("Send httpTarget in the body to change it: clearing it by mask is not built.")
    changed = {k: body[k] for k in (names or body) if k in body}
    row = await _queue_row(call, project, location, queue)
    if row is None:
        row = CloudFeed(
            cloud="google",
            scope=_scope(project, location),
            name=queue,
            settings=_queue_settings(changed, _default_settings()),
        )
        call.session.add(row)
    else:
        row.settings = _queue_settings(changed, row.settings)
    await call.session.flush()
    return queue_json(project, location, queue, row.settings)


async def get_queue(call: Call, project: str, location: str, queue: str) -> dict[str, Any]:
    row = await _queue_or_missing(call, project, location, queue)
    return queue_json(project, location, queue, row.settings)


async def list_queues(call: Call, project: str, location: str) -> dict[str, Any]:
    query = v.query_of(call.request.query)
    size, token = v.page_of(query)
    found = await call.session.scalars(
        select(CloudFeed).where(
            CloudFeed.cloud == "google", CloudFeed.scope == _scope(project, location)
        )
    )
    rows = [row for row in found if row.settings.get("kind") == "queue"]
    page, following = v.window(rows, token, size, lambda row: row.name)
    out: dict[str, Any] = {
        "queues": [queue_json(project, location, row.name, row.settings) for row in page]
    }
    if following:
        out["nextPageToken"] = following
    return out


async def delete_queue(call: Call, project: str, location: str, queue: str) -> dict[str, Any]:
    await call.session.delete(await _queue_or_missing(call, project, location, queue))
    return {}


async def set_state(
    call: Call, project: str, location: str, queue: str, state: str
) -> dict[str, Any]:
    row = await _queue_or_missing(call, project, location, queue)
    # The sender holds the pushes of a paused queue: it reads the state the pause sets.
    await push.set_paused(call.session, row, state == "paused")
    return queue_json(project, location, queue, row.settings)


async def purge_queue(call: Call, project: str, location: str, queue: str) -> dict[str, Any]:
    """Removes the tasks created before now. Irreversible, as Cloud Tasks' purge is."""
    row = await _queue_or_missing(call, project, location, queue)
    await call.session.execute(
        delete(CloudPush).where(
            CloudPush.feed_id == row.id,
            CloudPush.state == "waiting",
            CloudPush.first_at <= call.now,
        )
    )
    return queue_json(project, location, queue, row.settings)


async def _task_row(call: Call, queue: CloudFeed, task: str) -> CloudPush | None:
    found = await call.session.scalars(
        select(CloudPush).where(
            CloudPush.feed_id == queue.id,
            CloudPush.state == "waiting",
            CloudPush.request["task"].astext == task,
        )
    )
    return found.first()


def task_json(
    project: str, location: str, queue: str, row: CloudPush, full: bool
) -> dict[str, Any]:
    request = row.request
    http: dict[str, Any] = {
        "url": request["url"],
        "httpMethod": request["method"],
        "headers": request["user_headers"],
    }
    if full and row.body:
        http["body"] = v.encode(row.body)
    if request.get("oidc"):
        http["oidcToken"] = {
            "serviceAccountEmail": request["oidc"]["email"],
            "audience": request["oidc"]["audience"],
        }
    return {
        "name": task_name(project, location, queue, request["task"]),
        "httpRequest": http,
        "scheduleTime": request["scheduled"],
        "createTime": v.stamp(row.first_at),
        "dispatchCount": row.attempts,
        "responseCount": row.attempts if row.last_status is not None else 0,
        "view": "FULL" if full else "BASIC",
    }


async def _create(
    call: Call, project: str, location: str, queue: CloudFeed, body: dict[str, Any], full: bool
) -> dict[str, Any]:
    task = body.get("task")
    if not isinstance(task, dict):
        raise v.bad("task is required.")
    _refuse_set(task, TASK_REFUSED)
    tid = task.get("name")
    queue_id = queue.name
    if tid in (None, ""):
        tid = uuid.uuid4().hex
    else:
        prefix = queue_name(project, location, queue_id) + "/tasks/"
        if not str(tid).startswith(prefix):
            raise v.bad("The task's name must be a task of this queue.")
        tid = str(tid)[len(prefix) :]
    v.name_of(v.TASK_ID, tid, "The task ID")
    if await _task_row(call, queue, tid) is not None:
        raise v.exists(f"Task already exists: {task_name(project, location, queue_id, tid)}.")
    scheduled = v.instant(task.get("scheduleTime"), "scheduleTime") or call.now
    if scheduled > call.now + MAX_AHEAD:
        raise v.bad("A task can be scheduled at most 30 days ahead.")
    # Accepted and checked, but the sender's timeout is fixed at 10 seconds; see the docs.
    v.seconds_of(
        task.get("dispatchDeadline"),
        "dispatchDeadline",
        timedelta(seconds=15),
        timedelta(minutes=30),
    )
    http = http_request(
        task.get("httpRequest"), call.settings.cloud_push_local, queue.settings.get("target")
    )
    headers = {
        **http["headers"],
        "User-Agent": "Google-Cloud-Tasks",
        "X-CloudTasks-QueueName": queue_id,
        "X-CloudTasks-TaskName": tid,
    }
    # A token is not made here: the sender signs the push when it sends it, from "oidc" below.
    row = await google_push.queue_push(
        call.session,
        call.settings,
        feed=queue,
        request={
            "task": tid,
            "url": http["url"],
            "method": http["method"],
            "headers": headers,
            "user_headers": http["headers"],
            "oidc": http["oidc"],
            "scheduled": v.stamp(scheduled),
        },
        body=http["body"],
        retry=google_push.task_retry(queue.settings["retry"]),
        answers=google_push.TASK_ANSWERS,
        now=call.now,
        at=scheduled,
    )
    return task_json(project, location, queue_id, row, full)


async def create_task(call: Call, project: str, location: str, queue: str) -> dict[str, Any]:
    row = await _queue_or_missing(call, project, location, queue)
    body = v.parse(call.request.body)
    full = v.is_full(body.get("responseView"))
    return await _create(call, project, location, row, body, full)


async def get_task(
    call: Call, project: str, location: str, queue: str, task: str
) -> dict[str, Any]:
    row = await _queue_or_missing(call, project, location, queue)
    found = await _task_or_missing(call, row, task)
    full = v.is_full(v.query_of(call.request.query).get("responseView"))
    return task_json(project, location, queue, found, full)


async def _task_or_missing(call: Call, queue: CloudFeed, task: str) -> CloudPush:
    found = await _task_row(call, queue, task)
    if found is None:
        raise v.missing(f"Task not found: {task}.")
    return found


async def list_tasks(call: Call, project: str, location: str, queue: str) -> dict[str, Any]:
    row = await _queue_or_missing(call, project, location, queue)
    query = v.query_of(call.request.query)
    size, token = v.page_of(query)
    found = await call.session.scalars(
        select(CloudPush).where(CloudPush.feed_id == row.id, CloudPush.state == "waiting")
    )
    tasks = [each for each in found if "task" in each.request]
    page, following = v.window(tasks, token, size, lambda each: each.request["task"])
    full = v.is_full(query.get("responseView"))
    out: dict[str, Any] = {
        "tasks": [task_json(project, location, queue, each, full) for each in page]
    }
    if following:
        out["nextPageToken"] = following
    return out


async def delete_task(
    call: Call, project: str, location: str, queue: str, task: str
) -> dict[str, Any]:
    row = await _queue_or_missing(call, project, location, queue)
    await call.session.delete(await _task_or_missing(call, row, task))
    return {}


async def run_task(
    call: Call, project: str, location: str, queue: str, task: str
) -> dict[str, Any]:
    """Dispatches the task now, even when the queue is paused or at its rate."""
    row = await _queue_or_missing(call, project, location, queue)
    found = await _task_or_missing(call, row, task)
    found.next_at = call.now
    await call.session.flush()
    full = v.is_full(v.parse(call.request.body).get("responseView"))
    return task_json(project, location, queue, found, full)


async def buffer_task(
    call: Call, project: str, location: str, queue: str, task: str
) -> dict[str, Any]:
    """Buffers one body as a task of the queue's HTTP target, which gives the URL and method. The
    task ID is made when the path gives none, as Cloud Tasks does."""
    row = await _queue_or_missing(call, project, location, queue)
    if row.settings.get("target") is None:
        raise v.precondition("The queue has no HTTP target: set httpTarget on the queue first.")
    data = v.parse(call.request.body).get("body") or {}
    if not isinstance(data, dict):
        raise v.bad("body must be an HttpBody object.")
    if data.get("extensions"):
        raise v.later("HttpBody extensions are not built: send contentType and data only.")
    headers: dict[str, str] = {}
    if data.get("contentType"):
        headers["Content-Type"] = v.text_of(data["contentType"], "contentType")
    task_body: dict[str, Any] = {"httpRequest": {"headers": headers, "body": data.get("data", "")}}
    if task:
        task_body["name"] = task_name(project, location, queue, task)
    made = await _create(call, project, location, row, {"task": task_body}, False)
    return {"task": made}


def _operation(project: str, location: str, response: dict[str, Any]) -> dict[str, Any]:
    """The batch is done when the call returns, so the operation is answered as done. Its
    name is not kept, so a poll of it finds nothing."""
    name = f"projects/{project}/locations/{location}/operations/{uuid.uuid4().hex}"
    return {"name": name, "done": True, "response": response}


async def batch_create(call: Call, project: str, location: str, queue: str) -> dict[str, Any]:
    """All or nothing: one task refused refuses the batch, and nothing is kept."""
    row = await _queue_or_missing(call, project, location, queue)
    body = v.parse(call.request.body)
    requests = body.get("requests")
    if not isinstance(requests, list) or not 1 <= len(requests) <= 100:
        raise v.bad("A batch needs from 1 to 100 task requests.")
    made: list[dict[str, Any]] = []
    for each in requests:
        if not isinstance(each, dict):
            raise v.bad("Each task request must be an object.")
        made.append(await _create(call, project, location, row, each, False))
    # The client reads the answer as a BatchCreateTasksResponse, so its type is named.
    answer = {"@type": BATCH_CREATE_TYPE, "tasks": made}
    return _operation(project, location, answer)


async def batch_delete(call: Call, project: str, location: str, queue: str) -> dict[str, Any]:
    row = await _queue_or_missing(call, project, location, queue)
    body = v.parse(call.request.body)
    names = body.get("names")
    if not isinstance(names, list) or not 1 <= len(names) <= 1000:
        raise v.bad("A batch delete needs from 1 to 1000 task names.")
    prefix = queue_name(project, location, queue) + "/tasks/"
    for name in names:
        text = v.text_of(name, "A task name")
        if not text.startswith(prefix):
            raise v.bad("Each task name must be a task of this queue.")
        found = await _task_row(call, row, text[len(prefix) :])
        if found is not None:
            await call.session.delete(found)
    return _operation(project, location, {"tasks": []})


def location_json(project: str, region: str) -> dict[str, Any]:
    return {"name": f"projects/{project}/locations/{region}", "locationId": region}


def list_locations(project: str, region: str) -> dict[str, Any]:
    return {"locations": [location_json(project, region)]}


def get_location(project: str, location: str, region: str) -> dict[str, Any]:
    if location != region:
        raise v.missing(f"Location not found: projects/{project}/locations/{location}.")
    return location_json(project, region)
