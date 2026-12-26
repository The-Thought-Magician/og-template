"""Amazon SQS and EventBridge Scheduler checks, against this project's server or Amazon's own.

It is not part of the normal test run. From api/:

    uv run --with boto3 python tests/live/cloud_check.py

Keys come from AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY, the region from AWS_REGION.
CLOUD_CHECK_ENDPOINT is our server's address, such as http://127.0.0.1:8200. Leave it out to
check Amazon, which costs a few cents. CLOUD_CHECK_ROLE_ARN is the role a schedule uses there,
allowed to send to queues. CLOUD_CHECK_RESTART, CLOUD_CHECK_KILL and CLOUD_CHECK_START are
commands that restart the server, kill it with no warning and start it again; without them
those checks do not run. Name checks as arguments to run only those.

Every queue, group and schedule it makes has this run's own suffix and is deleted at the end.
Changes of the clock cannot be forced, so the hour that daylight saving skips or repeats is
covered by the unit tests with a clock of their own, not here.
"""

import datetime as dt
import hashlib
import json
import os
import shlex
import struct
import subprocess
import sys
import threading
import time
import traceback
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from typing import Any
from zoneinfo import ZoneInfo

import httpx

# boto3 is only for this check, so it is loaded by name and its objects have no types.
type Untyped = Any

ENDPOINT = os.environ.get("CLOUD_CHECK_ENDPOINT")
REGION = os.environ.get("AWS_REGION", "us-east-1")
RUN = uuid.uuid4().hex[:6]
QUEUES: list[str] = []
SCHEDULES: list[tuple[str, str]] = []
GROUPS: list[str] = []
STATE: dict[str, str] = {}


class NotRun(Exception):
    pass


def client(service: str, **override: str) -> Untyped:
    config = import_module("botocore.config").Config(
        retries={"total_max_attempts": 1},
        read_timeout=30,
        connect_timeout=3,
        max_pool_connections=40,
        inject_host_prefix=False,
    )
    return (
        import_module("boto3")
        .session.Session()
        .client(service, endpoint_url=ENDPOINT, region_name=REGION, config=config, **override)
    )


sqs: Untyped = client("sqs")
sched: Untyped = client("scheduler")


def command(name: str) -> None:
    given = os.environ.get(f"CLOUD_CHECK_{name}")
    if not given:
        raise NotRun(f"CLOUD_CHECK_{name} is not set")
    subprocess.run(shlex.split(given), check=True, timeout=60)


def wait_for(probe: Callable[[], object], seconds: float = 40) -> object:
    end = time.time() + seconds
    while True:
        try:
            return probe()
        except Exception:
            if time.time() > end:
                raise
            time.sleep(0.25)


def come_back() -> None:
    wait_for(lambda: client("sqs").list_queues())


def queue(
    label: str,
    attributes: dict[str, str] | None = None,
    fifo: bool = False,
    **extra: object,
) -> str:
    name = f"{label}-{RUN}" + (".fifo" if fifo else "")
    attributes = dict(attributes or {})
    if fifo:
        attributes["FifoQueue"] = "true"
    url: str = sqs.create_queue(QueueName=name, Attributes=attributes, **extra)["QueueUrl"]
    QUEUES.append(url)
    return url


def receive(url: str, count: int = 10, wait: int = 0, **extra: object) -> list[Untyped]:
    return sqs.receive_message(
        QueueUrl=url, MaxNumberOfMessages=count, WaitTimeSeconds=wait, **extra
    ).get("Messages", [])


def drain(url: str, total: int, wait: int = 1) -> list[Untyped]:
    found = []
    empty = 0
    while len(found) < total and empty < 2:
        batch = receive(url, wait=wait)
        empty = 0 if batch else empty + 1
        for message in batch:
            sqs.delete_message(QueueUrl=url, ReceiptHandle=message["ReceiptHandle"])
        found += batch
    return found


def arn(url: str) -> str:
    return sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["QueueArn"])["Attributes"][
        "QueueArn"
    ]


def code_of(call: Callable[[], object]) -> str:
    try:
        call()
    except import_module("botocore.exceptions").ClientError as error:
        return str(error.response["Error"]["Code"])
    raise AssertionError("request was accepted")


def standard() -> str | None:
    url = queue("std")
    sent = sqs.send_message(QueueUrl=url, MessageBody="hello")
    assert sent["MD5OfMessageBody"] == hashlib.md5(b"hello").hexdigest(), "body MD5"
    message = receive(url, wait=2)[0]
    assert message["Body"] == "hello" and message["MessageId"] == sent["MessageId"]
    sqs.delete_message(QueueUrl=url, ReceiptHandle=message["ReceiptHandle"])
    assert not receive(url, wait=1)


def fifo_order() -> str | None:
    url = queue("order", fifo=True)
    for i in range(12):
        sqs.send_message(
            QueueUrl=url, MessageBody=str(i), MessageGroupId="g", MessageDeduplicationId=str(i)
        )
    got = [int(m["Body"]) for m in drain(url, 12)]
    assert got == list(range(12)), got


def fifo_group_lock() -> str | None:
    url = queue("lock", {"VisibilityTimeout": "20"}, fifo=True)
    for body, group in (("a1", "a"), ("a2", "a"), ("b1", "b")):
        sqs.send_message(
            QueueUrl=url, MessageBody=body, MessageGroupId=group, MessageDeduplicationId=body
        )
    first = receive(url, count=1, wait=1)[0]
    assert first["Body"] == "a1", first["Body"]
    others = [m["Body"] for m in receive(url, count=10, wait=1)]
    assert others == ["b1"], f"while a1 is in flight got {others}"


