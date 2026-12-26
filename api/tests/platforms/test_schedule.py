"""The common test every schedule platform passes. Each one has a sample in samples/schedule/."""

from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from samples import (
    FAULTS,
    assert_nothing_private,
    assert_request_matches,
    load_sample,
    platform,
    platform_names,
    private_settings,
    sample_names,
)
from test_queue import Network, settings_for

from app.platforms import PlatformError
from app.platforms.schedule import Scheduler, five_fields

FEATURE = "schedule"
NAMES = platform_names(FEATURE)

OPERATIONS: dict[str, Callable[[Scheduler], Awaitable[object]]] = {
    "put": lambda scheduler: scheduler.put("nightly", "30 3 * * *", "Europe/London", "test body"),
    "put_again": lambda scheduler: scheduler.put(
        "nightly", "30 3 * * *", "Europe/London", "test body"
    ),
    "delete": lambda scheduler: scheduler.delete("nightly"),
    "delete_absent": lambda scheduler: scheduler.delete("nightly"),
}


def prepared(name: str, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    return settings_for(name, monkeypatch, FEATURE)


def test_every_platform_has_a_sample() -> None:
    assert sample_names(FEATURE) == NAMES


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("name", NAMES)
async def test_requests_are_the_documented_ones(
    name: str, operation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = prepared(name, monkeypatch)["calls"][operation]
    network = Network(calls)
    async with network.client() as http:
        await OPERATIONS[operation](platform(FEATURE, name).connect(http))
    for request, call in zip(network.requests, calls, strict=True):
        assert_request_matches(request, call["request"])


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("operation", ["put", "delete"])
@pytest.mark.parametrize("name", NAMES)
async def test_a_failure_is_a_platform_error_with_nothing_private(
    name: str,
    operation: str,
    fault: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sample = prepared(name, monkeypatch)
    private = [*private_settings(load_sample(FEATURE, name)), "test-secret", "test body"]
    with pytest.raises(PlatformError) as caught:
        async with Network(sample["calls"][operation], fault).client() as http:
            await OPERATIONS[operation](platform(FEATURE, name).connect(http))
    assert caught.value.platform == platform(FEATURE, name).PLATFORM.name
    assert_nothing_private(caught.value, private, caplog.text)


@pytest.mark.parametrize(
    ("cron", "fields"),
    [("0 3 * * *", ["0", "3", "*", "*", "*"]), ("*/5  0 1 * *", ["*/5", "0", "1", "*", "*"])],
)
def test_a_cron_line_has_five_fields(cron: str, fields: list[str]) -> None:
    assert five_fields(cron) == fields


@pytest.mark.parametrize("cron", ["0 3 * *", "0 3 * * * *", ""])
def test_other_cron_lines_are_refused(cron: str) -> None:
    with pytest.raises(ValueError, match="five fields"):
        five_fields(cron)


@pytest.mark.parametrize(
    ("cron", "expression"),
    [
        ("0 3 * * *", "cron(0 3 * * ? *)"),
        ("15 8 1 * *", "cron(15 8 1 * ? *)"),
        ("0 9 * * 1-5", "cron(0 9 ? * MON-FRI *)"),
        ("0 9 * * 0,6", "cron(0 9 ? * SUN,SAT *)"),
        ("0 9 * * 7", "cron(0 9 ? * SUN *)"),
    ],
)
def test_a_cron_line_in_amazons_form(cron: str, expression: str) -> None:
    from app.platforms.schedule.eventbridge import expression_of

    assert expression_of(cron) == expression


@pytest.mark.parametrize("cron", ["0 3 1 * 1", "0 3 * * */2"])
def test_what_amazon_cannot_say_is_refused(cron: str) -> None:
    from app.platforms.schedule.eventbridge import expression_of

    with pytest.raises(ValueError, match="Amazon"):
        expression_of(cron)
