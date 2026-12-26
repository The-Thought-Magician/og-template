"""The common test every outside SMS platform passes. Each one has a sample in samples/sms/."""

import pytest
from samples import (
    FAULTS,
    Network,
    assert_nothing_private,
    check_failure,
    check_request,
    load_sample,
    platform_names,
    sample_names,
    use_settings,
)

from app.config import Settings
from app.main import create_app
from app.platforms import PlatformError
from app.platforms.sms import Sms, smsapi, vonage
from app.platforms.sms.telnyx import Telnyx

FEATURE = "sms"
MESSAGE = Sms(to="+15551234567", text="Test body")
PRIVATE = [MESSAGE.to, MESSAGE.text]
NAMES = platform_names(FEATURE)


def test_every_platform_has_a_sample_and_every_sample_a_platform() -> None:
    assert sample_names(FEATURE) == NAMES


@pytest.mark.parametrize("name", NAMES)
async def test_sends_exactly_the_documented_request(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await check_request(FEATURE, name, MESSAGE, PRIVATE, monkeypatch)


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("name", NAMES)
async def test_failure_is_a_platform_error_with_nothing_private(
    name: str, fault: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    await check_failure(FEATURE, name, MESSAGE, fault, PRIVATE, monkeypatch, caplog)


async def test_an_error_inside_a_success_answer_is_a_platform_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sample = load_sample(FEATURE, "smsapi")
    use_settings(monkeypatch, sample)
    sample["response"]["body"]["list"][0]["error"] = 13
    network = Network(sample, None, PRIVATE)
    with pytest.raises(PlatformError) as caught:
        async with network.client() as http:
            await smsapi.connect(http).send(MESSAGE)
    assert caught.value.code == "send_failed"
    assert_nothing_private(caught.value, PRIVATE, "")


async def test_a_refused_message_in_a_vonage_answer_is_a_platform_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sample = load_sample(FEATURE, "vonage")
    use_settings(monkeypatch, sample)
    sample["response"]["body"]["messages"][0]["status"] = "1"
    network = Network(sample, None, PRIVATE)
    with pytest.raises(PlatformError) as caught:
        async with network.client() as http:
            await vonage.connect(http).send(MESSAGE)
    assert caught.value.code == "send_failed"
    assert_nothing_private(caught.value, PRIVATE, "")


async def test_an_unreadable_answer_is_a_platform_error(monkeypatch: pytest.MonkeyPatch) -> None:
    sample = load_sample(FEATURE, "smsapi")
    use_settings(monkeypatch, sample)
    network = Network(sample, "unreadable", PRIVATE)
    with pytest.raises(PlatformError) as caught:
        async with network.client() as http:
            await smsapi.connect(http).send(MESSAGE)
    assert (caught.value.code, caught.value.http_status) == ("unexpected_answer", 200)
    assert_nothing_private(caught.value, PRIVATE, "")


def test_no_provider_means_no_sms(settings: Settings) -> None:
    assert create_app(settings).state.sms is None


def test_chosen_provider_is_connected(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELNYX_API_KEY", "test-key")
    monkeypatch.setenv("SMS_FROM", "+15550000000")
    chosen = settings.model_copy(update={"sms_provider": "telnyx"})
    assert isinstance(create_app(chosen).state.sms, Telnyx)
