"""Checking that a person filled in a form. A platform file has PLATFORM and `connect(http)`.

The browser half is the file of the same name in web/platforms/captcha/.
"""

from typing import Protocol

import httpx

from app.platforms import PlatformError, read_answer


class Checker(Protocol):
    async def passed(self, token: str) -> bool:
        """False when the token is not good. PlatformError when no answer can be had."""
        ...


def verdict(platform: str, response: httpx.Response) -> bool:
    """The answer shape that reCAPTCHA began and others copy: `success` and `error-codes`."""
    success = read_answer(platform, response, "success")
    if success is True:
        return True
    errors = str(response.json().get("error-codes"))
    # Our own secret is wrong, which must not look like a visitor who failed.
    if "input-secret" in errors:
        raise PlatformError(platform, response.status_code, "bad_secret")
    return False
