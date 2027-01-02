"""Function URLs and event source mappings: the settings rules, the public answer, and the poller's
reading of a reply.

No database, no container and no network: each function is called with plain values.
"""

import json
from types import SimpleNamespace
from typing import cast

import pytest
from starlette.responses import Response

from app.cloud.call import Refused
from app.cloud.compute import amazon_event_mappings as mappings
from app.cloud.compute import amazon_event_poller as poller
from app.cloud.compute import amazon_function_urls as urls
from app.cloud.compute import amazon_function_urls_serve as serve
from app.cloud.compute.amazon_functions_common import Ask


def test_cors_rules_are_checked_part_by_part() -> None:
    assert urls.cors_of(None) == {}
    good = urls.cors_of(
        {"AllowOrigins": ["https://a.example"], "AllowMethods": ["GET"], "MaxAge": 10}
    )
    assert good == {"AllowOrigins": ["https://a.example"], "AllowMethods": ["GET"], "MaxAge": 10}
    with pytest.raises(Refused):
        urls.cors_of({"AllowMethods": ["TRACE"]})
    with pytest.raises(Refused):
        urls.cors_of({"MaxAge": True})
    with pytest.raises(Refused):
        urls.cors_of({"AllowCredentials": "yes"})
    with pytest.raises(Refused):
        urls.cors_of("not an object")


def test_auth_type_and_invoke_mode() -> None:
    with pytest.raises(Refused):
        urls._auth(None, required=True)
    with pytest.raises(Refused):
        urls._auth("ANYONE", required=False)
    assert urls._auth("NONE", required=True) == "NONE"
    assert urls._auth(None, required=False) is None
    with pytest.raises(Refused):
        urls._mode("RESPONSE_STREAM")
    with pytest.raises(Refused):
        urls._mode("SOMETHING")
    assert urls._mode("BUFFERED") == "BUFFERED"
    assert urls._mode(None) is None


def test_host_and_address() -> None:
    assert urls.host_of({"host": "example.test:8000"}) == "example.test:8000"
    assert urls.host_of({}) == "127.0.0.1"
    assert urls.address("example.test", "abc") == "http://example.test/lambda-url/abc/"


def test_cors_headers_follow_the_origin_rules() -> None:
    cors = {
        "AllowOrigins": ["https://a.example"],
        "AllowMethods": ["GET", "POST"],
        "MaxAge": 5,
        "AllowCredentials": True,
    }
    allowed = serve.cors_headers(cors, "https://a.example")
    assert allowed["Access-Control-Allow-Origin"] == "https://a.example"
    assert allowed["Access-Control-Allow-Methods"] == "GET,POST"
    assert allowed["Access-Control-Max-Age"] == "5"
    assert allowed["Access-Control-Allow-Credentials"] == "true"
    assert serve.cors_headers(cors, "https://b.example") == {}
    assert serve.cors_headers({"AllowOrigins": ["*"]}, None) == {"Access-Control-Allow-Origin": "*"}
    assert serve.cors_headers({}, "https://a.example") == {}


def test_split_gives_the_id_and_the_path_the_function_sees() -> None:
    assert serve._split("/lambda-url/abc/x/y") == ("abc", "/x/y")
    assert serve._split("/lambda-url/abc") == ("abc", "/")
    assert serve._split("/lambda-url/abc/") == ("abc", "/")


def test_body_is_base64_when_it_is_not_text() -> None:
    assert serve._body_of(b"") == ("", False)
    assert serve._body_of(b"hello") == ("hello", False)
    assert serve._body_of(b"\xff\x00") == ("/wA=", True)


def test_a_proxy_answer_sets_status_headers_and_body() -> None:
    payload = json.dumps({"statusCode": 201, "headers": {"x-a": "1"}, "body": "hi"}).encode()
    reply = serve.answer_of(payload, {})
    assert isinstance(reply, Response)
    assert reply.status_code == 201
    assert reply.headers["x-a"] == "1"


def test_a_plain_answer_is_the_body_with_status_200() -> None:
    reply = serve.answer_of(b'{"n": 1}', {})
    assert reply.status_code == 200
    assert serve.answer_of(b"not json", {}).status_code == 200


def test_a_bad_status_is_a_bad_gateway() -> None:
    reply = serve.answer_of(json.dumps({"statusCode": 9}).encode(), {})
    assert reply.status_code == 502


def test_a_failed_function_answers_a_plain_bad_gateway_with_no_trace() -> None:
    reply = serve.failed_answer({"Access-Control-Allow-Origin": "*"})
    assert reply.status_code == 502
    assert b"stackTrace" not in reply.body and b"Internal Server Error" in reply.body


def test_a_bad_base64_body_is_a_bad_gateway_not_a_crash() -> None:
    payload = json.dumps(
        {"statusCode": 200, "body": "!!not base64!!", "isBase64Encoded": True}
    ).encode()
    assert serve.answer_of(payload, {}).status_code == 502


def test_failed_items_reads_the_reported_ids() -> None:
    assert poller.failed_items(b'{"batchItemFailures": [{"itemIdentifier": "m1"}]}') == {"m1"}
    assert poller.failed_items(b"{}") == set()
    assert poller.failed_items(b"not json") is None
    assert poller.failed_items(b"[]") is None
    assert poller.failed_items(b'{"batchItemFailures": "x"}') is None
    assert poller.failed_items(b'{"batchItemFailures": [{"x": 1}]}') is None


def test_a_stream_or_topic_is_not_a_queue() -> None:
    # Only the region and the account are read, so a namespace stands in for the call.
    ask = cast(
        Ask,
        SimpleNamespace(
            region="us-east-1",
            call=SimpleNamespace(settings=SimpleNamespace(cloud_account_id="000000000000")),
        ),
    )

    with pytest.raises(Refused):
        mappings._source_queue(ask, "arn:aws:kinesis:us-east-1:000000000000:stream/s")
    with pytest.raises(Refused):
        mappings._source_queue(ask, "arn:aws:dynamodb:us-east-1:000000000000:table/t/stream/x")
    with pytest.raises(Refused):
        mappings._source_queue(ask, "arn:aws:sns:us-east-1:000000000000:topic")
    assert (
        mappings._source_queue(ask, "arn:aws:sqs:us-east-1:000000000000:orders.fifo")
        == "orders.fifo"
    )
    with pytest.raises(Refused):
        mappings._source_queue(ask, "arn:aws:sqs:us-east-1:111111111111:orders")
