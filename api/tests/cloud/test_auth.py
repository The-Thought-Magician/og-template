from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.cloud.auth import Caller, add_key
from app.cloud.server import create_app
from app.config import Settings
from app.models import CloudKey

from .conftest import Aws, arn, refusal

LIST = {"content-type": "application/x-amz-json-1.0", "x-amz-target": "AmazonSQS.ListQueues"}


async def answer(aws: Aws, body: bytes = b"{}", **sign: object) -> tuple[int, str]:
    response = await aws.send("POST", "/", body, LIST, "sqs", **sign)  # pyright: ignore[reportArgumentType]
    return response.status_code, response.json().get("__type", "").rpartition("#")[2]


async def test_a_signed_request_is_answered(aws: Aws) -> None:
    assert await answer(aws) == (200, "")


async def test_wrong_secret_unknown_key_old_date_and_other_region_are_refused(aws: Aws) -> None:
    wrong = Aws(aws.http, "test-key", "not-the-secret")
    assert await answer(wrong) == (403, "SignatureDoesNotMatch")
    assert await answer(Aws(aws.http, "test-unknown", "x")) == (403, "InvalidClientTokenId")
    old = datetime.now(UTC) - timedelta(minutes=16)
    assert await answer(aws, when=old) == (403, "SignatureDoesNotMatch")
    assert await answer(aws, region="eu-west-1") == (403, "SignatureDoesNotMatch")


async def test_a_changed_body_and_broken_headers_are_refused(aws: Aws) -> None:
    good = await aws.send("POST", "/", b"{}", LIST, "sqs")
    headers = dict(good.request.headers)

    async def post(body: bytes = b"{}", **changed: str | None) -> tuple[int, str]:
        sent = {k: v for k, v in headers.items() if k != "content-length"}
        for name, value in changed.items():
            name = name.replace("_", "-")
            if value is None:
                del sent[name]
            else:
                sent[name] = value
        response = await aws.http.post("/", content=body, headers=sent)
        return response.status_code, response.json()["__type"].rpartition("#")[2]

    mismatch = (403, "SignatureDoesNotMatch")
    assert await post(b'{"QueueNamePrefix": "x"}') == mismatch
    assert await post(authorization=None) == (403, "MissingAuthenticationToken")
    assert await post(authorization="Basic abc") == mismatch
    signed = headers["authorization"]
    assert await post(authorization=signed.replace("host;", "")) == mismatch
    assert await post(x_amz_date="yesterday") == mismatch
    # The operation is part of what is signed, and an unsigned addition is refused.
    assert await post(x_amz_target="AmazonSQS.PurgeQueue") == mismatch
    assert await post(x_amz_extra="1") == mismatch
    # A header that was signed is gone.
    assert await post(content_type=None) == mismatch


async def test_scheduler_refusals_use_its_own_codes(aws: Aws) -> None:
    wrong = Aws(aws.http, "test-key", "not-the-secret")
    assert await refusal(wrong.scheduler("GET", "/schedules")) == "InvalidSignatureException"
    unknown = Aws(aws.http, "test-unknown", "x")
    assert await refusal(unknown.scheduler("GET", "/schedules")) == "UnrecognizedClientException"


async def test_a_key_made_with_another_server_secret_is_refused(cloud: FastAPI, aws: Aws) -> None:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, "another-secret", "", "", "test-other", "test-other-secret")
    other = Aws(aws.http, "test-other", "test-other-secret")
    assert await answer(other) == (403, "InvalidClientTokenId")


async def test_a_secret_is_stored_encrypted_and_made_when_not_given(cloud: FastAPI) -> None:
    async with cloud.state.sessions.begin() as session:
        key_id, secret = await add_key(session, "test-secret", "a", None)
        await session.flush()
        stored = await session.scalar(select(CloudKey.secret).where(CloudKey.id == key_id))
    assert key_id.startswith("AKIA") and len(secret) == 40
    assert stored is not None and secret.encode() not in stored


def test_the_server_needs_a_secret(settings: Settings) -> None:
    with pytest.raises(ValueError, match="CLOUD_SECRET"):
        create_app(settings)


def test_no_prefix_means_nothing() -> None:
    caller = Caller("test-key", None, "")
    assert not caller.may_use_queue("a") and caller.may_use_group("a")


async def test_a_limited_key_stays_inside_its_prefix(aws: Aws, limited: Aws, nothing: Aws) -> None:
    mine = await limited.queue("app-jobs")
    other = await aws.queue("other")
    await aws.queue("other-dead")
    assert (await limited.sqs("ListQueues"))["QueueUrls"] == [mine]
    assert await nothing.sqs("ListQueues") == {}
    assert await refusal(limited.sqs("SendMessage", QueueUrl=other, MessageBody="x")) == (
        "AccessDenied"
    )
    assert await refusal(limited.queue("other-new")) == "AccessDenied"
    assert await refusal(limited.sqs("GetQueueUrl", QueueName="other")) == "AccessDenied"
    # A dead letter queue or a destination outside the prefix is no way around it.
    policy = f'{{"deadLetterTargetArn": "{arn("other-dead")}", "maxReceiveCount": 1}}'
    set_policy = limited.sqs(
        "SetQueueAttributes", QueueUrl=mine, Attributes={"RedrivePolicy": policy}
    )
    assert await refusal(set_policy) == "AccessDenied"
    await aws.queue("app-dead")
    own = f'{{"deadLetterTargetArn": "{arn("app-dead")}", "maxReceiveCount": 1}}'
    await aws.sqs("SetQueueAttributes", QueueUrl=other, Attributes={"RedrivePolicy": own})
    dead = await limited.sqs("GetQueueUrl", QueueName="app-dead")
    sources = await limited.sqs("ListDeadLetterSourceQueues", QueueUrl=dead["QueueUrl"])
    assert sources == {"queueUrls": []}
    move = limited.sqs("StartMessageMoveTask", SourceArn=arn("app-dead"))
    assert await refusal(move) == "AccessDenied"
    to_other = limited.sqs(
        "StartMessageMoveTask", SourceArn=arn("app-dead"), DestinationArn=arn("other")
    )
    assert await refusal(to_other) == "AccessDenied"
