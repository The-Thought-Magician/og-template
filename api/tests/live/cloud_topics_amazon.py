# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official AWS SDK for Python (boto3) SNS and SQS clients against a running server.

It prints a line for each check: `passed <check>`, or `FAILED <check>` with the reason. It is not
part of the test run, and it ends with exit code 1 when any check failed.

Set these first, with the values `key add --cloud amazon` printed:

    AWS_SNS_URL              the server address, for example http://127.0.0.1:8211
    AWS_ACCESS_KEY_ID        the key the server printed
    AWS_SECRET_ACCESS_KEY    its secret
    SNS_RECEIVER_PORT        optional, the port of the receiver on 127.0.0.1 (18791 by default)

The server must run with CLOUD_PUSH_LOCAL=true, since the receiver is on 127.0.0.1. Then run:
    uv run --with boto3 --with cryptography python tests/live/cloud_topics_amazon.py
It makes and deletes its own topics and queues, whose names start with "live-". The key must have
queues prefix "" (every name) or a prefix that "live-" starts with.
"""

import base64
import json
import os
import queue
import sys
import threading
import urllib.request
import uuid
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import boto3
from botocore.exceptions import ClientError
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

FAILED: list[str] = []
PASSED: list[str] = []
RECEIVED: "queue.Queue[tuple[str, dict[str, str], bytes]]" = queue.Queue()


class Receiver(BaseHTTPRequestHandler):
    """Every push is queued for the script, and answered with 200."""

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        RECEIVED.put((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        self.send_response(200)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        return


def check(label: str, action: Callable[[], object]) -> None:
    """Runs one check. A failure is printed and counted, and the run goes on."""
    try:
        action()
    except Exception as error:
        FAILED.append(label)
        print(f"FAILED {label}: {type(error).__name__}: {error}")
        return
    PASSED.append(label)
    print(f"passed {label}")


def refused(code: str, action: Callable[[], object]) -> None:
    """The call must fail with this error name."""
    try:
        action()
    except ClientError as error:
        if error.response["Error"]["Code"] == code:
            return
        raise
    raise AssertionError(f"expected {code}")


def next_push(path_part: str) -> tuple[str, dict[str, str], bytes]:
    """The next push whose path has this text, skipping the others."""
    while True:
        path, headers, body = RECEIVED.get(timeout=30)
        if path_part in path:
            return path, headers, body


def verify(certificate_url: str, note: dict[str, Any]) -> None:
    """The envelope's signature, checked with the certificate the envelope names."""
    with urllib.request.urlopen(certificate_url, timeout=10) as reply:
        key = x509.load_pem_x509_certificate(reply.read()).public_key()
        assert isinstance(key, rsa.RSAPublicKey)
    fields = {name: note[name] for name in ("Message", "MessageId", "Timestamp", "TopicArn")}
    fields["Type"] = note["Type"]
    if "Subject" in note:
        fields["Subject"] = note["Subject"]
    data = "".join(f"{name}\n{fields[name]}\n" for name in sorted(fields)).encode()
    key.verify(base64.b64decode(note["Signature"]), data, padding.PKCS1v15(), hashes.SHA256())


