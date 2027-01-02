"""Cloud Functions 1st gen: the timeout and memory rules, the refusals of fields, and the source
token. No database."""

from datetime import UTC, datetime

import pytest

from app.cloud.call import Refused
from app.cloud.compute import google_functions_v1 as gen1
from app.cloud.compute.settings_google_functions import GoogleFunctionsSettings
from app.cloud.compute.tables_google_gen1 import GoogleGen1Function


def fn() -> GoogleFunctionsSettings:
    return GoogleFunctionsSettings(google_functions_runtimes={"python312": "python:3.12-slim"})


def body(**extra: object) -> dict:
    base = {
        "runtime": "python312",
        "entryPoint": "main",
        "httpsTrigger": {"securityLevel": "SECURE_ALWAYS"},
        "sourceUploadUrl": "https://example.test/google/functions/uploads/" + "a" * 32,
    }
    return {**base, **extra}


def test_timeout_is_seconds_up_to_the_gen1_limit() -> None:
    gen1._seconds("60s")
    gen1._seconds(None)
    for bad in ("0s", "541s", "60", 60):
        with pytest.raises(Refused):
            gen1._seconds(bad)


def test_a_full_body_is_kept_as_sent() -> None:
    kept = gen1.checked(body(availableMemoryMb=256, timeout="60s", maxInstances=3), fn(), full=True)
    assert kept["availableMemoryMb"] == 256
    assert kept["timeout"] == "60s"


def pubsub(**edits: object) -> dict:
    trigger = {
        "eventType": "google.pubsub.topic.publish",
        "resource": "projects/p1/topics/topic-one",
        **edits,
    }
    return {k: v for k, v in body().items() if k != "httpsTrigger"} | {"eventTrigger": trigger}


def test_a_pubsub_topic_trigger_is_kept() -> None:
    kept = gen1.checked(pubsub(), fn(), full=True)
    assert kept["eventTrigger"]["resource"] == "projects/p1/topics/topic-one"


def test_a_storage_or_other_event_is_refused_with_a_sentence() -> None:
    with pytest.raises(Refused) as refused:
        gen1.checked(pubsub(eventType="google.storage.object.finalize"), fn(), full=True)
    assert refused.value.code == "UNIMPLEMENTED"


@pytest.mark.parametrize(
    "resource", ["t1", "projects/p1/topics/", "projects//topics/t1", "projects/p1/subs/t1"]
)
def test_a_resource_that_is_not_a_topic_is_refused(resource: str) -> None:
    with pytest.raises(Refused) as refused:
        gen1.checked(pubsub(resource=resource), fn(), full=True)
    assert refused.value.code == "INVALID_ARGUMENT"


def test_another_service_is_refused() -> None:
    with pytest.raises(Refused) as refused:
        gen1.checked(pubsub(service="storage.googleapis.com"), fn(), full=True)
    assert refused.value.code == "INVALID_ARGUMENT"


def test_a_retry_of_a_failed_event_is_refused_with_a_sentence() -> None:
    with pytest.raises(Refused) as refused:
        gen1.checked(pubsub(failurePolicy={"retry": {}}), fn(), full=True)
    assert refused.value.code == "UNIMPLEMENTED"


def test_a_failure_policy_that_is_not_an_object_is_refused() -> None:
    with pytest.raises(Refused) as refused:
        gen1.checked(pubsub(failurePolicy="retry"), fn(), full=True)
    assert refused.value.code == "INVALID_ARGUMENT"


def test_a_trigger_that_is_not_an_object_is_refused() -> None:
    with pytest.raises(Refused) as refused:
        gen1.checked(body(eventTrigger="topic"), fn(), full=True)
    assert refused.value.code == "INVALID_ARGUMENT"


def test_a_function_with_both_triggers_is_refused_in_every_mode() -> None:
    both = body(
        eventTrigger={
            "eventType": "google.pubsub.topic.publish",
            "resource": "projects/p1/topics/topic-one",
        }
    )
    for full in (True, False):
        with pytest.raises(Refused) as refused:
            gen1.checked(both, fn(), full=full)
        assert refused.value.code == "INVALID_ARGUMENT"


def test_a_function_with_no_trigger_is_refused() -> None:
    no_trigger = {k: v for k, v in body().items() if k != "httpsTrigger"}
    with pytest.raises(Refused) as refused:
        gen1.checked(no_trigger, fn(), full=True)
    assert refused.value.code == "INVALID_ARGUMENT"


def test_the_url_of_an_http_function_is_given_only_with_a_host() -> None:
    row = GoogleGen1Function(
        function_id="fn-one",
        state="ACTIVE",
        body={"httpsTrigger": {}},
        update_time=datetime.now(UTC),
    )
    assert "url" not in gen1.function_json(row, "p1", "r1")["httpsTrigger"]
    url = gen1.function_json(row, "p1", "r1", "host.test")["httpsTrigger"]["url"]
    assert url == "https://host.test/google/functions/gen1/p1/r1/fn-one"


def test_an_unknown_field_is_refused_not_dropped() -> None:
    with pytest.raises(Refused) as refused:
        gen1.checked(body(surprise=1), fn(), full=True)
    assert refused.value.code == "UNIMPLEMENTED"


def test_memory_must_be_a_gen1_size() -> None:
    with pytest.raises(Refused):
        gen1.checked(body(availableMemoryMb=300), fn(), full=True)


def test_a_runtime_not_on_this_server_is_refused() -> None:
    with pytest.raises(Refused):
        gen1.checked(body(runtime="go121"), fn(), full=True)


def test_a_create_needs_an_archive_and_an_http_trigger() -> None:
    no_source = {k: v for k, v in body().items() if k != "sourceUploadUrl"}
    with pytest.raises(Refused):
        gen1.checked(no_source, fn(), full=True)
    with pytest.raises(Refused):
        gen1.checked(body(httpsTrigger="yes"), fn(), full=True)


def test_the_source_token_is_the_last_part_of_the_upload_url() -> None:
    assert gen1._source_token({"sourceUploadUrl": "https://example.test/x/" + "b" * 32}) == "b" * 32
