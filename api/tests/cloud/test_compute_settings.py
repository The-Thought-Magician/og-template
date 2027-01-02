"""The compute settings: the account number, the base images and the build sizes are checked when
the settings are read, so a bad value is refused at start and never used. Each test builds its
settings without a .env file."""

import pytest
from pydantic import ValidationError

from app.cloud.compute.settings_compute import DEFAULT_BASE_IMAGES, ComputeSettings
from app.cloud.compute.settings_registry import RegistrySettings


def compute_settings(**values: object) -> ComputeSettings:
    """Settings from the given values and the defaults, with no .env file read."""
    return ComputeSettings(**{"_env_file": None, **values})


def test_the_defaults_are_off_and_use_the_fixed_account() -> None:
    settings = compute_settings()
    assert settings.functions_enabled is False
    assert settings.builds_enabled is False
    assert settings.functions_account_id == "000000000000"
    assert settings.functions_base_images == DEFAULT_BASE_IMAGES


def test_an_account_number_is_twelve_ascii_digits() -> None:
    assert compute_settings(functions_account_id="123456789012").functions_account_id == (
        "123456789012"
    )
    for bad in ("12345", "1234567890123", "12345678901a"):
        with pytest.raises(ValidationError):
            compute_settings(functions_account_id=bad)
    with pytest.raises(ValidationError):
        compute_settings(functions_account_id="\uff11" * 12)


def test_an_account_number_of_other_digits_is_refused_by_the_registry_too() -> None:
    with pytest.raises(ValidationError):
        RegistrySettings(**{"_env_file": None, "registry_account_id": "\u0661" * 12})


def test_a_base_image_needs_a_runtime_name_and_an_image_that_does_not_start_with_a_dash() -> None:
    assert compute_settings(
        functions_base_images={"python3.12": "img:1"}
    ).functions_base_images == {"python3.12": "img:1"}
    for bad in ({"": "img:1"}, {"python3.12": ""}, {"python3.12": "-img"}, {"x": "i" * 256}):
        with pytest.raises(ValidationError):
            compute_settings(functions_base_images=bad)


def test_the_build_sizes_keep_their_order() -> None:
    with pytest.raises(ValidationError, match="BUILDS_SMALL_MB"):
        compute_settings(builds_small_mb=3000, builds_medium_mb=2000)
    with pytest.raises(ValidationError, match="BUILDS_SMALL_MB"):
        compute_settings(builds_medium_mb=5000, builds_large_mb=4000)
