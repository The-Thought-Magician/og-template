"""The identity calls answer only while IDENTITY_ENABLED is true, which is the default's off.

The `cloud` fixture turns the switch on (tests/cloud/conftest.py). Here the same server is built
with the switch off, and each cloud's kind of call is refused in its own shape. Nothing is read or
counted while it is off. No network and no database row is needed for a refusal.
"""

import json
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI

from app.cloud import identity
from app.cloud.auth import add_key
from app.cloud.identity import oracle
from app.cloud.server import create_app
from app.config import Settings

from .conftest import SECRET, Aws

COGNITO = "AWSCognitoIdentityProviderService."
JSON = "application/x-amz-json-1.1"


@pytest.fixture
async def switched_off(tables: None, cloud_settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(cloud_settings.model_copy(update={"identity_enabled": False}))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            yield http


def test_the_switch_is_off_by_default(settings: Settings) -> None:
    assert settings.identity_enabled is False


async def test_cognito_is_refused_while_the_switch_is_off(
    switched_off: httpx.AsyncClient,
) -> None:
    headers = {"x-amz-target": COGNITO + "CreateUserPool", "content-type": JSON}
    reply = await switched_off.post("/", content=json.dumps({"PoolName": "p"}), headers=headers)
    assert reply.status_code == 503
    assert "switched off" in reply.text
    assert "IDENTITY_ENABLED" in reply.text


async def test_identity_platform_is_refused_while_the_switch_is_off(
    switched_off: httpx.AsyncClient,
) -> None:
    reply = await switched_off.post("/v1/projects/my-project/accounts", json={})
    assert reply.status_code == 503
    assert "switched off" in reply.text


async def test_oracle_iam_is_refused_while_the_switch_is_off(
    switched_off: httpx.AsyncClient,
) -> None:
    reply = await switched_off.get(oracle.PREFIX + "users")
    assert reply.status_code == 404
    assert "switched off" in reply.text


async def test_cognito_is_answered_while_the_switch_is_on(cloud: FastAPI, aws: Aws) -> None:
    # A key makes a pool only with an identity prefix, and the shared test keys have none.
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session,
            SECRET,
            None,
            None,
            "switch-key",
            "switch-key-secret",
            identity_prefix="switch-",
        )
    caller = Aws(aws.http, "switch-key", "switch-key-secret")
    headers = {"x-amz-target": COGNITO + "CreateUserPool", "content-type": JSON}
    made = await caller.send(
        "POST",
        "/",
        json.dumps({"PoolName": "switch-on"}).encode(),
        headers,
        service="cognito-idp",
    )
    assert made.status_code == 200, made.text
    assert made.json()["UserPool"]["Name"] == "switch-on"


def test_the_refusal_sentence_names_the_switch() -> None:
    assert "IDENTITY_ENABLED=true" in identity.SWITCHED_OFF
