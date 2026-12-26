"""The common test every outside alerts platform passes. Each one has a sample in samples/alerts/.

A platform that can resolve an alert has a "resolve" call in its sample, and one that cannot has
none, so a missing feature is stated in both places.
"""

import pytest
from samples import (
    FAULTS,
    Network,
    assert_nothing_private,
    assert_request_matches,
    load_sample,
    platform,
    platform_names,
    private_settings,
    sample_names,
    use_settings,
)

from app.platforms import PlatformError
from app.platforms.alerts import Alert, Alerter, Resolver

FEATURE = "alerts"
ALERT = Alert(
    key="job:send-welcome",
    title="Job failed 5 times",
    text="The job send-welcome failed.",
    severity="error",
)
PRIVATE = [ALERT.text]
NAMES = platform_names(FEATURE)
OPERATIONS = ["raise", "resolve"]


def calls(name: str) -> list[str]:
    return [op for op in OPERATIONS if op in load_sample(FEATURE, name)["calls"]]


CASES = [(name, op) for name in NAMES for op in calls(name)]


async def act(alerter: Alerter, operation: str) -> None:
    if operation == "raise":
        await alerter.raise_alert(ALERT)
    else:
        assert isinstance(alerter, Resolver)
        await alerter.resolve(ALERT.key)


def test_every_platform_has_a_sample_and_every_sample_a_platform() -> None:
    assert sample_names(FEATURE) == NAMES


@pytest.mark.parametrize("name", NAMES)
async def test_resolve_is_offered_only_where_the_sample_shows_it(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    async with Network({"response": None}, None, []).client() as http:
        alerter = platform(FEATURE, name).connect(http)
        assert isinstance(alerter, Resolver) == ("resolve" in sample["calls"])


@pytest.mark.parametrize(("name", "operation"), CASES)
async def test_sends_exactly_the_documented_request(
    name: str, operation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    call = sample["calls"][operation]
    network = Network(call, None, PRIVATE)
    async with network.client() as http:
        await act(platform(FEATURE, name).connect(http), operation)
    [request] = network.requests
    assert_request_matches(request, call["request"])


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize(("name", "operation"), CASES)
async def test_failure_is_a_platform_error_with_nothing_private(
    name: str,
    operation: str,
    fault: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    private = [*private_settings(sample), *PRIVATE]
    network = Network(sample["calls"][operation], fault, private)
    with pytest.raises(PlatformError) as caught:
        async with network.client() as http:
            await act(platform(FEATURE, name).connect(http), operation)
    assert caught.value.platform == platform(FEATURE, name).PLATFORM.name
    assert_nothing_private(caught.value, private, caplog.text)
