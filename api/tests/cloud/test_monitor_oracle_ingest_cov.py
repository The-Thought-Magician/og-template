"""Oracle's PutLogs on the database: a batch that names the wrong field is refused with that field
named, a disabled log and a log the key may not use take no entries, and a batch's subject is kept
as a field of each entry that a search can read. The handler is called directly, with a key that may
use every name or only the names of one prefix. No cloud is called, and the background loop is not
started."""

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI

from app import config
from app.cloud.auth import Caller
from app.cloud.call import Call, Request
from app.cloud.monitor import oracle_ingest, oracle_logs, oracle_search
from app.cloud.monitor.common import Problem
from app.cloud.topics.oracle_shape import Req

from .topics_oracle_support import oracle_app  # noqa: F401 (the fixture is used by name)

TENANCY = "ocid1.tenancy.oc1..aaa"
COMP = "ocid1.compartment.oc1..comp"
NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
ENTRY = "6f3c1c0e-3f7e-4b7e-9d2a-1f0e9a6b2c11"
GOOD = {
    "entries": [{"data": "ERROR disk full", "id": ENTRY}],
    "source": "host1",
    "type": "app.logs",
    "defaultlogentrytime": "2027-01-01T11:59:00Z",
}


class EveryName(Caller):
    """A key that may use every name, as a key made with an empty monitor prefix may."""

    def __init__(self) -> None:
        super().__init__(f"{TENANCY}/user/fingerprint", "", "", "oracle", monitor_prefix="")


class OnlyAppNames(Caller):
    """A key that may use only the names that start with `app-`."""

    def __init__(self) -> None:
        super().__init__(
            f"{TENANCY}/user/fingerprint", "app-", "app-", "oracle", monitor_prefix="app-"
        )


def req_of(
    session: Any,
    settings: config.Settings,
    caller: Caller,
    *,
    args: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
) -> Req:
    request = Request(
        method="POST", raw_path="/x", query="", headers={}, body=b"", request_id="test"
    )
    call = Call(request, session, settings, NOW)
    return Req(call, caller, args or {}, {}, body or {})


async def make_log(app: FastAPI, settings: config.Settings, *, enabled: bool = True) -> str:
    """A log group named `app`, and a log named `web` in it: the log's ocid is returned."""
    async with app.state.sessions.begin() as session:
        group = await oracle_logs.create_group(
            req_of(
                session,
                settings,
                EveryName(),
                body={"compartmentId": COMP, "displayName": "app"},
            )
        )
    async with app.state.sessions.begin() as session:
        log = await oracle_logs.create_log(
            req_of(
                session,
                settings,
                EveryName(),
                args={"logGroupId": group["id"]},
                body={"displayName": "web", "logType": "CUSTOM", "isEnabled": enabled},
            )
        )
    return str(log["id"])


def push_body(*batches: Any) -> dict[str, Any]:
    return {"specversion": "1.0", "logEntryBatches": list(batches)}


REFUSED = [
    ([], "logEntryBatches needs at least one batch."),
    ([GOOD | {"source": None}], "source is required."),
    ([GOOD | {"type": 5}], "type must be a string."),
    ([GOOD | {"entries": ["x"]}], "Each entry must be a JSON object."),
    ([GOOD | {"entries": [{"id": ENTRY}]}], "data is required."),
    ([GOOD | {"entries": []}], "A batch needs at least one entry."),
    ([GOOD | {"defaultlogentrytime": None}], "defaultlogentrytime must be an RFC 3339 time."),
    (["x"], "Each log entry batch must be a JSON object."),
]


@pytest.mark.parametrize(("batches", "message"), REFUSED)
async def test_a_batch_is_refused_with_the_field_that_is_wrong(
    oracle_app: FastAPI,
    cloud_settings: config.Settings,
    batches: list[Any],
    message: str,
) -> None:
    log_id = await make_log(oracle_app, cloud_settings)
    async with oracle_app.state.sessions.begin() as session:
        with pytest.raises(Problem) as refused:
            await oracle_ingest.put_logs(
                req_of(
                    session,
                    cloud_settings,
                    EveryName(),
                    args={"logId": log_id},
                    body=push_body(*batches),
                )
            )
    assert refused.value.kind == "invalid"
    assert refused.value.message == message


async def test_a_disabled_log_takes_no_entries(
    oracle_app: FastAPI, cloud_settings: config.Settings
) -> None:
    log_id = await make_log(oracle_app, cloud_settings, enabled=False)
    async with oracle_app.state.sessions.begin() as session:
        with pytest.raises(Problem) as refused:
            await oracle_ingest.put_logs(
                req_of(
                    session,
                    cloud_settings,
                    EveryName(),
                    args={"logId": log_id},
                    body=push_body(GOOD),
                )
            )
    assert refused.value.message == "The log is not enabled, so it takes no entries."


async def test_a_key_that_may_not_use_the_log_is_denied(
    oracle_app: FastAPI, cloud_settings: config.Settings
) -> None:
    log_id = await make_log(oracle_app, cloud_settings)
    async with oracle_app.state.sessions.begin() as session:
        with pytest.raises(Problem) as refused:
            await oracle_ingest.put_logs(
                req_of(
                    session,
                    cloud_settings,
                    OnlyAppNames(),
                    args={"logId": log_id},
                    body=push_body(GOOD),
                )
            )
    assert refused.value.kind == "denied"


async def test_a_batch_subject_is_kept_as_a_field_of_each_entry(
    oracle_app: FastAPI, cloud_settings: config.Settings
) -> None:
    log_id = await make_log(oracle_app, cloud_settings)
    with_subject = GOOD | {"subject": "billing"}
    async with oracle_app.state.sessions.begin() as session:
        await oracle_ingest.put_logs(
            req_of(
                session,
                cloud_settings,
                EveryName(),
                args={"logId": log_id},
                body=push_body(with_subject),
            )
        )
    search = {
        "timeStart": "2027-01-01T11:00:00Z",
        "timeEnd": "2027-01-01T12:00:00Z",
        "searchQuery": f"search \"{COMP}/app\" | where logContent = '*'",
        "isReturnFieldInfo": True,
    }
    async with oracle_app.state.sessions.begin() as session:
        reply = await oracle_search.search_logs(
            req_of(session, cloud_settings, EveryName(), body=search)
        )
    assert [item["data"]["subject"] for item in reply.body["results"]] == ["billing"]
    assert {"fieldName": "subject", "fieldType": "STRING"} in reply.body["fields"]