def fifo_rules() -> str | None:
    url = queue("rules", fifo=True)
    missing = code_of(
        lambda: sqs.send_message(QueueUrl=url, MessageBody="x", MessageDeduplicationId="1")
    )
    no_dedup = code_of(lambda: sqs.send_message(QueueUrl=url, MessageBody="x", MessageGroupId="g"))
    delay = code_of(
        lambda: sqs.send_message(
            QueueUrl=url,
            MessageBody="x",
            MessageGroupId="g",
            MessageDeduplicationId="2",
            DelaySeconds=1,
        )
    )
    return f"{missing}, {no_dedup}, {delay}"


def batches() -> str | None:
    url = queue("batch")
    out = sqs.send_message_batch(
        QueueUrl=url, Entries=[{"Id": str(i), "MessageBody": str(i)} for i in range(10)]
    )
    assert len(out["Successful"]) == 10
    got = []
    for _ in range(10):
        got += receive(url, wait=1, VisibilityTimeout=30)
        if len(got) == 10:
            break
    assert len(got) == 10, len(got)
    entries = [{"Id": str(i), "ReceiptHandle": m["ReceiptHandle"]} for i, m in enumerate(got)]
    changed = sqs.change_message_visibility_batch(
        QueueUrl=url, Entries=[dict(e, VisibilityTimeout=30) for e in entries]
    )
    assert len(changed["Successful"]) == 10
    assert len(sqs.delete_message_batch(QueueUrl=url, Entries=entries)["Successful"]) == 10


def batch_limits() -> str | None:
    url = queue("blim")
    send = sqs.send_message_batch
    many = code_of(
        lambda: send(QueueUrl=url, Entries=[{"Id": str(i), "MessageBody": "x"} for i in range(11)])
    )
    same = code_of(lambda: send(QueueUrl=url, Entries=[{"Id": "a", "MessageBody": "x"}] * 2))
    assert "TooManyEntries" in many and "NotDistinct" in same, f"{many}, {same}"


def size_limit() -> str | None:
    url = queue("size")
    sqs.send_message(QueueUrl=url, MessageBody="a" * 1048576)
    return code_of(lambda: sqs.send_message(QueueUrl=url, MessageBody="a" * 1048577))


def errors() -> str | None:
    missing = code_of(lambda: sqs.get_queue_url(QueueName=f"nope-{RUN}"))
    assert missing in ("AWS.SimpleQueueService.NonExistentQueue", "QueueDoesNotExist"), missing
    url = queue("err")
    handle = code_of(lambda: sqs.delete_message(QueueUrl=url, ReceiptHandle="garbage"))
    timeout = code_of(
        lambda: sqs.change_message_visibility(
            QueueUrl=url, ReceiptHandle="garbage", VisibilityTimeout=99999
        )
    )
    return f"{missing}, {handle}, {timeout}"


def attributes() -> str | None:
    url = queue("attr", {"VisibilityTimeout": "7"})
    got = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["All"])["Attributes"]
    assert got["VisibilityTimeout"] == "7" and "QueueArn" in got and "CreatedTimestamp" in got
    sqs.set_queue_attributes(QueueUrl=url, Attributes={"VisibilityTimeout": "9"})
    sqs.send_message(QueueUrl=url, MessageBody="x")

    def settled() -> None:
        got = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["All"])["Attributes"]
        assert got["VisibilityTimeout"] == "9" and got["ApproximateNumberOfMessages"] == "1", got

    wait_for(settled, 90)
    clash = code_of(lambda: queue("attr", {"VisibilityTimeout": "11"}))
    return clash


def list_queues() -> str | None:
    urls = {queue(f"page{i}x") for i in range(3)}
    first = sqs.list_queues(QueueNamePrefix="page", MaxResults=2)
    assert len(first["QueueUrls"]) == 2 and first.get("NextToken"), "no paging"
    rest = sqs.list_queues(QueueNamePrefix="page", MaxResults=2, NextToken=first["NextToken"])
    assert urls <= set(first["QueueUrls"] + rest["QueueUrls"])
    sqs.delete_queue(QueueUrl=first["QueueUrls"][0])
    left = sqs.list_queues(QueueNamePrefix="page").get("QueueUrls", [])
    assert first["QueueUrls"][0] not in left


def long_polling() -> str | None:
    url = queue("long")
    start = time.time()
    assert not receive(url, wait=3)
    empty = time.time() - start
    assert 2.7 <= empty <= 5, f"empty poll returned after {empty:.2f}s"
    timer = threading.Timer(
        1.0, lambda: client("sqs").send_message(QueueUrl=url, MessageBody="late")
    )
    timer.start()
    start = time.time()
    got = receive(url, wait=10)
    waited = time.time() - start
    timer.join()
    assert got and waited < 2.5, f"woke after {waited:.2f}s, got {len(got)}"
    return f"empty {empty:.2f}s, woke {waited:.2f}s"


def visibility() -> str | None:
    url = queue("vis", {"VisibilityTimeout": "2"})
    sqs.send_message(QueueUrl=url, MessageBody="v")
    first = receive(url, wait=1, AttributeNames=["All"])[0]
    assert first["Attributes"]["ApproximateReceiveCount"] == "1"
    assert not receive(url), "visible while in flight"
    start = time.time()
    again = receive(url, wait=5, AttributeNames=["All"])
    assert again and again[0]["Attributes"]["ApproximateReceiveCount"] == "2"
    return f"back after {time.time() - start:.1f}s"


