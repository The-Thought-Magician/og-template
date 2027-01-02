"""Secret Manager's operations, called in their handlers. Other services claim the operation
addresses first on this server, so these tests call the handlers with the same key and address."""

import uuid
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth
from app.cloud.call import Call, Refused, Request
from app.cloud.secrets import google_backups as backups
from app.cloud.secrets import google_path as paths
from app.config import Settings
from app.models import CloudSecret

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
PROJECT = "p1"
REGION = "us-east-1"
SCOPE = f"projects/{PROJECT}/locations/{REGION}"
OPS = f"/v1/projects/{PROJECT}/locations/{REGION}/operations"


def seed(session: AsyncSession, secret: str) -> str:
    """An operation kept the way the backup handlers keep one, for the secret of that name."""
    op_id = uuid.uuid4().hex
    body = {"name": f"{SCOPE}/operations/{op_id}", "done": True, "response": {"name": secret}}
    session.add(
        CloudSecret(
            cloud="google",
            scope=f"{SCOPE}/operations",
            name=op_id,
            settings={"operation": body, "secret": secret},
            created_at=NOW,
            updated_at=NOW,
        )
    )
    return op_id


def call_for(
    session: AsyncSession,
    settings: Settings,
    raw_path: str,
    *,
    method: str = "GET",
    query: str = "",
    prefix: str | None = "app-",
) -> tuple[Call, auth.Caller, paths.Route]:
    request = Request(method, raw_path, query, {}, b"", "req")
    call = Call(request=request, session=session, settings=settings, now=NOW)
    caller = auth.Caller(
        key_id="key", queue_prefix=None, group_prefix=None, cloud="google", secret_prefix=prefix
    )
    return call, caller, paths.route(request)


async def test_an_operation_is_read_only_by_a_key_that_may_see_its_secret(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    async with cloud.state.sessions.begin() as session:
        op_id = seed(session, "app-one")
        path = f"{OPS}/{op_id}"
        call, caller, route = call_for(session, cloud_settings, path)
        body = await backups.get_operation(call, caller, route)
        assert body == {
            "name": f"{SCOPE}/operations/{op_id}",
            "done": True,
            "response": {"name": "app-one"},
        }
        call, caller, route = call_for(session, cloud_settings, path, prefix="zz-")
        with pytest.raises(Refused) as hidden:
            await backups.get_operation(call, caller, route)
        assert hidden.value.code == "NOT_FOUND"
        call, caller, route = call_for(session, cloud_settings, f"{OPS}/{'0' * 32}")
        with pytest.raises(Refused) as unknown:
            await backups.get_operation(call, caller, route)
        assert unknown.value.status == 404


async def test_a_done_operation_cannot_be_cancelled(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    async with cloud.state.sessions.begin() as session:
        op_id = seed(session, "app-one")
        path = f"{OPS}/{op_id}:cancel"
        call, caller, route = call_for(session, cloud_settings, path, method="POST")
        with pytest.raises(Refused) as refused:
            await backups.cancel_operation(call, caller, route)
        assert (refused.value.code, refused.value.status) == ("FAILED_PRECONDITION", 400)
        call, caller, route = call_for(session, cloud_settings, path, method="POST", prefix="zz-")
        with pytest.raises(Refused) as hidden:
            await backups.cancel_operation(call, caller, route)
        assert hidden.value.code == "NOT_FOUND"


async def test_operations_are_listed_by_key_in_pages_and_by_filter(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    async with cloud.state.sessions.begin() as session:
        for secret in ["app-a", "app-b", "zz"]:
            seed(session, secret)
        call, caller, route = call_for(
            session, cloud_settings, OPS, query=urlencode({"pageSize": 1})
        )
        first = await backups.list_operations(call, caller, route)
        assert len(first["operations"]) == 1
        token = first["nextPageToken"]
        call, caller, route = call_for(
            session, cloud_settings, OPS, query=urlencode({"pageSize": 1, "pageToken": token})
        )
        second: dict[str, Any] = await backups.list_operations(call, caller, route)
        assert "nextPageToken" not in second
        seen = [op["response"]["name"] for op in first["operations"] + second["operations"]]
        assert sorted(seen) == ["app-a", "app-b"]
        call, caller, route = call_for(
            session, cloud_settings, OPS, query=urlencode({"filter": "name:*"})
        )
        everything = await backups.list_operations(call, caller, route)
        assert len(everything["operations"]) == 2
        call, caller, route = call_for(
            session, cloud_settings, OPS, query=urlencode({"filter": "name:zzz"})
        )
        nothing = await backups.list_operations(call, caller, route)
        assert nothing["operations"] == []
