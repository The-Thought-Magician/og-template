"""What the browser is told about the browser platforms in web/platforms/.

Their settings are the ones named PUBLIC_something, because every visitor gets them.
"""

import os
import re
from collections.abc import Awaitable, Callable
from datetime import timedelta
from urllib.parse import urlsplit

from dotenv import dotenv_values

from app.platforms import PlatformError
from app.platforms.realtime import Realtime
from app.platforms.storage import Storage

# Documented beginnings of secret keys, so that one pasted by mistake is never published.
SECRET_PREFIXES = (
    "sk_",
    "sk-",
    "rk_",
    "whsec_",
    "phx_",
    "phs_",
    "ES_",
    "SG.",
    "re_",
    "ghp_",
    "github_pat_",
    "xoxb-",
    "xoxp-",
    "AKIA",
    "-----BEGIN",
)

# Secret keys whose beginning means something else in another setting, so each is tied to its name.
SECRET_VALUES = {
    "PUBLIC_MAPBOX_ACCESS_TOKEN": r"sk\.",
    "PUBLIC_FLAGSMITH_ENVIRONMENT_KEY": r"ser\.",
    "PUBLIC_RADAR_PUBLISHABLE_KEY": r"prj_(live|test)_sk_",
    "PUBLIC_LAUNCHDARKLY_CLIENT_SIDE_ID": r"sdk-",
    "PUBLIC_DEVCYCLE_CLIENT_KEY": r"(?!dvc_client_)",
}


def public_settings() -> dict[str, str]:
    """Every PUBLIC_ setting. Raises ValueError, naming the setting only, when one is a secret."""
    found = {**dotenv_values(".env"), **os.environ}
    public = {k: v for k, v in found.items() if k.startswith("PUBLIC_") and v}
    for name, value in public.items():
        secret = (
            re.search("SECRET|PASSWORD|PRIVATE", name)
            or value.startswith(SECRET_PREFIXES)
            or re.match(SECRET_VALUES.get(name, r"(?!)"), value)
            or ("://" in value and urlsplit(value).password)
        )
        if secret:
            raise ValueError(f"{name} looks like a secret, and PUBLIC_ settings are published.")
    return public


class Browser:
    """The public settings, and the outside addresses a page must be allowed to reach."""

    def __init__(self, storage: Storage | None, live: Realtime | None) -> None:
        self.settings = public_settings()
        self.storage = storage
        self.live = live
        self.found: dict[str, str] = {}

    async def connect_sites(self) -> list[str]:
        """Where uploads and live updates go, read from an address each platform makes."""
        if self.storage:
            await self._find("storage", self._upload_address)
        if self.live:
            await self._find("live", self._live_address)
        return [self.found[name] for name in ("storage", "live") if name in self.found]

    async def _find(self, name: str, ask: Callable[[], Awaitable[str]]) -> None:
        if name in self.found:
            return
        try:
            address = urlsplit(await ask())
        except PlatformError:
            return
        self.found[name] = f"{address.scheme}://{address.netloc}"

    async def _upload_address(self) -> str:
        assert self.storage
        minute = timedelta(minutes=1)
        upload = await self.storage.upload_address(
            "csp-probe", 1, "application/octet-stream", minute
        )
        return upload.url

    async def _live_address(self) -> str:
        assert self.live
        return (await self.live.connection(self.live.user_channel("csp-probe")))["url"]