def change_visibility() -> str | None:
    url = queue("cvis", {"VisibilityTimeout": "2"})
    sqs.send_message(QueueUrl=url, MessageBody="v")
    handle = receive(url, wait=1)[0]["ReceiptHandle"]
    sqs.change_message_visibility(QueueUrl=url, ReceiptHandle=handle, VisibilityTimeout=20)
    assert not receive(url, wait=3), "extension ignored"
    sqs.change_message_visibility(QueueUrl=url, ReceiptHandle=handle, VisibilityTimeout=0)
    assert receive(url, wait=1), "timeout 0 did not release"


def delay() -> str | None:
    url = queue("delay")
    slow = queue("qdelay", {"DelaySeconds": "2"})
    sqs.send_message(QueueUrl=url, MessageBody="d", DelaySeconds=2)
    sqs.send_message(QueueUrl=slow, MessageBody="d")
    assert not receive(url) and not receive(slow), "delayed message visible at once"
    assert receive(url, wait=4) and receive(slow, wait=4), "delayed message never came"


def dead_letter() -> str | None:
    dead = queue("dead")
    main = queue(
        "main",
        {
            "VisibilityTimeout": "1",
            "RedrivePolicy": json.dumps({"deadLetterTargetArn": arn(dead), "maxReceiveCount": "2"}),
        },
    )
    sqs.send_message(QueueUrl=main, MessageBody="poison")
    for _ in range(2):
        assert receive(main, wait=3), "missing before max receives"
    assert not receive(main, wait=2), "delivered a third time"
    moved = receive(dead, wait=3, AttributeNames=["All"], VisibilityTimeout=0)
    assert moved and moved[0]["Body"] == "poison", "not in dead letter queue"
    sources = sqs.list_dead_letter_source_queues(QueueUrl=dead)["queueUrls"]
    assert main.rsplit("/", 1)[1] in [u.rsplit("/", 1)[1] for u in sources], sources


def redrive() -> str | None:
    dead = queue("rdead")
    main = queue(
        "rmain",
        {
            "VisibilityTimeout": "1",
            "RedrivePolicy": json.dumps({"deadLetterTargetArn": arn(dead), "maxReceiveCount": "1"}),
        },
    )
    sqs.send_message(QueueUrl=main, MessageBody="again")
    assert receive(main, wait=2)
    time.sleep(1.2)
    assert not receive(main, wait=1)
    handle = sqs.start_message_move_task(SourceArn=arn(dead))["TaskHandle"]
    back = receive(main, wait=5)
    assert back and back[0]["Body"] == "again", "message did not come back"
    assert handle
    STATE["redriven"] = arn(dead)


def list_move_tasks() -> str | None:
    """Before the restarts, since task history need not survive them."""
    if "redriven" not in STATE:
        raise NotRun("redrive did not start, nothing to list")
    tasks = sqs.list_message_move_tasks(SourceArn=STATE["redriven"])["Results"]
    assert tasks and tasks[0]["Status"] in ("RUNNING", "COMPLETED"), tasks


def md5_of_attributes(attrs: dict[str, Untyped]) -> str:
    """The SQS Developer Guide's "Calculating the MD5 message digest for message attributes"."""
    buffer = b""
    for name in sorted(attrs):
        value = attrs[name]
        data_type = value["DataType"]
        binary = data_type.startswith("Binary")
        raw = value["BinaryValue"] if binary else value["StringValue"].encode()
        for part in (name.encode(), data_type.encode()):
            buffer += struct.pack("!I", len(part)) + part
        buffer += bytes([2 if binary else 1]) + struct.pack("!I", len(raw)) + raw
    return hashlib.md5(buffer).hexdigest()


ATTRS = {
    "zeta": {"DataType": "String", "StringValue": "héllo"},
    "Alpha": {"DataType": "Number", "StringValue": "42"},
    "blob": {"DataType": "Binary.png", "BinaryValue": b"\x00\x01\xff"},
}


def message_attributes() -> str | None:
    url = queue("mattr")
    sent = sqs.send_message(QueueUrl=url, MessageBody="x", MessageAttributes=ATTRS)
    assert sent.get("MD5OfMessageAttributes") == md5_of_attributes(ATTRS), "send MD5"
    got = receive(url, wait=2, MessageAttributeNames=["All"], VisibilityTimeout=0)[0]
    assert got["MessageAttributes"] == ATTRS, got["MessageAttributes"]
    assert got.get("MD5OfMessageAttributes") == md5_of_attributes(ATTRS), "receive MD5"
    one = receive(url, wait=2, MessageAttributeNames=["Alpha"])[0]
    subset = {"Alpha": ATTRS["Alpha"]}
    assert one["MessageAttributes"] == subset, "filter by name"
    assert one["MD5OfMessageAttributes"] == md5_of_attributes(subset), "MD5 of the filtered set"


def dedup() -> str | None:
    url = queue("dedup", fifo=True)
    a = sqs.send_message(
        QueueUrl=url, MessageBody="1", MessageGroupId="g", MessageDeduplicationId="k"
    )
    b = sqs.send_message(
        QueueUrl=url, MessageBody="2", MessageGroupId="g", MessageDeduplicationId="k"
    )
    assert [m["Body"] for m in drain(url, 2)] == ["1"], "duplicate delivered"
    content = queue("content", {"ContentBasedDeduplication": "true"}, fifo=True)
    for body in ("same", "same", "other"):
        sqs.send_message(QueueUrl=content, MessageBody=body, MessageGroupId="g")
    assert [m["Body"] for m in drain(content, 3)] == ["same", "other"]
    assert a["MessageId"] == b["MessageId"], (
        "one delivery, but the duplicate send got a new MessageId"
    )


