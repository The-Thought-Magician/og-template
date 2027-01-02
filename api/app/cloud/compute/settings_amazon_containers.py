"""Settings of Amazon's container and virtual machine calls, see
docs/cloud/compute-amazon-containers.md.

The container driver's own settings are in app/cloud/containers/settings_containers.py and are
off until CLOUD_RUN_CONTAINERS is true. The value here is off by default.
"""

import json
import re
from typing import Any

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

AMI_RE = re.compile(r"ami-[0-9a-f]{8}([0-9a-f]{9})?")
IMAGE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,254}")


class AmazonContainersSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # A JSON object from an AMI id to the container image that is its machine, such as
    # {"ami-0123456789abcdef0": "alpine:3.20"}. Empty is off: every RunInstances is refused.
    compute_vm_images: str = "{}"

    @field_validator("compute_vm_images")
    @classmethod
    def _images_parse(cls, value: str) -> str:
        """The map must be a JSON object of AMI ids to plain image names; anything else stops the
        server."""
        try:
            data: Any = json.loads(value or "{}")
        except ValueError:
            raise ValueError("COMPUTE_VM_IMAGES must be a JSON object.") from None
        if not isinstance(data, dict):
            raise ValueError("COMPUTE_VM_IMAGES must be a JSON object.")
        for ami, image in data.items():
            if not isinstance(ami, str) or not AMI_RE.fullmatch(ami):
                raise ValueError(
                    "Each key of COMPUTE_VM_IMAGES must be an AMI id such as ami-0123456789abcdef0."
                )
            if not isinstance(image, str) or not IMAGE_RE.fullmatch(image):
                raise ValueError(
                    "Each value of COMPUTE_VM_IMAGES must be an image name such as alpine:3.20."
                )
        return value

    @property
    def vm_images(self) -> dict[str, str]:
        """The parsed map. The validator has already checked it, so this cannot fail."""
        data: dict[str, str] = json.loads(self.compute_vm_images or "{}")
        return data
