"""Amazon AI calls of a key with an app user (`--ai-user EMAIL`). Each request is counted in that
user's daily limits, as the other clouds count theirs, and not in the key's own count. Over the
server's own routes, with a database and a fake provider; no model is called."""

import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import func, select

from app.cloud.auth import add_key
from app.cloud.mailai import amazon_ai
from app.cloud.mailai.settings_amazon import MailaiSettings
from app.cloud.mailai.tables_amazon import CloudAiUse
from app.config import Settings
from app.models import AiPersonRequests, User

from .conftest import SECRET, Aws
from .test_mailai_amazon_calls import CONVERSE, CONVERSE_DATA, JSON, FakeWriter, count, error_code


@pytest.fixture
def cloud_settings(settings: Settings) -> Settings:
    mailai = MailaiSettings(
        cloud_mail_send=True, cloud_mail_a_day=2, cloud_ai=True, cloud_ai_a_day=2
    )
    return settings.model_copy(update={"cloud_secret": SecretStr(SECRET), "mailai": mailai})


@pytest.fixture
async def user_key(cloud: FastAPI, aws: Aws, monkeypatch: pytest.MonkeyPatch) -> Aws:
    monkeypatch.setattr(amazon_ai, "model_of", lambda provider: "fake-model")
    async with cloud.state.sessions.begin() as session:
        user = User(email="ops-user@example.org", name="Ops")
        session.add(user)
        await session.flush()
        await add_key(
            session,
            SECRET,
            None,
            None,
            "test-user",
            "test-user-secret",
            ai_prefix="anthropic.",
            ai_user_id=user.id,
        )
    cloud.state.writer = FakeWriter()
    return Aws(aws.http, "test-user", "test-user-secret")


async def person_count(cloud: FastAPI) -> int:
    async with cloud.state.sessions.begin() as session:
        return int(await session.scalar(select(func.sum(AiPersonRequests.used))) or 0)


async def test_a_request_is_counted_in_the_users_own_limit(cloud: FastAPI, user_key: Aws) -> None:
    response = await user_key.send("POST", CONVERSE, CONVERSE_DATA, JSON, "bedrock")
    assert response.status_code == 200
    assert await person_count(cloud) == 1
    assert await count(cloud, CloudAiUse) == 0


async def test_a_provider_failure_counts_nothing(cloud: FastAPI, user_key: Aws) -> None:
    cloud.state.writer.fail = True
    response = await user_key.send("POST", CONVERSE, CONVERSE_DATA, JSON, "bedrock")
    assert error_code(response) == "ModelErrorException"
    assert await person_count(cloud) == 0
    assert await count(cloud, CloudAiUse) == 0
