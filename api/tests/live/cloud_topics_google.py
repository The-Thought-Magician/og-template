# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
# The SDK is not installed here, so its objects have no type.
# pyright: reportAttributeAccessIssue=false, reportIndexIssue=false
"""Runs the official Google Pub/Sub and Cloud Tasks clients (REST) against a running server.

It prints each check that passed, and exits 1 if one failed.

It is not part of the test run. Set these first, with the key file that `key add --cloud google`
printed (scripts/cloud_try.sh keeps it as `api/.cloud-try/2/google.json`):

    GOOGLE_TOPICS_ENDPOINT   the server address, for example http://127.0.0.1:8221
    GOOGLE_KEY_FILE          the service account key file, as a path
    PUSH_RECEIVER_PORT       optional: where this script's push receiver listens, default 8299
    CLOUD_PUSH_LOCAL=true    must be set in the server's environment, so it may send to 127.0.0.1

Then run:
    uv run -q --no-project --python 3.13 --with google-cloud-pubsub --with google-cloud-tasks \
        python tests/live/cloud_topics_google.py
It makes and deletes its own topics, subscriptions, snapshots and queues, whose names start with
"live-". Calls this server does not build (IAM, schemas) are checked to be refused.
"""

import json
import os
import sys
import threading
import uuid
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

from google.api_core import exceptions as errors
from google.cloud import pubsub_v1, tasks_v2
from google.oauth2 import service_account

PASSED: list[str] = []
FAILED: list[str] = []
RECEIVED: list[dict[str, Any]] = []
GOT_PUSH = threading.Event()


def check[T](label: str, action: Callable[[], T]) -> T | None:
    try:
        result = action()
    except Exception as error:  # Every failure is reported, and the run goes on.
        FAILED.append(f"{label}: {type(error).__name__}: {error}")
        print(f"FAILED {label}: {type(error).__name__}: {error}")
        return None
    PASSED.append(label)
    print(f"passed {label}")
    return result


def refused(label: str, code: int, action: Callable[[], Any]) -> None:
    """The call must be refused with this HTTP status, as the cloud would."""

    def expect() -> None:
        try:
            action()
        except errors.GoogleAPICallError as error:
            if error.code != code:
                raise AssertionError(f"answered {error.code}, expected {code}") from None
            return
        raise AssertionError(f"accepted, expected a refusal with {code}")

    check(label, expect)


def wait_for_push() -> None:
    if not GOT_PUSH.wait(30):
        raise AssertionError("no push came within 30 seconds")


def expect_equal(left: object, right: object) -> None:
    if left != right:
        raise AssertionError(f"{left!r} is not {right!r}")


class Receiver(BaseHTTPRequestHandler):
    """Takes one push and answers 200. It only ever gets pushes from this script."""

    def do_POST(self) -> None:  # noqa: N802 - the name the HTTP server calls
        length = int(self.headers.get("content-length", "0"))
        raw = self.rfile.read(length)
        try:
            body: object = json.loads(raw or b"{}")
        except ValueError:  # A Cloud Tasks body is not always JSON: it is kept as it came.
            body = raw
        RECEIVED.append({"body": body, "auth": self.headers.get("authorization", "")})
        self.send_response(200)
        self.end_headers()
        GOT_PUSH.set()

    def log_message(self, format: str, *args: object) -> None:  # Keep the output to the checks.
        return


