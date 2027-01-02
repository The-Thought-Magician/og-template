"""Azure's answers, streams, signatures, and mail and AI helpers, without a database or a network.

The addresses, the refusals before a sign-in, and the reading of bodies are in
test_mailai_azure_units.py."""

import base64
import hashlib
import hmac
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Any

import pytest
from fastapi import HTTPException

from app.cloud.auth import Caller
from app.cloud.call import Refused
from app.cloud.mailai import (
    azure_ai,
    azure_ai_chat,
    azure_ai_responses,
    azure_common,
    azure_mail,
    model_name,
)
from app.cloud.mailai.settings_azure import AzureMailaiSettings
from app.platforms import PlatformError
from app.platforms.ai_text import Reply, Tokens
from app.platforms.email import Email

WHEN = datetime(2027, 1, 1, 10, 0, tzinfo=UTC)


def refusal_of(call: Any, *args: Any) -> Refused:
    with pytest.raises(Refused) as caught:
        call(*args)
    return caught.value


async def collect(events: AsyncIterator[bytes]) -> list[bytes]:
    return [event async for event in events]


async def pieces(*items: str | Reply) -> AsyncIterator[str | Reply]:
    for item in items:
        yield item


# Chat answers and streams


def test_a_chat_answer_names_the_provider_model_and_counts_the_tokens() -> None:
    reply = Reply("Hi", Tokens(3, 2), "end")
    body = azure_ai_chat.answer_body(reply, "fake-model", WHEN)
    assert body["object"] == "chat.completion"
    assert body["model"] == "fake-model"
    assert body["choices"][0]["message"] == {"role": "assistant", "content": "Hi", "refusal": None}
    assert body["choices"][0]["finish_reason"] == "stop"
    assert body["usage"] == {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}
    assert body["created"] == int(WHEN.timestamp())


def test_a_chat_answer_without_counts_has_no_usage_and_maps_the_finish_reasons() -> None:
    body = azure_ai_chat.answer_body(Reply("", None, "length"), "m", WHEN)
    assert "usage" not in body
    assert body["choices"][0]["finish_reason"] == "length"
    other = azure_ai_chat.answer_body(Reply("", None, "other"), "m", WHEN)
    assert other["choices"][0]["finish_reason"] == "content_filter"


async def test_a_chat_stream_sends_the_role_then_the_pieces_then_the_end() -> None:
    last = Reply("hello", Tokens(1, 2), "end")
    events = await collect(
        azure_ai_chat.frames(pieces("llo", last), "he", "m", WHEN, include_usage=True)
    )
    text = b"".join(events).decode()
    assert '"role": "assistant"' in text
    assert '"content": "he"' in text and '"content": "llo"' in text
    assert '"finish_reason": "stop"' in text
    assert "usage" in text  # the counts are sent only with include_usage, and they are here
    assert events[-1] == b"data: [DONE]\n\n"


async def test_a_chat_stream_that_starts_with_the_reply_sends_the_usage_when_asked() -> None:
    reply = Reply("hi", Tokens(1, 1), "length")
    events = await collect(azure_ai_chat.frames(pieces(reply), reply, "m", WHEN, True))
    text = b"".join(events).decode()
    assert '"finish_reason": "length"' in text
    assert '"choices": []' in text and '"total_tokens": 2' in text


async def test_a_chat_stream_without_usage_or_counts_ends_without_it() -> None:
    reply = Reply("hi", None, "end")
    no_count = await collect(azure_ai_chat.frames(pieces(reply), reply, "m", WHEN, True))
    assert b"usage" not in b"".join(no_count)
    asked_not = await collect(azure_ai_chat.frames(pieces(reply), reply, "m", WHEN, False))
    assert b"usage" not in b"".join(asked_not)


async def test_a_chat_stream_that_fails_after_it_started_ends_with_an_error_object() -> None:
    async def broken() -> AsyncIterator[str | Reply]:
        yield "he"
        raise PlatformError("fake")

    events = await collect(azure_ai_chat.frames(broken(), "he", "m", WHEN, False))
    assert b"ServiceUnavailable" in events[-1]
    assert b"[DONE]" not in b"".join(events)


def test_the_chat_finish_map_and_the_usage_count_are_as_the_spec_lists() -> None:
    assert azure_ai_chat.FINISH == {"end": "stop", "length": "length", "other": "content_filter"}
    assert azure_ai_chat.usage_of(None) is None
    assert azure_ai_chat.chat_id().startswith("chatcmpl-")


