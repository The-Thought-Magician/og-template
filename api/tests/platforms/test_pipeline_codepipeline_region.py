"""CodePipeline's region goes into the host name, so only the shape of a region is accepted."""

import pytest
from pydantic import ValidationError
from samples import load_sample, use_settings

from app.platforms.pipelines import codepipeline


@pytest.mark.parametrize("region", ["eu-west-1", "us-gov-west-1", "ap-southeast-2"])
def test_a_region_in_the_usual_shape_is_accepted(
    region: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_settings(monkeypatch, load_sample("pipelines", "codepipeline"))
    monkeypatch.setenv("CODEPIPELINE_REGION", region)
    assert codepipeline.Settings.read().codepipeline_region == region


@pytest.mark.parametrize(
    "region",
    ["eu-west-1.evil.example", "eu-west-1/../x", "EU-WEST-1", "eu-west-1@x", "eu"],
)
def test_a_region_that_could_change_the_host_is_refused(
    region: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_settings(monkeypatch, load_sample("pipelines", "codepipeline"))
    monkeypatch.setenv("CODEPIPELINE_REGION", region)
    with pytest.raises(ValidationError):
        codepipeline.Settings.read()
