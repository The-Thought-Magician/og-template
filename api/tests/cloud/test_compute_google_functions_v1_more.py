"""Cloud Functions 1st gen, with the database: an upload URL for a 1st gen function is refused with
its sentence, and
a trigger that is not an object is refused rather than crashing. The upload call runs through its
own door."""

from datetime import UTC, datetime

import pytest
from fastapi import FastAPI

from app.cloud.call import Call, Refused, Request
from app.cloud.compute import google_functions_v1 as gen1
from app.cloud.compute.settings_google_functions import GoogleFunctionsSettings
from app.config import Settings


@pytest.fixture
def functions_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_FUNCTIONS_ENABLED", "true")


async def test_a_first_gen_upload_url_is_refused_with_its_sentence(
    cloud: FastAPI, cloud_settings: Settings, functions_on: None
) -> None:
    request = Request(
        method="POST",
        raw_path="/v1/projects/p/locations/l/functions:generateUploadUrl",
        query="",
        headers={},
        body=b"",
        request_id="r1",
    )
    async with cloud.state.sessions.begin() as session:
        call = Call(request, session, cloud_settings, datetime.now(UTC), cloud.state.sessions, None)
        with pytest.raises(Refused) as refused:
            await gen1.generate_upload(call, "fn-", "p", "l", {"environment": "GEN_1"})
    assert "1st gen" in refused.value.message


def test_an_https_trigger_that_is_not_an_object_is_refused() -> None:
    with pytest.raises(Refused):
        gen1.checked({"httpsTrigger": "yes"}, GoogleFunctionsSettings(), full=False)


def test_an_https_trigger_object_is_kept() -> None:
    kept = gen1.checked(
        {"httpsTrigger": {"securityLevel": "SECURE_ALWAYS"}}, GoogleFunctionsSettings(), full=False
    )
    assert kept == {"httpsTrigger": {"securityLevel": "SECURE_ALWAYS"}}
