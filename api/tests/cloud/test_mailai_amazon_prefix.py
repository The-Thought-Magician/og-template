"""Amazon mail and AI calls over the server's own routes, with a database: the AI model-name prefix
of a key, the line-break refusals of mail headers, the sending flag of the account, and two callers
at once on the last unit of a daily limit. The app's mail sender and AI provider are fakes here, so
nothing is sent and no model is called."""

import asyncio
import json
from typing import Any
from xml.etree import ElementTree

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import func, select

from app.cloud.auth import add_key
from app.cloud.mailai import amazon_ai
from app.cloud.mailai.settings_amazon import MailaiSettings
from app.cloud.mailai.tables_amazon import CloudAiUse, CloudMailSent
from app.config import Settings

from .conftest import SECRET, Aws
from .test_mailai_amazon_calls import FakeSender, FakeWriter

JSON = {"content-type": "application/json"}
FORM = {"content-type": "application/x-www-form-urlencoded"}
SEND = "/v2/email/outbound-emails"
ACCOUNT = "/v2/email/account"
SES_NS = "{http://ses.amazonaws.com/doc/2010-12-01/}"
CONVERSE_DATA = json.dumps({"messages": [{"role": "user", "content": [{"text": "Hi"}]}]}).encode()
MESSAGE = {
    "FromEmailAddress": "ops@example.org",
    "Destination": {"ToAddresses": ["a@example.net"]},
    "Content": {"Simple": {"Subject": {"Data": "S"}, "Body": {"Text": {"Data": "T"}}}},
}
V1_FORM = (
    "Action=SendEmail&Source=ops%40example.org"
    "&Destination.ToAddresses.member.1=a%40example.net"
    "&Message.Subject.Data=Hi%0D%0ABcc%3A%20x%40example.net"
    "&Message.Body.Text.Data=T"
)


@pytest.fixture
def cloud_settings(settings: Settings) -> Settings:
    mailai = MailaiSettings(
        cloud_mail_send=True, cloud_mail_a_day=2, cloud_ai=True, cloud_ai_a_day=2
    )
    return settings.model_copy(update={"cloud_secret": SecretStr(SECRET), "mailai": mailai})


@pytest.fixture
async def keyed(cloud: FastAPI, aws: Aws) -> FastAPI:
    """An AI key that may use the anthropic. names and a mail key that sends from ops@, with the
    fakes of the app's mail sender and AI provider wired in."""
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session, SECRET, None, None, "test-ai", "test-ai-secret", ai_prefix="anthropic."
        )
        await add_key(
            session, SECRET, None, None, "test-mail", "test-mail-secret", mail_prefix="ops@"
        )
    cloud.state.email = FakeSender()
    cloud.state.writer = FakeWriter()
    return cloud


@pytest.fixture
def ai_key(keyed: FastAPI, aws: Aws, monkeypatch: pytest.MonkeyPatch) -> Aws:
    monkeypatch.setattr(amazon_ai, "model_of", lambda provider: "fake-model")
    return Aws(aws.http, "test-ai", "test-ai-secret")


@pytest.fixture
def mail_key(keyed: FastAPI, aws: Aws) -> Aws:
    return Aws(aws.http, "test-mail", "test-mail-secret")


async def count(cloud: FastAPI, table: Any) -> int:
    async with cloud.state.sessions.begin() as session:
        return int(await session.scalar(select(func.count()).select_from(table)) or 0)


async def ai_used(cloud: FastAPI) -> int:
    async with cloud.state.sessions.begin() as session:
        total = await session.scalar(select(func.sum(CloudAiUse.used)))
    return int(total or 0)


async def converse(aws: Aws, model: str) -> httpx.Response:
    return await aws.send("POST", f"/model/{model}/converse", CONVERSE_DATA, JSON, "bedrock")


def error_code(response: httpx.Response) -> str:
    return response.headers.get("x-amzn-errortype", "")


async def test_a_model_name_with_the_key_prefix_is_answered_and_counted(
    cloud: FastAPI, ai_key: Aws
) -> None:
    response = await converse(ai_key, "anthropic.claude-x")
    assert response.status_code == 200
    assert response.json()["output"]["message"]["content"][0]["text"] == "hello"
    assert await ai_used(cloud) == 1


