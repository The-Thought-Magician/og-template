"""Storing files. A platform file has PLATFORM and `connect(http) -> Storage`.

Uploads and downloads go straight between the browser and the storage, never through this API.
An address is signed and works for anyone who has it, so it is as secret as a password.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol
from urllib.parse import quote

# A download is sent as plain bytes, so a browser never shows an uploaded page or picture.
DOWNLOAD_TYPE = "application/octet-stream"


@dataclass(frozen=True)
class Upload:
    """A PUT of the file's bytes to `url`, with these headers."""

    url: str
    headers: dict[str, str]


@dataclass(frozen=True)
class Info:
    size: int
    content_type: str


class Storage(Protocol):
    """Every call that reaches the platform raises PlatformError when it fails."""

    async def upload_address(
        self, key: str, size: int, content_type: str, expires: timedelta
    ) -> Upload:
        """Not every platform can hold an upload to the size and type, so check `info` after."""
        ...

    async def download_address(self, key: str, name: str, expires: timedelta) -> str:
        """The address answers with an attachment called `name`."""
        ...

    async def info(self, key: str) -> Info | None:
        """None when there is no such object."""
        ...

    async def delete(self, key: str) -> None:
        """Deleting an object that is not there is not an error."""
        ...

    async def keys(self, prefix: str) -> list[str]: ...


def attachment(name: str) -> str:
    """The Content-Disposition of a download. The plain name is for old clients."""
    plain = "".join(c if " " <= c <= "~" and c not in '"\\' else "_" for c in name)
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(name, safe='')}"
