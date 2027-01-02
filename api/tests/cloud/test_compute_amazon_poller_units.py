"""Event source poller: how a call's answer settles a batch, and the event each message becomes. No
database, no function."""

from __future__ import annotations

from app.cloud.compute import amazon_event_poller as poller
from app.cloud.compute.amazon_functions_run import Outcome, Target

ARN = "arn:aws:sqs:us-east-1:123456789012:orders"


TARGET = Target(
    name="f",
    version="$LATEST",
    region="us-east-1",
    config={},
    sha256="",
    code=None,
    image_uri=None,
    reserved=None,
    files_key="",
)


def _call(response_types: list[str]) -> poller.Call:
    return poller.Call(target=TARGET, timeout_s=3, payload=b"", response_types=response_types)


def _outcome(payload: bytes, function_error: str | None = None) -> Outcome:
    return Outcome(payload=payload, function_error=function_error)


def test_a_reported_item_is_kept_and_the_rest_are_deleted() -> None:
    call = _call(["ReportBatchItemFailures"])
    failed, reason = poller._settle_result(
        call, _outcome(b'{"batchItemFailures": [{"itemIdentifier": "m1"}]}')
    )
    assert failed == {"m1"} and reason is None


def test_a_function_error_keeps_the_whole_batch() -> None:
    failed, reason = poller._settle_result(_call([]), _outcome(b"", function_error="Unhandled"))
    assert failed == set() and reason == "Function error"


def test_an_answer_of_the_wrong_shape_keeps_the_whole_batch() -> None:
    failed, reason = poller._settle_result(_call(["ReportBatchItemFailures"]), _outcome(b"[]"))
    assert failed == set() and reason == "Invalid answer: the batch is kept"


def test_without_the_response_type_every_message_is_deleted() -> None:
    failed, reason = poller._settle_result(
        _call([]), _outcome(b'{"batchItemFailures": [{"itemIdentifier": "m1"}]}')
    )
    assert failed == set() and reason is None


def test_a_message_becomes_sqs_event_shape() -> None:
    message = {"MessageId": "m1", "ReceiptHandle": "r1", "Body": "hi", "MD5OfBody": "x"}
    event = poller._record(message, ARN, "us-east-1")
    assert event["eventSource"] == "aws:sqs"
    assert event["eventSourceARN"] == ARN
    assert event["body"] == "hi" and event["receiptHandle"] == "r1"
    assert event["attributes"] == {} and event["messageAttributes"] == {}


def test_a_batch_answer_must_name_its_items_as_text() -> None:
    assert poller.failed_items(b"") == set()
    assert poller.failed_items(b"not json") is None
    assert poller.failed_items(b"[]") is None
    assert poller.failed_items(b'{"batchItemFailures": "m1"}') is None
    assert poller.failed_items(b'{"batchItemFailures": ["m1"]}') is None
    assert poller.failed_items(b'{"batchItemFailures": [{"itemIdentifier": 7}]}') is None
    assert poller.failed_items(b'{"batchItemFailures": [{"itemIdentifier": "m2"}]}') == {"m2"}