# Responses answers and streams


def test_a_responses_answer_is_completed_with_its_text_and_is_not_stored() -> None:
    body = azure_ai_responses.answer_body(Reply("Hi", Tokens(2, 1), "end"), "m", "Short.", WHEN)
    assert body["object"] == "response"
    assert body["status"] == "completed"
    assert body["store"] is False
    assert body["output_text"] == "Hi"
    part = {"type": "output_text", "text": "Hi", "annotations": []}
    assert body["output"][0]["content"] == [part]
    assert body["usage"]["input_tokens"] == 2
    assert body["usage"]["input_tokens_details"] == {"cached_tokens": 0}
    assert body["instructions"] == "Short."


def test_a_responses_answer_that_hit_the_limit_is_incomplete_and_one_cut_short_fails() -> None:
    incomplete = azure_ai_responses.answer_body(Reply("a", None, "length"), "m", None, WHEN)
    assert incomplete["status"] == "incomplete"
    assert incomplete["incomplete_details"] == {"reason": "max_output_tokens"}
    assert "usage" not in incomplete
    failed = azure_ai_responses.answer_body(Reply("", None, "other"), "m", None, WHEN)
    assert failed["status"] == "failed"
    assert failed["output"] == []
    assert failed["error"]["code"] == "server_error"


async def test_a_responses_stream_sends_the_named_events_in_order() -> None:
    last = Reply("hello", Tokens(1, 2), "end")
    events = await collect(
        azure_ai_responses.frames(pieces("llo", last), "he", "m", "Short.", WHEN)
    )
    names = [event.split(b"\n", 1)[0].decode() for event in events]
    assert names[:3] == [
        "event: response.created",
        "event: response.in_progress",
        "event: response.output_item.added",
    ]
    assert names[-1] == "event: response.completed"
    assert names.count("event: response.output_text.delta") == 2
    numbers = [json.loads(event.split(b"data: ", 1)[1])["sequence_number"] for event in events]
    assert numbers == list(range(len(events)))


async def test_a_responses_stream_that_ends_with_a_reply_is_incomplete_when_cut() -> None:
    reply = Reply("ab", Tokens(1, 1), "length")
    events = await collect(azure_ai_responses.frames(pieces(reply), reply, "m", None, WHEN))
    assert events[-1].startswith(b"event: response.incomplete")


async def test_a_responses_stream_that_fails_ends_as_a_failed_response() -> None:
    async def broken() -> AsyncIterator[str | Reply]:
        yield "a"
        raise PlatformError("fake")

    events = await collect(azure_ai_responses.frames(broken(), "a", "m", None, WHEN))
    assert events[-1].startswith(b"event: response.failed")
    assert b"ServiceUnavailable" in events[-1]


def test_the_responses_status_map_and_the_ids_are_as_the_spec_lists() -> None:
    statuses = {"end": "completed", "length": "incomplete", "other": "failed"}
    assert azure_ai_responses.STATUS == statuses
    assert azure_ai_responses.response_id().startswith("resp_")
    assert azure_ai_responses._item_id().startswith("msg_")
    assert azure_ai_responses._usage(None) is None


# The signature of Communication Services and the date window


def test_the_content_hash_is_base64_of_sha256_of_the_body() -> None:
    expected = base64.b64encode(hashlib.sha256(b"").digest()).decode()
    assert azure_common.content_hash(b"") == expected


def test_the_signature_is_hmac_sha256_over_azures_string_to_sign() -> None:
    raw = b"k" * 64
    text = "POST\n/emails:send?api-version=2025-09-01\nDATE;host.example;HASH"
    expected = base64.b64encode(hmac.new(raw, text.encode(), hashlib.sha256).digest()).decode()
    got = azure_common.signature(
        raw, "POST", "/emails:send?api-version=2025-09-01", "DATE", "host.example", "HASH"
    )
    assert got == expected


def test_the_date_must_be_a_date_within_the_window() -> None:
    now = WHEN
    azure_common.check_date(format_datetime(now), now)
    for bad, message in (
        ("", "no x-ms-date"),
        ("not a date", "not a date"),
        (format_datetime(now - timedelta(hours=1)), "too far"),
        ("Fri, 01 Jan 2027 10:00:00 -0000", "too far"),
    ):
        assert message in refusal_of(azure_common.check_date, bad, now).message