def purge() -> str | None:
    url = queue("purge")
    for i in range(5):
        sqs.send_message(QueueUrl=url, MessageBody=str(i))
    sqs.purge_queue(QueueUrl=url)
    assert not receive(url, wait=1)


def purge_twice() -> str | None:
    url = queue("purge2")
    sqs.purge_queue(QueueUrl=url)
    code = code_of(lambda: sqs.purge_queue(QueueUrl=url))
    assert "PurgeQueueInProgress" in code, code


def tags() -> str | None:
    url = queue("tags", tags={"a": "1"})
    sqs.tag_queue(QueueUrl=url, Tags={"b": "2"})
    assert sqs.list_queue_tags(QueueUrl=url)["Tags"] == {"a": "1", "b": "2"}
    sqs.untag_queue(QueueUrl=url, TagKeys=["a"])
    assert sqs.list_queue_tags(QueueUrl=url)["Tags"] == {"b": "2"}


def key_id() -> str:
    found = import_module("boto3").session.Session().get_credentials()
    return str(found.access_key)


def wrong_secret() -> str | None:
    return code_of(
        lambda: client(
            "sqs",
            aws_access_key_id=key_id(),
            aws_secret_access_key="not-the-secret",
        ).list_queues()
    )


def unknown_key() -> str | None:
    return code_of(
        lambda: client(
            "sqs",
            aws_access_key_id="AKIAUNKNOWNKEY000000",
            aws_secret_access_key="not-the-secret",
        ).list_queues()
    )


def query(params: dict[str, str], secret: str | None = None) -> tuple[int, ET.Element]:
    """The older form of the API, signed by botocore and sent as a form."""
    session = import_module("boto3").session.Session()
    found = session.get_credentials().get_frozen_credentials()
    credentials = import_module("botocore.credentials").Credentials(
        found.access_key, secret or found.secret_key, found.token
    )
    address = (ENDPOINT or f"https://sqs.{REGION}.amazonaws.com") + "/"
    request = import_module("botocore.awsrequest").AWSRequest(
        "POST",
        address,
        data=dict(params, Version="2012-11-05"),
        headers={"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"},
    )
    import_module("botocore.auth").SigV4Auth(credentials, "sqs", REGION).add_auth(request)
    prepared = request.prepare()
    response = httpx.post(
        prepared.url, content=prepared.body, headers=dict(prepared.headers), timeout=20
    )
    text = response.text
    assert text.lstrip().startswith("<"), f"HTTP {response.status_code}, not XML: {text[:120]}"
    root = ET.fromstring(text)
    for node in root.iter():
        node.tag = node.tag.split("}")[-1]
    return response.status_code, root


def query_protocol() -> str | None:
    name = f"query-{RUN}"
    status, root = query(
        {
            "Action": "CreateQueue",
            "QueueName": name,
            "Attribute.1.Name": "VisibilityTimeout",
            "Attribute.1.Value": "30",
        }
    )
    assert status == 200 and root.tag == "CreateQueueResponse", (status, root.tag)
    url = str(root.findtext(".//QueueUrl"))
    status, root = query(
        {
            "Action": "SendMessage",
            "QueueUrl": url,
            "MessageBody": "q <&>",
            "MessageAttribute.1.Name": "Alpha",
            "MessageAttribute.1.Value.DataType": "Number",
            "MessageAttribute.1.Value.StringValue": "42",
        }
    )
    assert root.findtext(".//MD5OfMessageBody") == hashlib.md5(b"q <&>").hexdigest()
    assert root.findtext(".//MD5OfMessageAttributes") == md5_of_attributes(
        {"Alpha": ATTRS["Alpha"]}
    )
    status, root = query(
        {
            "Action": "ReceiveMessage",
            "QueueUrl": url,
            "WaitTimeSeconds": "2",
            "MessageAttributeName.1": "All",
        }
    )
    assert root.findtext(".//Message/Body") == "q <&>"
    assert root.findtext(".//Message/MessageAttribute/Value/StringValue") == "42"
    handle = str(root.findtext(".//ReceiptHandle"))
    status, root = query({"Action": "DeleteMessage", "QueueUrl": url, "ReceiptHandle": handle})
    assert status == 200 and root.tag == "DeleteMessageResponse"
    status, root = query({"Action": "GetQueueUrl", "QueueName": "absent-" + RUN})
    code = root.findtext(".//Error/Code")
    assert status == 400 and code == "AWS.SimpleQueueService.NonExistentQueue", (status, code)


def query_wrong_secret() -> str | None:
    status, root = query({"Action": "ListQueues"}, secret="not-the-secret")
    assert status == 403, f"HTTP {status} {root.tag}"
    return str(root.findtext(".//Code"))


