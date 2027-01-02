"""Amazon mail and AI calls over the server's own routes, with a database. The app's mail sender
and AI provider are fakes here, so nothing is sent and no model is called."""

import base64
import json
from collections.abc import AsyncIterator
from typing import Any
from xml.etree import ElementTree

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import func, select

from app.cloud.auth import add_key
from app.cloud.mailai import amazon_ai, amazon_refused
from app.cloud.mailai.settings_amazon import MailaiSettings
from app.cloud.mailai.tables_amazon import CloudAiUse, CloudMailSent
from app.config import Settings
from app.platforms import PlatformError
from app.platforms.ai_text import Reply, Tokens

from .conftest import SECRET, Aws
from .test_mailai_amazon_units import parse_frame

JSON = {"content-type": "application/json"}
FORM = {"content-type": "application/x-www-form-urlencoded"}
SEND = "/v2/email/outbound-emails"
INVOKE_BODY = {"anthropic_version": "bedrock-2023-05-31", "max_tokens": 10}
CONVERSE = "/model/anthropic.claude-x/converse"
CONVERSE_STREAM = "/model/anthropic.claude-x/converse-stream"
MESSAGE = {
    "FromEmailAddress": "ops@example.org",
    "Destination": {"ToAddresses": ["a@example.net"]},
    "Content": {"Simple": {"Subject": {"Data": "S"}, "Body": {"Text": {"Data": "T"}}}},
}
CONVERSE_BODY = {"messages": [{"role": "user", "content": [{"text": "Hi"}]}]}
CONVERSE_DATA = json.dumps(CONVERSE_BODY).encode()


class FakeSender:
    def __init__(self) -> None:
        self.sent: list[Any] = []
        self.fail = False

    async def send(self, email: Any) -> None:
        if self.fail:
            raise PlatformError("fake")
        self.sent.append(email)


class FakeWriter:
    model = "fake-model"

    def __init__(self) -> None:
        self.fail = False
        self.silent = False

    async def answer(self, prompt: Any) -> Reply:
        if self.fail:
            raise PlatformError("fake")
        return Reply("hello", Tokens(1, 2), "end")

    async def stream(self, prompt: Any) -> AsyncIterator[str | Reply]:
        if self.fail:
            raise PlatformError("fake")
        if self.silent:
            return
        yield "he"
        yield "llo"
        yield Reply("hello", Tokens(1, 2), "end")


@pytest.fixture
def cloud_settings(settings: Settings) -> Settings:
    mailai = MailaiSettings(
        cloud_mail_send=True, cloud_mail_a_day=2, cloud_ai=True, cloud_ai_a_day=2
    )
    return settings.model_copy(update={"cloud_secret": SecretStr(SECRET), "mailai": mailai})


@pytest.fixture
async def mail(cloud: FastAPI, aws: Aws, monkeypatch: pytest.MonkeyPatch) -> Aws:
    monkeypatch.setattr(amazon_ai, "model_of", lambda provider: "fake-model")
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session,
            SECRET,
            None,
            None,
            "test-mail",
            "test-mail-secret",
            mail_prefix="ops@",
            ai_prefix="anthropic.",
        )
    cloud.state.email = FakeSender()
    cloud.state.writer = FakeWriter()
    return Aws(aws.http, "test-mail", "test-mail-secret")


async def count(cloud: FastAPI, table: Any) -> int:
    async with cloud.state.sessions.begin() as session:
        return int(await session.scalar(select(func.count()).select_from(table)) or 0)


async def ai_used(cloud: FastAPI) -> int:
    """The requests counted against the key's own daily limit, over all days."""
    async with cloud.state.sessions.begin() as session:
        return int(await session.scalar(select(func.sum(CloudAiUse.used))) or 0)


def error_code(response: httpx.Response) -> str:
    return response.headers.get("x-amzn-errortype", "")


async def test_ses_v2_sends_one_email_and_records_its_id(cloud: FastAPI, mail: Aws) -> None:
    response = await mail.send("POST", SEND, json.dumps(MESSAGE).encode(), JSON, "ses")
    assert response.status_code == 200
    assert response.json()["MessageId"]
    assert len(cloud.state.email.sent) == 1
    assert await count(cloud, CloudMailSent) == 1