def test_the_hmac_header_must_have_the_signed_fields_and_a_base64_signature() -> None:
    good = "HMAC-SHA256 SignedHeaders=x-ms-date;host;x-ms-content-sha256&Signature=abc+/=="
    assert azure_common.HMAC_HEADER.fullmatch(good)
    assert azure_common.HMAC_HEADER.fullmatch(good.replace("host;", "")) is None
    assert azure_common.HMAC_HEADER.fullmatch(good.replace("abc+/==", "a b")) is None


# Mail: the sender, the content, the recipients and the headers


def test_a_bare_address_is_the_one_inside_the_angle_brackets() -> None:
    assert azure_mail.bare_address("Ops <ops@example.org>") == "ops@example.org"
    for bad in ("nobody", "a\x00@b"):
        assert azure_mail.NOT_ADDRESS in refusal_of(azure_mail.bare_address, bad).message


def test_an_operation_id_is_a_uuid_or_nothing() -> None:
    assert azure_mail.operation_id_of(None) is None
    assert azure_mail.operation_id_of("0B7A8C1E-5D2F-4B7A-9C3E-1F2A3B4C5D6E") == (
        "0b7a8c1e-5d2f-4b7a-9c3e-1f2a3b4c5d6e"
    )
    assert azure_mail.BAD_ID in refusal_of(azure_mail.operation_id_of, "x").message


def _send_body(**changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "senderAddress": "ops@example.org",
        "content": {"subject": "Hello", "plainText": "Text"},
        "recipients": {"to": [{"address": "a@example.net", "displayName": "Ann"}]},
    }
    body.update(changes)
    return body


def test_a_send_is_read_into_one_email_per_address() -> None:
    body = _send_body(headers={"In-Reply-To": "<1@x>", "references": "<0@x>"})
    parsed = azure_mail.parse(body)
    assert parsed.sender == "ops@example.org"
    assert parsed.to == ["Ann <a@example.net>"]
    assert (parsed.subject, parsed.text) == ("Hello", "Text")
    assert (parsed.in_reply_to, parsed.references) == ("<1@x>", "<0@x>")


def test_a_send_without_a_plain_text_or_a_display_name_is_still_read() -> None:
    body = _send_body(content={"subject": "S"}, recipients={"to": [{"address": "a@x.net"}]})
    parsed = azure_mail.parse(body)
    assert (parsed.text, parsed.to) == ("", ["a@x.net"])
    assert azure_mail.parse(_send_body(userEngagementTrackingDisabled=False)).sender


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (_send_body(attachments=[{"name": "a"}]), "Attachments are not sent"),
        (_send_body(replyTo=[{"address": "a@x.net"}]), "Reply-to addresses"),
        (_send_body(zzz=1), "zzz is not served here"),
        (_send_body(userEngagementTrackingDisabled="yes"), "true or false"),
        (_send_body(headers=["x"]), "headers must be an object"),
        (_send_body(headers={"X-Other": "1"}), "Only the In-Reply-To and References"),
        (_send_body(content=["x"]), "content must be an object"),
        (_send_body(content={"subject": "S", "zz": 1}), "zz is not served here"),
        (_send_body(content={"subject": "S", "html": "<p>x</p>"}), "HTML is not sent"),
        (_send_body(content={"plainText": "x"}), "subject is required"),
        (_send_body(content={"subject": "S", "plainText": 3}), "plainText must be text"),
        (_send_body(recipients=["x"]), "recipients must be an object"),
        (_send_body(recipients={"to": [], }), "at least one address"),
        (_send_body(recipients={"to": "a@x.net"}), "at least one address"),
        (_send_body(recipients={"to": ["a@x.net"]}), "Each recipient must be an object"),
        (_send_body(recipients={"to": [{"address": "a@x.net", "x": 1}]}), "x is not served"),
        (_send_body(recipients={"to": [{"address": "a@x.net"}], "cc": [{"address": "c@x"}]}),
         "Copies (cc and bcc)"),  # fmt: skip
        (_send_body(recipients={"to": [{"address": "a@x.net"}], "zz": []}), "zz is not served"),
        (_send_body(recipients={"to": [{"address": "a@x.net", "displayName": 4}]}),
         "displayName is required"),  # fmt: skip
        (_send_body(senderAddress="nobody"), "not an email address"),
    ],
)  # fmt: skip
def test_a_bad_send_is_refused_with_a_sentence(body: dict[str, Any], message: str) -> None:
    error = refusal_of(azure_mail.parse, body)
    assert error.status == 400
    assert message in error.message


