"""The body checks of the Graph writes: a body that is not JSON, or JSON that is not an object, is
refused with a 400 that names the problem, and a flag that is not true or false is refused too."""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.config import Settings

from . import identity_azure_support as shared
from .identity_azure_support import app_token, graph, make_app, settings_on

session = shared.session  # the database session of the helpers, as a fixture


async def _token(session: AsyncSession, settings: Settings) -> str:
    app = await make_app(session, settings)
    return app_token(settings, app["id"], app["appId"])


async def test_a_body_that_is_not_json_is_refused_with_400(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    with pytest.raises(Refused) as refused:
        await graph(session, settings, "POST", "/v1.0/groups", raw=b"{not json", token=token)
    assert refused.value.status == 400
    assert refused.value.message == "The body is not valid JSON."


async def test_a_body_that_is_json_but_not_an_object_is_refused_with_400(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    with pytest.raises(Refused) as refused:
        await graph(session, settings, "POST", "/v1.0/groups", raw=b"[1, 2]", token=token)
    assert refused.value.status == 400
    assert refused.value.message == "The body must be a JSON object."


async def test_a_flag_that_is_not_true_or_false_is_refused_with_400(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    body = {"displayName": "Team", "mailEnabled": "yes"}
    with pytest.raises(Refused) as refused:
        await graph(session, settings, "POST", "/v1.0/groups", body=body, token=token)
    assert refused.value.status == 400
    assert refused.value.message == "mailEnabled must be true or false."