async def test_ses_v2_refuses_a_sender_outside_the_key_prefix(mail: Aws) -> None:
    body = {**MESSAGE, "FromEmailAddress": "someone@example.org"}
    response = await mail.send("POST", SEND, json.dumps(body).encode(), JSON, "ses")
    assert response.status_code == 403
    assert error_code(response) == "AccessDeniedException"


async def test_ses_v2_refused_send_is_not_counted(cloud: FastAPI, mail: Aws) -> None:
    cloud.state.email.fail = True
    response = await mail.send("POST", SEND, json.dumps(MESSAGE).encode(), JSON, "ses")
    assert error_code(response) == "MessageRejected"
    assert await count(cloud, CloudMailSent) == 0


async def test_ses_v2_daily_limit_is_enforced(cloud: FastAPI, mail: Aws) -> None:
    for _ in range(2):
        await mail.send("POST", SEND, json.dumps(MESSAGE).encode(), JSON, "ses")
    third = await mail.send("POST", SEND, json.dumps(MESSAGE).encode(), JSON, "ses")
    assert error_code(third) == "LimitExceededException"
    assert len(cloud.state.email.sent) == 2


async def test_ses_v2_mail_off_is_refused(mail: Aws, cloud_settings: Settings) -> None:
    cloud_settings.mailai.cloud_mail_send = False
    response = await mail.send("POST", SEND, json.dumps(MESSAGE).encode(), JSON, "ses")
    assert error_code(response) == "AccountSendingPausedException"


async def test_ses_v2_refuses_bulk_and_copies(mail: Aws) -> None:
    bulk = await mail.send("POST", "/v2/email/outbound-bulk-emails", b"{}", JSON, "ses")
    assert error_code(bulk) == "BadRequestException"
    copies = {**MESSAGE, "Destination": {"ToAddresses": ["a@x.net"], "BccAddresses": ["b@x.net"]}}
    response = await mail.send("POST", SEND, json.dumps(copies).encode(), JSON, "ses")
    assert error_code(response) == "BadRequestException"


async def test_ses_v2_account_reports_the_quota(mail: Aws) -> None:
    await mail.send("POST", SEND, json.dumps(MESSAGE).encode(), JSON, "ses")
    response = await mail.send("GET", "/v2/email/account", b"", {}, "ses")
    quota = response.json()["SendQuota"]
    assert quota["SentLast24Hours"] == 1.0
    assert quota["Max24HourSend"] == 2.0


async def test_ses_v1_send_answers_in_xml(mail: Aws) -> None:
    form = (
        b"Action=SendEmail&Source=ops%40example.org"
        b"&Destination.ToAddresses.member.1=a%40example.net"
        b"&Message.Subject.Data=S&Message.Body.Text.Data=T"
    )
    response = await mail.send("POST", "/", form, FORM, "ses")
    assert response.status_code == 200
    root = ElementTree.fromstring(response.text)
    assert root.find(".//{*}MessageId") is not None


async def test_ses_v1_refuses_raw_email(mail: Aws) -> None:
    response = await mail.send("POST", "/", b"Action=SendRawEmail", FORM, "ses")
    assert "InvalidAction" in response.text


