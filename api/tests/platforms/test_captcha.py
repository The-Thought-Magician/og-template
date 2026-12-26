"""The common test every captcha passes. Each one has a sample in samples/captcha/."""

from pathlib import Path

import pytest
from samples import (
    FAULTS,
    Network,
    assert_nothing_private,
    assert_request_matches,
    load_sample,
    platform_names,
    private_settings,
    sample_names,
    use_settings,
)

from app.platforms import PlatformError, load

FEATURE = "captcha"
TOKEN = "visitor-token"
NAMES = platform_names(FEATURE)
# The answers that mean our own secret is wrong, which is not the visitor's fault.
BAD_SECRET = {
    "turnstile": {"success": False, "error-codes": ["invalid-input-secret"]},
    "hcaptcha": {"success": False, "error-codes": ["missing-input-secret"]},
    "recaptcha": {"success": False, "error-codes": ["invalid-input-secret"]},
}


async def ask(name: str, network: Network) -> bool:
    async with network.client() as http:
        return await load(FEATURE, name).connect(http).passed(TOKEN)


def test_every_platform_has_a_sample_and_every_sample_a_platform() -> None:
    assert sample_names(FEATURE) == NAMES


def test_each_has_a_browser_half_of_the_same_name() -> None:
    web = Path(__file__).resolve().parents[3] / "web" / "platforms" / "captcha"
    assert sorted(path.stem for path in web.glob("*.ts") if path.stem != "index") == NAMES


@pytest.mark.parametrize("name", NAMES)
async def test_asks_exactly_as_documented(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    network = Network(sample, None, [])
    assert await ask(name, network) is True
    [request] = network.requests
    assert_request_matches(request, sample["request"])


@pytest.mark.parametrize("name", NAMES)
async def test_a_refused_token_does_not_pass(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    sample["response"]["body"] = sample["refusal"]
    assert await ask(name, Network(sample, None, [])) is False


@pytest.mark.parametrize("fault", [*FAULTS, "unreadable"])
@pytest.mark.parametrize("name", NAMES)
async def test_no_answer_is_a_platform_error_with_nothing_private(
    name: str, fault: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    private = [*private_settings(sample), TOKEN]
    with pytest.raises(PlatformError) as caught:
        await ask(name, Network(sample, fault, private))
    assert_nothing_private(caught.value, private, caplog.text)


@pytest.mark.parametrize("name", sorted(BAD_SECRET))
async def test_a_wrong_secret_is_a_platform_error(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    sample["response"]["body"] = BAD_SECRET[name]
    with pytest.raises(PlatformError) as caught:
        await ask(name, Network(sample, None, []))
    assert caught.value.code == "bad_secret"
