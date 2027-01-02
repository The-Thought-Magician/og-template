# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Oracle Queue and Notifications checks with Oracle's official Python SDK, against this project's
server, which `scripts/cloud_try.sh` starts with its own empty database.

It is not part of the normal test run. From api/, after `scripts/cloud_try.sh 4 start` and with
CLOUD_PUSH_LOCAL=true set before the start:

    uv run -q --no-project --python 3.13 --with oci python tests/live/cloud_topics_oracle.py

The key and its config come from `api/.cloud-try/4/oracle.txt` and `oci.pem`. The
server is at ORACLE_TOPICS_ENDPOINT (default http://127.0.0.1:8241). Pushes go to a receiver this
script starts on 127.0.0.1, so the confirmation and the messages are checked by what arrives.
Every name has this run's own suffix, and the checks remove what they made.
"""

import base64
import json
import os
import sys
import threading
import traceback
import urllib.request
import uuid
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import oci
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from oci.exceptions import ServiceError

FAILURES: list[str] = []
RECEIVED: list[tuple[dict[str, str], bytes]] = []
CONDITION = threading.Condition()
COMPARTMENT = "ocid1.compartment.oc1..live"
RUN = uuid.uuid4().hex[:8]


class Receiver(BaseHTTPRequestHandler):
    """Takes every push the server sends and answers 200."""

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        with CONDITION:
            RECEIVED.append(({name.lower(): value for name, value in self.headers.items()}, body))
            CONDITION.notify_all()
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass


def wait_for(count: int, seconds: float = 90) -> bool:
    """Waits until the receiver has `count` pushes. The server's loop sends them within half a
    minute, so this is a wait on the result, not a poll of the server."""
    with CONDITION:
        return CONDITION.wait_for(lambda: len(RECEIVED) >= count, timeout=seconds)


def oracle_config() -> tuple[dict[str, str], str]:
    """The key config of the try-4 server, and the private key file beside it."""
    default = Path(__file__).resolve().parents[2] / ".cloud-try" / "4"
    folder = Path(os.environ.get("CLOUD_TRY_DIR", default))
    values: dict[str, str] = {}
    for line in (folder / "oracle.txt").read_text().splitlines():
        if line.startswith("-----BEGIN"):
            break
        if "=" in line and not line.startswith("["):
            name, _, value = line.partition("=")
            values[name.strip()] = value.strip()
    config = {
        "user": values["user"],
        "tenancy": values["tenancy"],
        "fingerprint": values["fingerprint"],
        "region": values["region"],
        "key_file": str(folder / "oci.pem"),
    }
    oci.config.validate_config(config)
    return config, config["key_file"]


def check(name: str, work: Callable[[], None]) -> None:
    try:
        work()
    except Exception:
        FAILURES.append(name)
        print(f"FAIL {name}")
        traceback.print_exc()
    else:
        print(f"PASS {name}")


def expect_status(status: int, work: Callable[[], Any]) -> None:
    try:
        work()
    except ServiceError as error:
        assert error.status == status, (error.status, error.code, error.message)
        return
    raise AssertionError(f"expected HTTP {status}")


def queue_checks(config: dict[str, str], endpoint: str) -> None:
    admin = oci.queue.QueueAdminClient(config, service_endpoint=endpoint)
    data = oci.queue.QueueClient(config, service_endpoint=endpoint)
    made: dict[str, Any] = {}

    def create() -> None:
        details = oci.queue.models.CreateQueueDetails(
            display_name=f"orders-{RUN}",
            compartment_id=COMPARTMENT,
            retention_in_seconds=3600,
            visibility_in_seconds=30,
            timeout_in_seconds=0,
            dead_letter_queue_delivery_count=3,
            # Consumer groups work only on a queue made with this capability (standard queues).
            capabilities=[oci.queue.models.ConsumerGroupsCapabilityDetails()],
        )
        response = admin.create_queue(details)
        # CreateQueue returns no body (the SDK's example reads only the headers), so the id
        # comes from the work request that the response names.
        made["work"] = response.headers.get("opc-work-request-id")
        made["id"] = admin.get_work_request(made["work"]).data.resources[0].identifier
        assert admin.get_queue(made["id"]).data.lifecycle_state == "ACTIVE"

    def messages() -> None:
        qid = made["id"]
        data.put_messages(
            qid,
            oci.queue.models.PutMessagesDetails(
                messages=[
                    oci.queue.models.PutMessagesDetailsEntry(content="hi"),
                ]
            ),
        )
        got = data.get_messages(qid, visibility_in_seconds=30, timeout_in_seconds=0, limit=2)
        assert [m.content for m in got.data.messages] == ["hi"]
        receipt = got.data.messages[0].receipt
        data.update_message(
            qid, receipt, oci.queue.models.UpdateMessageDetails(visibility_in_seconds=60)
        )
        data.delete_message(qid, receipt)
        assert data.get_messages(qid, timeout_in_seconds=0).data.messages == []
        stats = data.get_stats(qid)
        assert stats.data.queue.visible_messages == 0

    def admin_calls() -> None:
        qid = made["id"]
        assert admin.get_queue(qid).data.display_name == f"orders-{RUN}"
        listed = admin.list_queues(compartment_id=COMPARTMENT, limit=10)
        assert any(item.id == qid for item in listed.data.items)
        admin.update_queue(qid, oci.queue.models.UpdateQueueDetails(visibility_in_seconds=45))
        assert admin.get_work_request(made["work"]).data.status == "SUCCEEDED"
        admin.purge_queue(qid, oci.queue.models.PurgeQueueDetails(purge_type="NORMAL"))
        expect_status(404, lambda: admin.get_queue("ocid1.queue.oc1..missing"))

    def groups() -> None:
        qid = made["id"]
        group = admin.create_consumer_group(
            oci.queue.models.CreateConsumerGroupDetails(
                display_name=f"g-{RUN}",
                queue_id=qid,
            )
        )
        # CreateConsumerGroup returns no body either: the id is in its work request.
        work = group.headers.get("opc-work-request-id")
        gid = admin.get_work_request(work).data.resources[0].identifier
        assert admin.get_consumer_group(gid).data.queue_id == qid
        assert admin.list_consumer_groups(queue_id=qid).data.items
        admin.update_consumer_group(
            gid, oci.queue.models.UpdateConsumerGroupDetails(is_enabled=False)
        )
        admin.delete_consumer_group(gid)

    def finish() -> None:
        admin.delete_queue(made["id"])
        expect_status(404, lambda: admin.get_queue(made["id"]))

    check("queue: create", create)
    check("queue: messages", messages)
    check("queue: admin calls", admin_calls)
    check("queue: consumer groups", groups)
    check("queue: delete", finish)


def notify_checks(config: dict[str, str], endpoint: str, receiver: str) -> None:
    control = oci.ons.NotificationControlPlaneClient(config, service_endpoint=endpoint)
    plane = oci.ons.NotificationDataPlaneClient(config, service_endpoint=endpoint)
    state: dict[str, Any] = {}

    def topic() -> None:
        made = control.create_topic(
            oci.ons.models.CreateTopicDetails(
                name=f"news-{RUN}",
                compartment_id=COMPARTMENT,
                description="live",
            )
        )
        state["topic"] = made.data.topic_id
        assert made.data.api_endpoint.startswith(endpoint)
        assert control.get_topic(state["topic"]).data.name == f"news-{RUN}"

    def subscription() -> None:
        sub = plane.create_subscription(
            oci.ons.models.CreateSubscriptionDetails(
                topic_id=state["topic"],
                compartment_id=COMPARTMENT,
                protocol="HTTPS",
                endpoint=receiver,
            )
        )
        state["sub"] = sub.data.id
        assert sub.data.lifecycle_state == "PENDING"
        assert wait_for(1), "no confirmation arrived"
        headers, body = RECEIVED[0]
        assert headers["x-oci-ns-state"] == "Pending"
        url = json.loads(body)["ConfirmationURL"]
        token = parse_qs(urlsplit(url).query)["token"][0]
        confirmed = plane.get_confirm_subscription(state["sub"], token, "HTTPS")
        state["unsubscribe"] = confirmed.data.unsubscribe_url
        assert plane.get_subscription(state["sub"]).data.lifecycle_state == "ACTIVE"

    def publish() -> None:
        plane.publish_message(
            state["topic"], oci.ons.models.MessageDetails(body="hello", title="t")
        )
        assert wait_for(2), "no message arrived"
        headers, body = RECEIVED[-1]
        assert body == b"hello"
        certificate = urllib.request.urlopen(f"{endpoint}/20181201/certificates/oracle.pem").read()
        public = x509.load_pem_x509_certificate(certificate).public_key()
        assert isinstance(public, rsa.RSAPublicKey)
        signed = f"{headers['x-oci-ns-timestamp']}\n".encode() + body
        public.verify(
            base64.b64decode(headers["x-oci-ns-signature"]),
            signed,
            padding.PKCS1v15(),
            hashes.SHA256(),
        )

    def tidy() -> None:
        token = parse_qs(urlsplit(state["unsubscribe"]).query)["token"][0]
        plane.get_unsubscription(state["sub"], token, "HTTPS")
        expect_status(404, lambda: plane.get_subscription(state["sub"]))
        control.delete_topic(state["topic"])

    check("notify: topic", topic)
    check("notify: confirmation and subscription", subscription)
    check("notify: publish is signed and verified", publish)
    check("notify: unsubscribe and delete", tidy)


def main() -> None:
    endpoint = os.environ.get("ORACLE_TOPICS_ENDPOINT", "http://127.0.0.1:8241")
    config, _ = oracle_config()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    receiver = f"http://127.0.0.1:{server.server_address[1]}/hook"
    try:
        queue_checks(config, endpoint)
        notify_checks(config, endpoint, receiver)
    finally:
        server.shutdown()
    if FAILURES:
        sys.exit(f"{len(FAILURES)} check(s) failed: {', '.join(FAILURES)}")
    print("passed")


if __name__ == "__main__":
    main()