def main() -> int:
    url = os.environ["AWS_SNS_URL"]
    port = int(os.environ.get("SNS_RECEIVER_PORT", "18791"))
    keys = {
        "region_name": "us-east-1",
        "aws_access_key_id": os.environ["AWS_ACCESS_KEY_ID"],
        "aws_secret_access_key": os.environ["AWS_SECRET_ACCESS_KEY"],
    }
    sns = boto3.client("sns", endpoint_url=url, **keys)
    sqs = boto3.client("sqs", endpoint_url=url, **keys)
    server = ThreadingHTTPServer(("127.0.0.1", port), Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    run = uuid.uuid4().hex[:8]
    topic_name = f"live-{run}"
    queue_name = f"live-q-{run}"
    endpoint = f"http://127.0.0.1:{port}/hook"
    state: dict[str, str] = {}

    def make_topic() -> None:
        state["topic"] = sns.create_topic(Name=topic_name)["TopicArn"]
        assert sns.create_topic(Name=topic_name)["TopicArn"] == state["topic"]

    def listed() -> None:
        names = [topic["TopicArn"] for topic in sns.list_topics()["Topics"]]
        assert state["topic"] in names

    def attributes() -> None:
        sns.set_topic_attributes(
            TopicArn=state["topic"], AttributeName="DisplayName", AttributeValue="Live"
        )
        got = sns.get_topic_attributes(TopicArn=state["topic"])["Attributes"]
        assert got["DisplayName"] == "Live"

    def tags() -> None:
        sns.tag_resource(ResourceArn=state["topic"], Tags=[{"Key": "env", "Value": "live"}])
        assert sns.list_tags_for_resource(ResourceArn=state["topic"])["Tags"]

    def make_queue() -> None:
        state["queue"] = sqs.create_queue(QueueName=queue_name)["QueueUrl"]
        attrs = sqs.get_queue_attributes(QueueUrl=state["queue"], AttributeNames=["QueueArn"])
        state["queue_arn"] = attrs["Attributes"]["QueueArn"]

    def sqs_subscription() -> None:
        made = sns.subscribe(TopicArn=state["topic"], Protocol="sqs", Endpoint=state["queue_arn"])
        state["sqs_sub"] = made["SubscriptionArn"]
        assert state["sqs_sub"].startswith(state["topic"] + ":")

    def publish_envelope() -> None:
        sent = sns.publish(TopicArn=state["topic"], Message="hello", Subject="hi")
        messages = sqs.receive_message(QueueUrl=state["queue"], WaitTimeSeconds=5)
        body = json.loads(messages["Messages"][0]["Body"])
        assert body["MessageId"] == sent["MessageId"]
        verify(body["SigningCertURL"], body)
        assert body["Message"] == "hello" and body["Subject"] == "hi"

    def batch() -> None:
        entries = [{"Id": "a", "Message": "one"}, {"Id": "b", "Message": "two"}]
        done = sns.publish_batch(TopicArn=state["topic"], PublishBatchRequestEntries=entries)
        assert len(done["Successful"]) == 2 and done["Failed"] == []

    def http_confirmed() -> None:
        made = sns.subscribe(TopicArn=state["topic"], Protocol="http", Endpoint=endpoint)
        assert made["SubscriptionArn"] == "pending confirmation"
        _, headers, body = next_push("/hook")
        assert headers["x-amz-sns-message-type"] == "SubscriptionConfirmation"
        sns.confirm_subscription(TopicArn=state["topic"], Token=json.loads(body)["Token"])

    def http_notice() -> None:
        sns.publish(TopicArn=state["topic"], Message="to the endpoint")
        _, headers, body = next_push("/hook")
        assert headers["x-amz-sns-message-type"] == "Notification"
        verify(json.loads(body)["SigningCertURL"], json.loads(body))

    def filter_policy() -> None:
        sns.set_subscription_attributes(
            SubscriptionArn=state["sqs_sub"],
            AttributeName="FilterPolicy",
            AttributeValue='{"color": ["red"]}',
        )
        got = sns.get_subscription_attributes(SubscriptionArn=state["sqs_sub"])
        assert got["Attributes"]["FilterPolicy"] == '{"color": ["red"]}'

    def both_listed() -> None:
        found = sns.list_subscriptions_by_topic(TopicArn=state["topic"])["Subscriptions"]
        assert len(found) == 2

    def sms_refused() -> None:
        refused(
            "InvalidParameter",
            lambda: sns.publish(TopicArn=state["topic"], PhoneNumber="+15550100", Message="x"),
        )

    def mobile_refused() -> None:
        refused(
            "InvalidAction",
            lambda: sns.create_platform_application(Name="live-app", Platform="GCM", Attributes={}),
        )

    def missing_topic() -> None:
        refused(
            "NotFound",
            lambda: sns.get_topic_attributes(
                TopicArn=f"arn:aws:sns:us-east-1:000000000000:{topic_name}-missing"
            ),
        )

    def unsubscribed() -> None:
        sns.unsubscribe(SubscriptionArn=state["sqs_sub"])

    def deleted() -> None:
        sns.delete_topic(TopicArn=state["topic"])
        refused("NotFound", lambda: sns.get_topic_attributes(TopicArn=state["topic"]))

    steps: list[tuple[str, Callable[[], object]]] = [
        ("CreateTopic, and again", make_topic),
        ("ListTopics shows it", listed),
        ("SetTopicAttributes and GetTopicAttributes", attributes),
        ("TagResource and ListTagsForResource", tags),
        ("SQS queue for the subscription", make_queue),
        ("Subscribe an SQS queue, active at once", sqs_subscription),
        ("Publish arrives as a signed envelope", publish_envelope),
        ("PublishBatch of two", batch),
        ("Subscribe http: confirmation is sent and confirms", http_confirmed),
        ("Publish reaches the confirmed endpoint, signed", http_notice),
        ("a filter policy is set and read back", filter_policy),
        ("ListSubscriptionsByTopic shows both", both_listed),
        ("SMS is refused with a reason", sms_refused),
        ("mobile push is refused with a reason", mobile_refused),
        ("an unknown topic is NotFound", missing_topic),
        ("Unsubscribe the queue's subscription", unsubscribed),
        ("DeleteTopic, then NotFound", deleted),
    ]
    for label, step in steps:
        check(label, step)
    try:
        sqs.delete_queue(QueueUrl=state["queue"])
    finally:
        server.shutdown()
    print(f"{len(PASSED)} passed, {len(FAILED)} FAILED")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