def concurrency() -> str | None:
    url = queue("many", {"VisibilityTimeout": "60"})
    total = 1000
    with ThreadPoolExecutor(8) as pool:
        list(
            pool.map(
                lambda i: sqs.send_message_batch(
                    QueueUrl=url,
                    Entries=[{"Id": str(j), "MessageBody": str(i * 10 + j)} for j in range(10)],
                ),
                range(total // 10),
            )
        )
    seen, lock = [], threading.Lock()

    def consume(_: int) -> None:
        own, empty = sqs, 0
        while empty < 2:
            batch = own.receive_message(
                QueueUrl=url, MaxNumberOfMessages=10, WaitTimeSeconds=1
            ).get("Messages", [])
            empty = 0 if batch else empty + 1
            if batch:
                with lock:
                    seen.extend(int(m["Body"]) for m in batch)
                own.delete_message_batch(
                    QueueUrl=url,
                    Entries=[
                        {"Id": str(k), "ReceiptHandle": m["ReceiptHandle"]}
                        for k, m in enumerate(batch)
                    ],
                )

    start = time.time()
    with ThreadPoolExecutor(32) as pool:
        list(pool.map(consume, range(32)))
    lost, twice = total - len(set(seen)), len(seen) - len(set(seen))
    assert lost == 0 and twice == 0, f"lost {lost}, twice {twice}"
    return f"{total} messages, 32 consumers, {time.time() - start:.1f}s, lost 0, twice 0"


def fifo_concurrency() -> str | None:
    url = queue("fmany", {"VisibilityTimeout": "60"}, fifo=True)
    for i in range(30):
        sqs.send_message_batch(
            QueueUrl=url,
            Entries=[
                {
                    "Id": str(g),
                    "MessageBody": f"{g}:{i}",
                    "MessageGroupId": str(g),
                    "MessageDeduplicationId": f"{g}:{i}",
                }
                for g in range(8)
            ],
        )
    order, lock = {}, threading.Lock()

    def consume(_: int) -> None:
        own, empty = sqs, 0
        while empty < 3:
            batch = own.receive_message(QueueUrl=url, MaxNumberOfMessages=3, WaitTimeSeconds=1).get(
                "Messages", []
            )
            empty = 0 if batch else empty + 1
            for message in batch:
                group, index = message["Body"].split(":")
                with lock:
                    order.setdefault(group, []).append(int(index))
                own.delete_message(QueueUrl=url, ReceiptHandle=message["ReceiptHandle"])

    with ThreadPoolExecutor(12) as pool:
        list(pool.map(consume, range(12)))
    bad = [g for g in order if order[g] != list(range(30))]
    assert len(order) == 8 and not bad, f"groups {len(order)}, out of order or repeated: {bad}"


def restart() -> str:
    url = queue("restart", {"VisibilityTimeout": "8"}, tags={"keep": "1"})
    for i in range(20):
        sqs.send_message(QueueUrl=url, MessageBody=str(i))
    held = receive(url, count=5, wait=1)
    command("RESTART")
    come_back()
    assert sqs.list_queue_tags(QueueUrl=url).get("Tags") == {"keep": "1"}, "tags gone"
    early = {m["Body"] for m in receive(url)}
    hidden = {m["Body"] for m in held}
    got = set(early)
    end = time.time() + 20
    while len(got) < 20 and time.time() < end:
        got |= {m["Body"] for m in receive(url, wait=1)}
    assert len(got) == 20, f"{len(got)} of 20 after restart"
    return f"20 of 20; in-flight redelivered at once: {len(early & hidden)} of {len(hidden)}"


def kill_in_the_middle() -> str:
    """Kill the server while messages go in and come out. Nothing acknowledged may be lost."""
    if not os.environ.get("CLOUD_CHECK_KILL"):
        raise NotRun("CLOUD_CHECK_KILL is not set")
    url = queue("kill", {"VisibilityTimeout": "5"})
    sent: list[str] = []
    done: set[str] = set()
    # A delete that got no answer may or may not have happened, so it cannot count as a loss.
    asked: set[str] = set()
    stop = threading.Event()

    busy = threading.Event()

    def produce() -> None:
        i = 0
        while not stop.is_set() and i < 5000:
            try:
                sqs.send_message(QueueUrl=url, MessageBody=str(i))
            except Exception:
                return
            sent.append(str(i))
            i += 1
            if len(sent) >= 1300 and len(done) >= 100:
                busy.set()

    def consume() -> None:
        while not stop.is_set():
            try:
                batch = sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=5, WaitTimeSeconds=1)
                for message in batch.get("Messages", []):
                    asked.add(message["Body"])
                    sqs.delete_message(QueueUrl=url, ReceiptHandle=message["ReceiptHandle"])
                    done.add(message["Body"])
            except Exception:
                return

    for first in range(0, 1000, 10):
        bodies = [f"waiting-{first + j}" for j in range(10)]
        entries = [{"Id": str(j), "MessageBody": body} for j, body in enumerate(bodies)]
        sqs.send_message_batch(QueueUrl=url, Entries=entries)
        sent.extend(bodies)
    threads = [threading.Thread(target=produce)]
    threads += [threading.Thread(target=consume) for _ in range(4)]
    for thread in threads:
        thread.start()
    assert busy.wait(60), f"only {len(sent)} sent and {len(done)} finished in a minute"
    command("KILL")
    unfinished = len(sent) - len(done)
    stop.set()
    for thread in threads:
        thread.join(40)
    command("START")
    come_back()
    end, empty = time.time() + 120, 0
    # A message taken just before the kill shows again only when its 5 seconds end.
    while (set(sent) - done - asked) and empty < 10 and time.time() < end:
        batch = receive(url, wait=1)
        empty = 0 if batch else empty + 1
        for message in batch:
            done.add(message["Body"])
            sqs.delete_message(QueueUrl=url, ReceiptHandle=message["ReceiptHandle"])
    lost = set(sent) - done - asked
    assert sent and not lost, f"{len(sent)} acknowledged, {len(lost)} lost"
    return (
        f"{len(sent)} acknowledged sends, {unfinished} still queued or in flight at the kill, "
        f"{len(asked - done)} deletes without an answer, 0 lost"
    )


