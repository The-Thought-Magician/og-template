# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
# The SDK is not installed here, so its objects have no type.
# pyright: reportAttributeAccessIssue=false, reportIndexIssue=false
"""Runs the official Google Cloud Tasks client (REST) for buffer, the queue's HTTP target and the
read-back, against a running server. Buffered tasks are delivered to this script's receiver, so
the server's background loop must run. It prints each check that passed, and exits 1 if one failed.

It is not part of the test run. Set these first, with the key file `key add --cloud google` printed
(scripts/cloud_try.sh keeps it as `api/.cloud-try/2/google.json`):

    GOOGLE_TASKS_ENDPOINT    the server address, for example http://127.0.0.1:8221
    GOOGLE_KEY_FILE          the service account key file, as a path
    GOOGLE_TASKS_LOCATION    optional: the server's region, default us-east-1
    PUSH_RECEIVER_PORT       optional: where this script's receiver listens, default 8299
    CLOUD_PUSH_LOCAL=true    must be set in the server's environment, so it may send to 127.0.0.1

Then run:
    uv run -q --no-project --python 3.13 --with google-cloud-tasks \
        python tests/live/cloud_topics_google_tasks.py
It makes and deletes its own queues, whose names start with "live-".
"""

import base64
import os
import sys
import threading
import uuid
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

from google.api_core import exceptions as gexc
from google.auth.transport.requests import AuthorizedSession
from google.cloud import tasks_v2
from google.oauth2 import service_account

SCOPE = ["https://www.googleapis.com/auth/cloud-platform"]
FAILED: list[str] = []
DELIVERED: list[tuple[str, bytes]] = []
GOT = threading.Event()


class Receiver(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        size = int(self.headers.get("content-length", "0"))
        DELIVERED.append((self.path, self.rfile.read(size)))
        GOT.set()
        self.send_response(200)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        return


def buffer(
    creds: service_account.Credentials, endpoint: str, queue: str, body: dict[str, str]
) -> dict[str, Any]:
    """The buffer method, which this client version does not have: its REST call, with the key's
    own credentials. An answer of 400 or more is raised as the client raises its errors."""
    reply = AuthorizedSession(creds).post(
        f"{endpoint}/v2/{queue}/tasks:buffer", json={"body": body}
    )
    if reply.status_code >= 400:
        raise gexc.from_http_response(reply)
    return reply.json()


def check[T](label: str, action: Callable[[], T]) -> T | None:
    try:
        result = action()
    except Exception as error:
        print(f"FAILED {label}: {error}")
        FAILED.append(label)
        return None
    print(f"passed {label}")
    return result


def refused(label: str, code: int, action: Callable[[], Any]) -> None:
    try:
        action()
    except Exception as error:
        if getattr(error, "code", None) == code:
            print(f"passed {label}")
        else:
            print(f"FAILED {label}: got {getattr(error, 'code', None)}: {error}")
            FAILED.append(label)
        return
    print(f"FAILED {label}: it was accepted")
    FAILED.append(label)


def main() -> int:
    endpoint = os.environ["GOOGLE_TASKS_ENDPOINT"].rstrip("/")
    port = int(os.environ.get("PUSH_RECEIVER_PORT", "8299"))
    region = os.environ.get("GOOGLE_TASKS_LOCATION", "us-east-1")
    server = HTTPServer(("127.0.0.1", port), Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    creds = service_account.Credentials.from_service_account_file(
        os.environ["GOOGLE_KEY_FILE"], scopes=SCOPE
    )
    client = tasks_v2.CloudTasksClient(
        transport="rest", client_options={"api_endpoint": endpoint}, credentials=creds
    )
    run = uuid.uuid4().hex[:8]
    parent = f"projects/{creds.project_id}/locations/{region}"
    lane = f"{parent}/queues/live-{run}-lane"
    plain = f"{parent}/queues/live-{run}-plain"
    target = {
        "http_method": "POST",
        "uri_override": {
            "scheme": "HTTP",
            "host": "127.0.0.1",
            "port": port,
            "path_override": {"path": "/buffered"},
            "uri_override_enforce_mode": "ALWAYS",
        },
    }
    check(
        "queue with an HTTP target",
        lambda: client.create_queue(parent=parent, queue={"name": lane, "http_target": target}),
    )
    check("queue with no target", lambda: client.create_queue(parent=parent, queue={"name": plain}))
    refused(
        "buffer on a queue with no target is refused",
        400,
        lambda: buffer(creds, endpoint, plain, {"data": base64.b64encode(b"x").decode()}),
    )
    task = check(
        "buffer a body",
        lambda: buffer(
            creds,
            endpoint,
            lane,
            {"contentType": "text/plain", "data": base64.b64encode(b"hello-buffer").decode()},
        ),
    )
    if task is not None:
        method = task["task"]["httpRequest"]["httpMethod"]
        print(
            f"passed the buffered task's method is {method}"
            if method == "POST"
            else f"FAILED the buffered task's method is {method}, not POST"
        )
        if method != "POST":
            FAILED.append("method")
    got = GOT.wait(timeout=60) if task is not None else False
    if task is not None and not (got and any(body == b"hello-buffer" for _, body in DELIVERED)):
        print("FAILED buffered body was not delivered to the receiver")
        FAILED.append("delivery")
    elif task is not None:
        print("passed buffered body delivered")
    refused(
        "an OAuth token in a task is refused",
        501,
        lambda: client.create_task(
            parent=lane,
            task={
                "http_request": {
                    "url": "https://x.test/",
                    "oauth_token": {"service_account_email": creds.service_account_email},
                }
            },
        ),
    )
    for name in (lane, plain):
        check(f"delete {name.rsplit('/', 1)[1]}", lambda name=name: client.delete_queue(name=name))
    server.shutdown()
    print("all passed" if not FAILED else f"FAILED: {', '.join(FAILED)}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