def main() -> None:
    endpoint = os.environ["GOOGLE_TOPICS_ENDPOINT"].rstrip("/")
    port = int(os.environ.get("PUSH_RECEIVER_PORT", "8299"))
    scopes = ["https://www.googleapis.com/auth/cloud-platform"]
    credentials = service_account.Credentials.from_service_account_file(
        os.environ["GOOGLE_KEY_FILE"], scopes=scopes
    )
    project = credentials.project_id or "local"
    options = {"api_endpoint": endpoint}
    publisher = pubsub_v1.PublisherClient(
        client_options=options, transport="rest", credentials=credentials
    )
    subscriber = pubsub_v1.SubscriberClient(
        client_options=options, transport="rest", credentials=credentials
    )
    queues = tasks_v2.CloudTasksClient(
        client_options=options, transport="rest", credentials=credentials
    )
    server = HTTPServer(("127.0.0.1", port), Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    run = f"live-{uuid.uuid4().hex[:10]}"
    try:
        exercise_pubsub(publisher, subscriber, project, run, f"http://127.0.0.1:{port}/push")
        exercise_tasks(queues, project, run, f"http://127.0.0.1:{port}/task")
    finally:
        server.shutdown()
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        sys.exit(1)


def exercise_pubsub(
    publisher: pubsub_v1.PublisherClient,
    subscriber: pubsub_v1.SubscriberClient,
    project: str,
    run: str,
    push_url: str,
) -> None:
    topic = publisher.topic_path(project, f"{run}-t")
    pull_sub = subscriber.subscription_path(project, f"{run}-pull")
    push_sub = subscriber.subscription_path(project, f"{run}-push")
    snap = subscriber.snapshot_path(project, f"{run}-snap")
    check("create_topic", lambda: publisher.create_topic(request={"name": topic}))
    check("get_topic", lambda: publisher.get_topic(request={"topic": topic}))
    listed = check(
        "list_topics",
        lambda: [
            item.name for item in publisher.list_topics(request={"project": f"projects/{project}"})
        ],
    )
    if listed is not None:
        expect_equal(topic in listed, True)
    check(
        "update_topic",
        lambda: publisher.update_topic(
            request={
                "topic": {"name": topic, "labels": {"run": run}},
                "update_mask": {"paths": ["labels"]},
            }
        ),
    )
    check(
        "create_subscription",
        lambda: subscriber.create_subscription(request={"name": pull_sub, "topic": topic}),
    )
    check(
        "get_subscription", lambda: subscriber.get_subscription(request={"subscription": pull_sub})
    )
    check(
        "update_subscription",
        lambda: subscriber.update_subscription(
            request={
                "subscription": {"name": pull_sub, "ack_deadline_seconds": 20},
                "update_mask": {"paths": ["ack_deadline_seconds"]},
            }
        ),
    )
    check(
        "publish",
        lambda: publisher.publish(topic, b"hello", kind="first").result(),
    )
    publisher.publish(topic, b"second").result()
    pulled = check(
        "pull",
        lambda: (
            subscriber.pull(
                request={"subscription": pull_sub, "max_messages": 5, "return_immediately": True}
            ).received_messages
        ),
    )
    if pulled:
        expect_equal(sorted(item.message.data for item in pulled), [b"hello", b"second"])
        ids = [item.ack_id for item in pulled]
        check(
            "modify_ack_deadline",
            lambda: subscriber.modify_ack_deadline(
                request={"subscription": pull_sub, "ack_ids": ids[:1], "ack_deadline_seconds": 0}
            ),
        )
        check(
            "acknowledge",
            lambda: subscriber.acknowledge(request={"subscription": pull_sub, "ack_ids": ids}),
        )
    check(
        "create_snapshot",
        lambda: subscriber.create_snapshot(request={"name": snap, "subscription": pull_sub}),
    )
    check(
        "list_snapshots",
        lambda: list(subscriber.list_snapshots(request={"project": f"projects/{project}"})),
    )
    check(
        "seek_to_snapshot",
        lambda: subscriber.seek(request={"subscription": pull_sub, "snapshot": snap}),
    )
    refused("iam_is_not_built", 501, lambda: publisher.get_iam_policy(request={"resource": topic}))
    check(
        "create_push_subscription",
        lambda: subscriber.create_subscription(
            request={
                "name": push_sub,
                "topic": topic,
                "push_config": {"push_endpoint": push_url},
            }
        ),
    )
    GOT_PUSH.clear()
    publisher.publish(topic, b"pushed").result()
    check("push_arrives", wait_for_push)
    if RECEIVED:
        envelope = RECEIVED[-1]
        expect_equal(envelope["body"]["subscription"], push_sub)
        # The subscription has no oidc_token, so the push carries no Authorization header.
        expect_equal(envelope["auth"], "")
    check("delete_snapshot", lambda: subscriber.delete_snapshot(request={"snapshot": snap}))
    check(
        "delete_subscription",
        lambda: subscriber.delete_subscription(request={"subscription": push_sub}),
    )
    check(
        "delete_subscription_pull",
        lambda: subscriber.delete_subscription(request={"subscription": pull_sub}),
    )
    check("delete_topic", lambda: publisher.delete_topic(request={"topic": topic}))


def exercise_tasks(client: tasks_v2.CloudTasksClient, project: str, run: str, url: str) -> None:
    location = "us-east-1"
    parent = f"projects/{project}/locations/{location}"
    name = f"{parent}/queues/{run}-q"
    check(
        "create_queue",
        lambda: client.create_queue(request={"parent": parent, "queue": {"name": name}}),
    )
    check("get_queue", lambda: client.get_queue(request={"name": name}))
    check(
        "list_queues",
        lambda: list(client.list_queues(request={"parent": parent})),
    )
    check(
        "update_queue",
        lambda: client.update_queue(
            request={
                "queue": {"name": name, "rate_limits": {"max_dispatches_per_second": 5}},
                "update_mask": {"paths": ["rate_limits"]},
            }
        ),
    )
    check("pause_queue", lambda: client.pause_queue(request={"name": name}))
    task = check(
        "create_task",
        lambda: client.create_task(
            request={
                "parent": name,
                "task": {"http_request": {"url": url, "http_method": "POST", "body": b"job"}},
            }
        ),
    )
    if task is not None:
        task_name = task.name
        check("get_task", lambda: client.get_task(request={"name": task_name}))
        check("run_task", lambda: client.run_task(request={"name": task_name}))
        # The queue stays paused until the run: a running queue would deliver the task first, and
        # the run of a delivered task finds nothing.
    check("resume_queue", lambda: client.resume_queue(request={"name": name}))
    check("purge_queue", lambda: client.purge_queue(request={"name": name}))
    check(
        "batch_create_tasks",
        lambda: client.batch_create_tasks(
            request={
                "parent": name,
                "requests": [{"parent": name, "task": {"http_request": {"url": url}}}],
            }
        ).result(),
    )
    check("delete_queue", lambda: client.delete_queue(request={"name": name}))
    refused(
        "cmek_is_not_built",
        501,
        lambda: client.get_cmek_config(request={"name": f"{parent}/cmekConfig"}),
    )


if __name__ == "__main__":
    main()