def ten_thousand() -> str:
    url = queue("bulk", {"VisibilityTimeout": "120"})
    total = 10_000

    def send(first: int) -> None:
        entries = [{"Id": str(j), "MessageBody": str(first + j)} for j in range(10)]
        out = sqs.send_message_batch(QueueUrl=url, Entries=entries)
        assert len(out["Successful"]) == 10

    start = time.time()
    with ThreadPoolExecutor(16) as pool:
        list(pool.map(send, range(0, total, 10)))
    sending = time.time() - start

    seen: list[int] = []
    lock = threading.Lock()

    def consume(_: int) -> None:
        own, empty = sqs, 0
        while empty < 3:
            out = own.receive_message(QueueUrl=url, MaxNumberOfMessages=10, WaitTimeSeconds=1)
            batch = out.get("Messages", [])
            empty = 0 if batch else empty + 1
            if batch:
                own.delete_message_batch(
                    QueueUrl=url,
                    Entries=[
                        {"Id": str(k), "ReceiptHandle": m["ReceiptHandle"]}
                        for k, m in enumerate(batch)
                    ],
                )
                with lock:
                    seen.extend(int(m["Body"]) for m in batch)
                    if len(set(seen)) == total:
                        STATE.setdefault("drained", str(time.time()))

    start = time.time()
    with ThreadPoolExecutor(32) as pool:
        list(pool.map(consume, range(32)))
    taking = float(STATE["drained"]) - start if "drained" in STATE else float("inf")
    lost, twice = total - len(set(seen)), len(seen) - len(set(seen))
    assert lost == 0, f"lost {lost}"
    return (
        f"{total} messages: sent {total / sending:.0f}/s (16 senders), "
        f"received and deleted {total / taking:.0f}/s (32 consumers), twice {twice}"
    )


class Report:
    def __init__(self, wanted: list[str]) -> None:
        self.wanted = wanted
        self.count = {"PASS": 0, "FAIL": 0, "NOTRUN": 0}

    def check(self, name: str, step: Callable[[], object]) -> None:
        if self.wanted and name not in self.wanted:
            return
        start = time.time()
        try:
            detail, status = step(), "PASS"
        except NotRun as error:
            detail, status = error, "NOTRUN"
        except AssertionError as error:
            line = traceback.extract_tb(error.__traceback__)[-1].lineno
            detail, status = f"{error} (line {line})", "FAIL"
        except Exception as error:
            detail, status = f"{type(error).__name__}: {error}", "FAIL"
        self.count[status] += 1
        took = time.time() - start
        print(f"{status:6} {name:32} {took:5.1f}s {str(detail or '')[:200]}", flush=True)


Slot = dict[str, Untyped]
FIRING: dict[str, Slot] = {}


def pair(label: str, fifo: bool = False) -> tuple[str, str]:
    made = {"FifoQueue": "true", "ContentBasedDeduplication": "true"} if fifo else {}
    url = queue(f"s-{label}", made, fifo)
    return url, arn(url)


def role() -> str:
    given = os.environ.get("CLOUD_CHECK_ROLE_ARN")
    if given:
        return given
    return f"arn:aws:iam::{STATE['account']}:role/scheduler"


def target(to: str, payload: str = "hi", **extra: object) -> dict[str, object]:
    return {"Arn": to, "RoleArn": role(), "Input": payload, **extra}


def at(seconds: int, zone: str = "UTC") -> str:
    when = dt.datetime.now(ZoneInfo(zone)) + dt.timedelta(seconds=seconds)
    return f"at({when:%Y-%m-%dT%H:%M:%S})"


def create(label: str, expression: str, to: dict[str, object], **extra: object) -> Untyped:
    extra.setdefault("FlexibleTimeWindow", {"Mode": "OFF"})
    name = f"{label}-{RUN}"
    SCHEDULES.append((name, str(extra.get("GroupName", "default"))))
    return sched.create_schedule(Name=name, ScheduleExpression=expression, Target=to, **extra)


def crud() -> None:
    _, to = pair("crud")
    made = create("crud", "rate(1 day)", target(to), Description="d", State="DISABLED")
    assert made["ScheduleArn"].startswith("arn:aws:scheduler:")
    got = sched.get_schedule(Name=f"crud-{RUN}")
    assert got["ScheduleExpression"] == "rate(1 day)" and got["Target"]["Arn"] == to
    assert got["Description"] == "d"
    listed = sched.list_schedules(NamePrefix="crud")["Schedules"]
    assert f"crud-{RUN}" in [s["Name"] for s in listed]
    clash = code_of(lambda: create("crud", "rate(1 day)", target(to)))
    assert clash == "ConflictException", clash
    sched.update_schedule(
        Name=f"crud-{RUN}",
        ScheduleExpression="rate(2 days)",
        Target=target(to),
        FlexibleTimeWindow={"Mode": "OFF"},
    )
    got = sched.get_schedule(Name=f"crud-{RUN}")
    assert got["ScheduleExpression"] == "rate(2 days)"
    assert not got.get("Description"), "update must replace all"
    sched.delete_schedule(Name=f"crud-{RUN}")
    gone = code_of(lambda: sched.get_schedule(Name=f"crud-{RUN}"))
    assert gone == "ResourceNotFoundException", gone