async def test_a_model_name_outside_the_key_prefix_is_refused_and_not_counted(
    cloud: FastAPI, ai_key: Aws
) -> None:
    response = await converse(ai_key, "meta.llama-x")
    assert response.status_code == 403
    assert error_code(response) == "AccessDeniedException"
    assert await ai_used(cloud) == 0


async def test_a_key_without_an_ai_prefix_is_refused_for_every_model(
    cloud: FastAPI, keyed: FastAPI, aws: Aws, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(amazon_ai, "model_of", lambda provider: "fake-model")
    response = await converse(aws, "anthropic.claude-x")
    assert response.status_code == 403
    assert error_code(response) == "AccessDeniedException"
    assert await ai_used(cloud) == 0


async def test_a_model_name_the_provider_does_not_set_is_refused(
    cloud: FastAPI, ai_key: Aws, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(amazon_ai, "model_of", lambda provider: "")
    response = await converse(ai_key, "anthropic.claude-x")
    assert response.status_code == 500
    assert error_code(response) == "InternalServerException"
    assert await ai_used(cloud) == 0


async def test_two_answers_at_once_share_the_last_unit_of_the_daily_limit(
    cloud: FastAPI, ai_key: Aws
) -> None:
    # The limit is 2 a day. Three calls at once: exactly two are answered, the third is refused.
    answers = await asyncio.gather(*(converse(ai_key, "anthropic.claude-x") for _ in range(3)))
    assert sorted(response.status_code for response in answers) == [200, 200, 400]
    refused = next(response for response in answers if response.status_code == 400)
    assert error_code(refused) == "ServiceQuotaExceededException"
    assert await ai_used(cloud) == 2


async def test_two_emails_at_once_share_the_last_unit_of_the_quota(
    cloud: FastAPI, keyed: FastAPI, mail_key: Aws
) -> None:
    # The quota is 2 emails a day. Three sends at once: exactly two are sent.
    body = json.dumps(MESSAGE).encode()
    answers = await asyncio.gather(
        *(mail_key.send("POST", SEND, body, JSON, "ses") for _ in range(3))
    )
    assert sorted(response.status_code for response in answers) == [200, 200, 400]
    assert len(keyed.state.email.sent) == 2
    assert await count(cloud, CloudMailSent) == 2


async def test_a_subject_with_a_line_break_is_refused_and_nothing_is_sent(
    cloud: FastAPI, keyed: FastAPI, mail_key: Aws
) -> None:
    message = json.loads(json.dumps(MESSAGE))
    message["Content"]["Simple"]["Subject"]["Data"] = "Hi\r\nBcc: x@example.net"
    response = await mail_key.send("POST", SEND, json.dumps(message).encode(), JSON, "ses")
    assert response.status_code == 400
    assert error_code(response) == "BadRequestException"
    assert keyed.state.email.sent == []
    assert await count(cloud, CloudMailSent) == 0


async def test_a_sender_with_a_line_break_is_refused_and_nothing_is_sent(
    cloud: FastAPI, keyed: FastAPI, mail_key: Aws
) -> None:
    message = {**MESSAGE, "FromEmailAddress": "ops@example.org\r\nBcc: x@example.net"}
    response = await mail_key.send("POST", SEND, json.dumps(message).encode(), JSON, "ses")
    assert response.status_code == 400
    assert keyed.state.email.sent == []
    assert await count(cloud, CloudMailSent) == 0


async def test_the_v1_subject_with_a_line_break_is_refused(
    cloud: FastAPI, keyed: FastAPI, mail_key: Aws
) -> None:
    response = await mail_key.send("POST", "/", V1_FORM.encode(), FORM, "ses")
    assert response.status_code == 400
    root = ElementTree.fromstring(response.content)
    code = root.find(f"{SES_NS}Error/{SES_NS}Code")
    assert code is not None and code.text == "InvalidParameterValue"
    assert keyed.state.email.sent == []
    assert await count(cloud, CloudMailSent) == 0


async def test_the_account_says_sending_is_off_without_a_mail_sender(
    keyed: FastAPI, aws: Aws
) -> None:
    keyed.state.email = None
    response = await aws.send("GET", ACCOUNT, b"", {}, "ses")
    assert response.status_code == 200
    assert response.json()["SendingEnabled"] is False
