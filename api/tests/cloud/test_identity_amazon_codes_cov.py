"""The codes of a password reset over the server: a code is mailed only when mail is on and a sender
is set up, an old or expired code is refused, five wrong tries use a code up, and a code that is
taken by another call while this one checks it is refused too."""

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.identity import amazon_codes as codes
from app.cloud.identity.tables_amazon import CognitoCode

from .conftest import Aws
from .test_identity_amazon_api import PASSWORD, admin, aws, pool_and_client, user_call  # noqa: F401
from .test_identity_amazon_users_cov import (  # noqa: F401
    FakeMail,
    mail_on,
    mailer,
    make_user,
)

EMAIL = "ana@example.test"


async def user_with_email(aws: Aws, pool_id: str, name: str = "ana") -> None:
    attrs = [{"Name": "email", "Value": EMAIL}]
    made = await make_user(aws, pool_id, name, UserAttributes=attrs)
    assert made.status_code == 200, made.text
    await admin(
        aws,
        "AdminSetUserPassword",
        {"UserPoolId": pool_id, "Username": name, "Password": PASSWORD, "Permanent": True},
    )


async def ask_for_reset(aws: Aws, client_id: str) -> httpx.Response:
    return await user_call(aws, "ForgotPassword", {"ClientId": client_id, "Username": "ana"})


async def confirm_reset(aws: Aws, client_id: str, code: str) -> httpx.Response:
    body: dict[str, Any] = {
        "ClientId": client_id,
        "Username": "ana",
        "ConfirmationCode": code,
        "Password": "Fresh-horse-2!",
    }
    return await user_call(aws, "ConfirmForgotPassword", body)


def refusal_of(out: httpx.Response, status: int, code: str) -> None:
    assert out.status_code == status, out.text
    assert out.json()["__type"] == code


async def test_reset_code_is_refused_while_mail_is_on_but_no_sender_is_set_up(
    aws: Aws, mail_on: None
) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await user_with_email(aws, pool_id)
    out = await ask_for_reset(aws, client_id)
    refusal_of(out, 400, "CodeDeliveryFailureException")
    assert out.json()["message"] == (
        "Codes cannot be sent on this machine: the mail sender is not set up."
    )


async def test_reset_code_is_mailed_and_resets_the_password(aws: Aws, mailer: FakeMail) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await user_with_email(aws, pool_id)
    sent = await ask_for_reset(aws, client_id)
    assert sent.status_code == 200, sent.text
    assert sent.json()["CodeDeliveryDetails"]["Destination"] == "a***@e***"
    done = await confirm_reset(aws, client_id, mailer.code())
    assert done.status_code == 200, done.text
    signed_in = await user_call(
        aws,
        "InitiateAuth",
        {
            "ClientId": client_id,
            "AuthFlow": "USER_PASSWORD_AUTH",
            "AuthParameters": {"USERNAME": "ana", "PASSWORD": "Fresh-horse-2!"},
        },
    )
    assert signed_in.status_code == 200, signed_in.text


async def test_code_asked_for_with_no_code_on_file_is_refused_as_a_mismatch(
    aws: Aws, mailer: FakeMail
) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await user_with_email(aws, pool_id)
    refusal_of(await confirm_reset(aws, client_id, "123456"), 400, "CodeMismatchException")


async def test_expired_code_is_refused_by_name(aws: Aws, mailer: FakeMail, cloud: FastAPI) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await user_with_email(aws, pool_id)
    await ask_for_reset(aws, client_id)
    code = mailer.code()
    long_ago = datetime(2001, 1, 1, tzinfo=UTC)
    async with cloud.state.sessions.begin() as session:
        await session.execute(update(CognitoCode).values(expires_at=long_ago))
    refusal_of(await confirm_reset(aws, client_id, code), 400, "ExpiredCodeException")


async def test_five_wrong_codes_use_the_code_up(aws: Aws, mailer: FakeMail) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await user_with_email(aws, pool_id)
    await ask_for_reset(aws, client_id)
    right = mailer.code()
    wrong = "000000" if right != "000000" else "111111"
    for _ in range(5):
        refusal_of(await confirm_reset(aws, client_id, wrong), 400, "CodeMismatchException")
    used_up = await confirm_reset(aws, client_id, right)
    refusal_of(used_up, 400, "TooManyFailedAttemptsException")
    assert used_up.json()["message"] == "Too many failed attempts. Ask for a new code."


async def test_code_taken_by_another_call_while_this_one_checks_it_is_refused(
    aws: Aws,
    mailer: FakeMail,
    cloud: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool_id, client_id = await pool_and_client(aws)
    await user_with_email(aws, pool_id)
    await ask_for_reset(aws, client_id)
    code = mailer.code()
    read_row = codes._latest

    async def taken_in_between(
        session: AsyncSession, pool: str, sub: str, purpose: str
    ) -> CognitoCode | None:
        # Another call reads the same code and uses it, and commits, before this one's update.
        row = await read_row(session, pool, sub, purpose)
        assert row is not None
        async with cloud.state.sessions.begin() as other:
            await other.execute(
                update(CognitoCode).where(CognitoCode.id == row.id).values(used=True)
            )
        return row

    monkeypatch.setattr(codes, "_latest", taken_in_between)
    refusal_of(await confirm_reset(aws, client_id, code), 400, "CodeMismatchException")