def groups_and_tags() -> None:
    group = f"g-{RUN}"
    GROUPS.append(group)
    made = sched.create_schedule_group(Name=group, Tags=[{"Key": "a", "Value": "1"}])
    group_arn = made["ScheduleGroupArn"]
    sched.tag_resource(ResourceArn=group_arn, Tags=[{"Key": "b", "Value": "2"}])
    sched.untag_resource(ResourceArn=group_arn, TagKeys=["a"])
    found = sched.list_tags_for_resource(ResourceArn=group_arn)["Tags"]
    assert found == [{"Key": "b", "Value": "2"}], found
    create("ingroup", "rate(1 day)", target(pair("grp")[1]), GroupName=group, State="DISABLED")
    assert len(sched.list_schedules(GroupName=group)["Schedules"]) == 1
    assert group in [g["Name"] for g in sched.list_schedule_groups()["ScheduleGroups"]]
    sched.delete_schedule_group(Name=group)


def refused_input() -> None:
    _, to = pair("bad")
    wrong: list[str] = []
    cases: tuple[tuple[str, str, dict[str, object]], ...] = (
        ("badexpr", "every minute", {}),
        ("badrate", "rate(0 minutes)", {}),
        ("badcron", "cron(* * * *)", {}),
        ("badzone", "rate(1 day)", {"ScheduleExpressionTimezone": "Mars/Base"}),
        ("badflex", "rate(1 day)", {"FlexibleTimeWindow": {"Mode": "FLEXIBLE"}}),
    )
    for label, expression, extra in cases:
        try:
            create(label, expression, target(to), State="DISABLED", **extra)
            wrong.append(f"{label} accepted")
        except Exception as error:
            if "ValidationException" not in str(error):
                wrong.append(f"{label} {error}")
    assert not wrong, ", ".join(wrong)


def schedules_wrong_secret() -> str:
    bad = client("scheduler", aws_access_key_id=key_id(), aws_secret_access_key="not-the-secret")
    return code_of(lambda: bad.list_schedules())


def summer_zone() -> str:
    """A zone that is on daylight saving time today, so its offset is not its usual one."""
    now = dt.datetime.now(dt.UTC)
    for name in ("Australia/Sydney", "Europe/London", "America/Santiago"):
        if now.astimezone(ZoneInfo(name)).dst():
            return name
    return "UTC"


def arm() -> None:
    """Create every firing schedule at once, so that one wait covers them all."""

    def add(
        label: str,
        expression: str,
        fifo: bool = False,
        to: Callable[[str, str], dict[str, object]] | None = None,
        **extra: object,
    ) -> None:
        url, queue_arn = pair(label, fifo)
        FIRING[label] = {"url": url, "got": [], "at": []}
        try:
            given = to(url, queue_arn) if to else target(queue_arn, label)
            create(label, expression, given, **extra)
        except Exception as error:
            FIRING[label]["error"] = f"create refused: {type(error).__name__}: {error}"

    STATE["start"] = str(time.time())
    zone = summer_zone()
    add("once", at(20))
    add("kolkata", at(20, "Asia/Kolkata"), ScheduleExpressionTimezone="Asia/Kolkata")
    add("summer", at(20, zone), ScheduleExpressionTimezone=zone)
    add("rate", "rate(1 minute)")
    add("cron", "cron(* * * * ? *)")
    add("disabled", at(20), State="DISABLED")
    add("future", "rate(1 minute)", StartDate=dt.datetime.now(dt.UTC) + dt.timedelta(hours=1))
    add("gone", at(20), ActionAfterCompletion="DELETE")
    add(
        "fifo",
        at(20),
        fifo=True,
        to=lambda url, a: target(a, "fifo", SqsParameters={"MessageGroupId": "g"}),
    )
    add(
        "universal",
        at(20),
        to=lambda url, a: target(
            "arn:aws:scheduler:::aws-sdk:sqs:sendMessage",
            json.dumps({"QueueUrl": url, "MessageBody": "universal"}),
        ),
    )
    add(
        "context",
        at(20),
        to=lambda url, a: target(
            a,
            "<aws.scheduler.schedule-arn>|<aws.scheduler.scheduled-time>|"
            "<aws.scheduler.attempt-number>",
        ),
    )
    add("flex", at(20), FlexibleTimeWindow={"Mode": "FLEXIBLE", "MaximumWindowInMinutes": 1})
    dead_url, dead_arn = pair("dlq")
    FIRING["dlq"] = {"url": dead_url, "got": [], "at": []}
    try:
        absent = f"arn:aws:sqs:{REGION}:{STATE['account']}:absent-{RUN}"
        create(
            "dlq",
            at(20),
            target(
                absent,
                DeadLetterConfig={"Arn": dead_arn},
                RetryPolicy={"MaximumRetryAttempts": 0},
            ),
        )
    except Exception as error:
        FIRING["dlq"]["error"] = f"create refused: {type(error).__name__}: {error}"


def collect() -> None:
    start = float(STATE["start"])
    while time.time() - start < 150:
        for found in FIRING.values():
            if "error" in found:
                continue
            out = sqs.receive_message(
                QueueUrl=found["url"],
                MaxNumberOfMessages=10,
                VisibilityTimeout=600,
                MessageSystemAttributeNames=["All"],
            )
            for message in out.get("Messages", []):
                found["got"].append(message)
                found["at"].append(round(time.time() - start, 1))
        time.sleep(0.5)


def slot(label: str) -> Slot:
    found = FIRING[label]
    assert "error" not in found, found["error"]
    return found