async def test_converse_is_answered_with_the_served_model(
    cloud: FastAPI, mail: Aws, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(amazon_ai, "model_of", lambda provider: "fake-model")
    response = await mail.send("POST", CONVERSE, CONVERSE_DATA, JSON, "bedrock")
    assert response.status_code == 200
    body = response.json()
    assert body["output"]["message"]["content"] == [{"text": "hello"}]
    assert body["stopReason"] == "end_turn"
    assert body["usage"]["totalTokens"] == 3
    assert body["additionalModelResponseFields"]["served_model"] == "fake-model"


async def test_converse_stream_sends_the_events_in_order(mail: Aws) -> None:
    response = await mail.send(
        "POST", CONVERSE_STREAM, json.dumps(CONVERSE_BODY).encode(), JSON, "bedrock"
    )
    events = []
    data = response.content
    while data:
        headers, payload = parse_frame(data[: int.from_bytes(data[:4], "big")])
        events.append((headers[":event-type"], payload))
        data = data[int.from_bytes(data[:4], "big") :]
    kinds = [kind for kind, _ in events]
    assert kinds == [
        "messageStart",
        "contentBlockDelta",
        "contentBlockDelta",
        "contentBlockStop",
        "messageStop",
        "metadata",
    ]


async def test_invoke_stream_chunks_are_base64_json(mail: Aws) -> None:
    body = {
        "anthropic_version": "bedrock-2023-05-31",
        "max_tokens": 10,
        "messages": [{"role": "user", "content": "Hi"}],
    }
    path = "/model/anthropic.claude-x/invoke-with-response-stream"
    response = await mail.send("POST", path, json.dumps(body).encode(), JSON, "bedrock")
    data = response.content
    first_length = int.from_bytes(data[:4], "big")
    _, payload = parse_frame(data[:first_length])
    inner = json.loads(base64.b64decode(json.loads(payload)["bytes"]))
    assert inner["type"] == "message_start"


async def test_converse_refused_when_the_provider_fails(cloud: FastAPI, mail: Aws) -> None:
    cloud.state.writer.fail = True
    response = await mail.send("POST", CONVERSE, CONVERSE_DATA, JSON, "bedrock")
    assert error_code(response) == "ModelErrorException"
    assert await ai_used(cloud) == 0


async def test_converse_daily_limit_is_enforced(mail: Aws) -> None:
    body = json.dumps(CONVERSE_BODY).encode()
    for _ in range(2):
        await mail.send("POST", CONVERSE, body, JSON, "bedrock")
    third = await mail.send("POST", CONVERSE, body, JSON, "bedrock")
    assert error_code(third) == "ServiceQuotaExceededException"


async def test_converse_off_is_refused(mail: Aws, cloud_settings: Settings) -> None:
    cloud_settings.mailai.cloud_ai = False
    response = await mail.send("POST", CONVERSE, CONVERSE_DATA, JSON, "bedrock")
    assert error_code(response) == "AccessDeniedException"


async def test_converse_refuses_sampling_and_tools(mail: Aws) -> None:
    body = {**CONVERSE_BODY, "inferenceConfig": {"temperature": 0}}
    response = await mail.send("POST", CONVERSE, json.dumps(body).encode(), JSON, "bedrock")
    assert error_code(response) == "ValidationException"


async def test_bedrock_count_tokens_is_refused_by_name(mail: Aws) -> None:
    path = "/model/anthropic.claude-x/count-tokens"
    response = await mail.send("POST", path, b"{}", JSON, "bedrock")
    assert error_code(response) == "ValidationException"
    assert "Token counting" in response.json()["message"]


async def test_unknown_paths_are_not_served(mail: Aws) -> None:
    assert (await mail.send("GET", "/v2/email/identities", b"", {}, "ses")).status_code == 400


async def test_invoke_is_answered_in_the_anthropic_shape(mail: Aws) -> None:
    body = {**INVOKE_BODY, "messages": [{"role": "user", "content": "Hi"}]}
    path = "/model/anthropic.claude-x/invoke"
    response = await mail.send("POST", path, json.dumps(body).encode(), JSON, "bedrock")
    assert response.status_code == 200
    answer = response.json()
    assert answer["content"] == [{"type": "text", "text": "hello"}]
    assert answer["model"] == "fake-model"
    assert answer["stop_reason"] == "end_turn"


async def test_converse_stream_that_fails_at_once_is_refused_and_counts_nothing(
    cloud: FastAPI, mail: Aws
) -> None:
    cloud.state.writer.fail = True
    response = await mail.send("POST", CONVERSE_STREAM, CONVERSE_DATA, JSON, "bedrock")
    assert error_code(response) == "ModelErrorException"
    assert await ai_used(cloud) == 0


def _send_body(**changes: Any) -> bytes:
    return json.dumps({**MESSAGE, **changes}).encode()


@pytest.mark.parametrize(
    ("raw", "sentence"),
    [
        (b"not json", "not JSON"),
        (b"[1]", "not a JSON object"),
        (_send_body(Destination=None), "Destination is required."),
        (_send_body(Destination={"ToAddresses": []}), "ToAddresses is required."),
        (
            _send_body(Destination={"ToAddresses": ["a@example.net", "b@example.net"]}),
            amazon_refused.MANY,
        ),
        (_send_body(Content="x"), "Content is required."),
        (
            _send_body(Content={"Simple": MESSAGE["Content"]["Simple"], "Extra": 1}),
            "Content must be Simple content.",
        ),
        (
            _send_body(Content={"Simple": {"Subject": "S", "Body": {"Text": {"Data": "T"}}}}),
            "Subject is required.",
        ),
    ],
)
async def test_ses_v2_refuses_a_body_it_cannot_read(mail: Aws, raw: bytes, sentence: str) -> None:
    response = await mail.send("POST", SEND, raw, JSON, "ses")
    assert response.status_code == 400
    assert sentence in response.json()["message"]


async def test_ses_v1_reports_the_quota_and_the_sending_switch(mail: Aws) -> None:
    quota = await mail.send("POST", "/", b"Action=GetSendQuota", FORM, "ses")
    assert "<Max24HourSend>2.0</Max24HourSend>" in quota.text
    assert "<SentLast24Hours>0.0</SentLast24Hours>" in quota.text
    enabled = await mail.send("POST", "/", b"Action=GetAccountSendingEnabled", FORM, "ses")
    assert "<Enabled>true</Enabled>" in enabled.text


async def test_ses_v1_refuses_an_action_it_does_not_know(mail: Aws) -> None:
    response = await mail.send("POST", "/", b"Action=DeleteEverything", FORM, "ses")
    assert "InvalidAction" in response.text


async def test_ses_v1_refuses_copies_and_several_recipients(mail: Aws) -> None:
    copies = (
        "Action=SendEmail&Source=ops%40example.org"
        "&Destination.ToAddresses.member.1=a%40example.net"
        "&Destination.CcAddresses.member.1=c%40example.net"
        "&Message.Subject.Data=S&Message.Body.Text.Data=T"
    )
    response = await mail.send("POST", "/", copies.encode(), FORM, "ses")
    assert amazon_refused.COPIES in response.text
    many = (
        "Action=SendEmail&Source=ops%40example.org"
        "&Destination.ToAddresses.member.1=a%40example.net"
        "&Destination.ToAddresses.member.2=b%40example.net"
        "&Message.Subject.Data=S&Message.Body.Text.Data=T"
    )
    response = await mail.send("POST", "/", many.encode(), FORM, "ses")
    assert amazon_refused.MANY in response.text


def frames_in(data: bytes) -> list[tuple[dict[str, str], bytes]]:
    """Every event frame of an event stream, with its headers and payload."""
    found = []
    while data:
        size = int.from_bytes(data[:4], "big")
        found.append(parse_frame(data[:size]))
        data = data[size:]
    return found


async def test_converse_stream_with_no_answer_ends_with_an_error_frame(
    cloud: FastAPI, mail: Aws
) -> None:
    cloud.state.writer.silent = True
    response = await mail.send("POST", CONVERSE_STREAM, CONVERSE_DATA, JSON, "bedrock")
    headers, _ = frames_in(response.content)[-1]
    assert headers[":exception-type"] == "modelStreamErrorException"


SES_V1_BASE = (
    "Action=SendEmail&Source=ops%40example.org"
    "&Destination.ToAddresses.member.1=a%40example.net"
    "&Message.Subject.Data=S&Message.Body.Text.Data=T"
)


@pytest.mark.parametrize(
    ("form", "sentence"),
    [
        (
            SES_V1_BASE + "&ReplyToAddresses.member.1=r%40example.net",
            amazon_refused.SES_V1_FIELDS["ReplyToAddresses"],
        ),
        (
            "Action=SendEmail&Source=ops%40example.org&Message.Subject.Data=S"
            "&Message.Body.Text.Data=T",
            "Destination is required.",
        ),
        (
            "Action=SendEmail&Source=ops%40example.org&Destination.ToAddresses="
            "&Message.Subject.Data=S&Message.Body.Text.Data=T",
            "ToAddresses is required.",
        ),
        (
            "Action=SendEmail&Source=ops%40example.org"
            "&Destination.ToAddresses.member.1=a%40example.net",
            "Message is required.",
        ),
        (SES_V1_BASE + "&Message.Body.Html.Data=x", amazon_refused.HTML),
        (
            "Action=SendEmail&Source=ops%40example.org"
            "&Destination.ToAddresses.member.1=a%40example.net&Message.Body.Text.Data=T",
            "Subject is required.",
        ),
        (
            SES_V1_BASE + "&Message.Subject.Charset=ISO-8859-1",
            amazon_refused.CHARSET,
        ),
    ],
)
async def test_ses_v1_refuses_a_send_it_cannot_carry(mail: Aws, form: str, sentence: str) -> None:
    response = await mail.send("POST", "/", form.encode(), FORM, "ses")
    assert sentence in response.text