def test_the_headers_and_the_copies_are_refused_or_taken_by_name() -> None:
    body = _send_body(headers={"in-reply-to": "<1@x>"})
    assert azure_mail.parse(body).in_reply_to == "<1@x>"
    empty_copy = _send_body(recipients={"to": [{"address": "a@x.net"}], "cc": []})
    assert azure_mail.parse(empty_copy).to == ["a@x.net"]


def test_a_result_shows_the_status_and_the_error_code_of_a_failed_send() -> None:
    row = azure_mail.CloudMailOperation(id="op", status="Succeeded", error_code=None)
    assert azure_mail.result_body(row) == {"id": "op", "status": "Succeeded"}
    failed = azure_mail.CloudMailOperation(id="op", status="Failed", error_code="SendFailed")
    body = azure_mail.result_body(failed)
    assert body["error"]["code"] == "SendFailed"
    assert body["error"]["message"] == azure_mail.REJECTED


class FakeMailer:
    def __init__(self, fail_on: str | None = None) -> None:
        self.fail_on = fail_on
        self.sent: list[Email] = []

    async def send(self, email: Email) -> None:
        if email.to == self.fail_on:
            raise PlatformError("fake")
        self.sent.append(email)


async def test_each_address_gets_its_email_and_one_failure_fails_the_send() -> None:
    parsed = azure_mail.Parsed("o@x.org", "S", "T", ["a@x.net", "b@x.net"], "<1@x>", None)
    ok = FakeMailer()
    assert await azure_mail._send_all(ok, parsed) is None
    assert [email.to for email in ok.sent] == ["a@x.net", "b@x.net"]
    assert ok.sent[0].in_reply_to == "<1@x>"
    partial = FakeMailer(fail_on="a@x.net")
    assert await azure_mail._send_all(partial, parsed) == azure_mail.REJECTED_CODE
    assert [email.to for email in partial.sent] == ["b@x.net"]


# AI: the errors of the app's own refusals, the deployment route, and the model name


def test_the_app_refusals_are_mapped_to_azure_codes_without_a_made_up_model() -> None:
    assert azure_ai._refused(HTTPException(403, "no")).code == "PermissionDenied"
    assert azure_ai._refused(HTTPException(429, "full")).status == 429
    not_set = azure_ai._refused(HTTPException(404, "off"))
    assert (not_set.code, not_set.message) == ("ServiceUnavailable", azure_ai.NOT_SET)
    unavailable = azure_ai._refused(HTTPException(502, "x"))
    assert (unavailable.status, unavailable.message) == (503, azure_ai.UNAVAILABLE)


def test_the_ai_switch_and_the_deployment_name_are_checked() -> None:
    off = AzureMailaiSettings(cloud_mailai_azure_ai_enabled=False)
    assert refusal_of(azure_ai.switched_on, off).status == 403
    azure_ai.switched_on(AzureMailaiSettings(cloud_mailai_azure_ai_enabled=True))
    mine = Caller("key", None, None, cloud="azure-ai", ai_prefix="gpt")
    azure_ai.check_name(mine, "gpt-4o")
    assert azure_ai.NOT_YOURS in refusal_of(azure_ai.check_name, mine, "claude").message


def test_a_deployment_route_may_repeat_its_name_in_the_body_but_not_another() -> None:
    azure_ai.deployment_body({"model": "gpt-4o"}, "gpt-4o")
    azure_ai.deployment_body({}, "gpt-4o")
    error = refusal_of(azure_ai.deployment_body, {"model": "x"}, "gpt-4o")
    assert azure_ai.MODEL_IN_BODY in error.message


def test_the_instructions_are_text_or_nothing() -> None:
    assert azure_ai._instructions({"instructions": "Short."}) == "Short."
    assert azure_ai._instructions({"instructions": 3}) is None
    assert azure_ai._instructions({}) is None


def test_the_model_of_the_provider_is_its_own_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    class Settings:
        fake_model = "fake-1"

    class Module:
        @staticmethod
        def read() -> Any:
            return Settings()

    class Loaded:
        Settings = Module

    monkeypatch.setattr(model_name, "load", lambda feature, name: Loaded)
    model_name.model_of.cache_clear()
    assert model_name.model_of("fake") == "fake-1"
    model_name.model_of.cache_clear()