def fired(label: str, body: str | None = None) -> str:
    found = slot(label)
    assert found["got"], "never delivered"
    assert len(found["got"]) == 1, f"delivered {len(found['got'])} times at {found['at']}"
    text = found["got"][0]["Body"]
    assert body is None or text == body, text[:120]
    # Amazon fires within a minute of the time, and a flexible window adds up to one more.
    assert found["at"][0] <= 145, f"late: {found['at'][0]}s"
    return f"at +{found['at'][0]}s (due +20s)"


def rate_repeats() -> str:
    found = slot("rate")
    assert len(found["got"]) >= 2, f"deliveries at {found['at']}"
    return f"deliveries at {found['at']}"


def cron_fires() -> str:
    found = slot("cron")
    assert 1 <= len(found["got"]) <= 3, f"deliveries at {found['at']}"
    return f"deliveries at {found['at']}"


def silent(label: str) -> None:
    found = slot(label)
    assert not found["got"], f"delivered at {found['at']}"


def delete_after_completion() -> None:
    fired("gone")
    code = code_of(lambda: sched.get_schedule(Name=f"gone-{RUN}"))
    assert code == "ResourceNotFoundException", code


def context_attributes() -> str:
    found = slot("context")
    assert found["got"], "never delivered"
    body = str(found["got"][0]["Body"])
    assert "<aws." not in body and "arn:aws:scheduler" in body and body.endswith("|1"), body
    return body


def dead_letter_queue() -> str:
    found = slot("dlq")
    assert found["got"], "no dead-letter event"
    return str(found["got"][0]["Body"])[:80]


def survive(how: str) -> str:
    if not os.environ.get(f"CLOUD_CHECK_{how}"):
        raise NotRun(f"CLOUD_CHECK_{how} is not set")
    label = how.lower()
    url, to = pair(label)
    create(label, at(20), target(to, label))
    if how == "KILL":
        time.sleep(6)
    command(how)
    if how == "KILL":
        command("START")
    come_back()
    sched.get_schedule(Name=f"{label}-{RUN}")
    end = time.time() + 75
    while time.time() < end:
        if sqs.receive_message(QueueUrl=url, WaitTimeSeconds=2).get("Messages"):
            return "kept and fired"
    raise AssertionError("schedule kept but never fired")


def schedule_checks(report: Report) -> None:
    checks: list[tuple[str, Callable[[], object]]] = [
        ("crud", crud),
        ("groups_and_tags", groups_and_tags),
        ("refused_input", refused_input),
        ("schedules_wrong_secret", schedules_wrong_secret),
    ]
    firing: list[tuple[str, Callable[[], object]]] = [
        ("one_time", lambda: fired("once", "once")),
        ("one_time_timezone", lambda: fired("kolkata", "kolkata")),
        ("daylight_saving_offset", lambda: fired("summer", "summer")),
        ("rate_repeats", rate_repeats),
        ("cron_fires", cron_fires),
        ("disabled_stays_silent", lambda: silent("disabled")),
        ("start_date_waits", lambda: silent("future")),
        ("delete_after_completion", delete_after_completion),
        ("fifo_group_target", lambda: fired("fifo", "fifo")),
        ("universal_target", lambda: fired("universal", "universal")),
        ("context_attributes", context_attributes),
        ("flexible_window", lambda: fired("flex", "flex")),
        ("dead_letter_queue", dead_letter_queue),
    ]
    STATE["account"] = pair("account")[1].split(":")[4]
    names = [name for name, _ in firing]
    if not report.wanted or set(names) & set(report.wanted):
        arm()
    for name, step in checks:
        report.check(name, step)
    if FIRING:
        collect()
    for name, step in firing:
        report.check(name, step)
    report.check("restart_keeps_schedule", lambda: survive("RESTART"))
    report.check("kill_keeps_schedule", lambda: survive("KILL"))


def clean_up() -> None:
    for name, group in SCHEDULES:
        try:
            sched.delete_schedule(Name=name, GroupName=group)
        except Exception as error:
            if "ResourceNotFound" not in str(error):
                print(f"left behind: schedule {name}: {type(error).__name__}")
    for group in GROUPS:
        try:
            sched.delete_schedule_group(Name=group)
        except Exception as error:
            if "ResourceNotFound" not in str(error):
                print(f"left behind: group {group}: {type(error).__name__}")
    for url in set(QUEUES):
        try:
            sqs.delete_queue(QueueUrl=url)
        except Exception as error:
            if "NonExistent" not in str(error):
                print(f"left behind: {url}: {type(error).__name__}")


QUEUE_CHECKS = (
    standard,
    fifo_order,
    fifo_group_lock,
    fifo_rules,
    batches,
    batch_limits,
    size_limit,
    errors,
    attributes,
    list_queues,
    long_polling,
    visibility,
    change_visibility,
    delay,
    dead_letter,
    redrive,
    message_attributes,
    dedup,
    purge,
    purge_twice,
    tags,
    wrong_secret,
    unknown_key,
    query_protocol,
    query_wrong_secret,
    concurrency,
    fifo_concurrency,
    list_move_tasks,
    ten_thousand,
    restart,
    kill_in_the_middle,
)


def main(wanted: list[str]) -> int:
    come_back()
    report = Report(wanted)
    try:
        for step in QUEUE_CHECKS:
            report.check(step.__name__, step)
        schedule_checks(report)
    finally:
        clean_up()
    print(f"{ENDPOINT or 'Amazon'}: {report.count}")
    return 1 if report.count["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
