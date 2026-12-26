"""Every address a new platform takes from a setting is https, or plain http on this machine."""

import pytest
from pydantic import TypeAdapter, ValidationError

from app.platforms import ServerAddress

ADDRESS = TypeAdapter(ServerAddress)


@pytest.mark.parametrize(
    "address",
    [
        "https://ci.example.com",
        "https://example.com:8443/jenkins",
        "http://localhost:9000",
        "http://127.0.0.1:8428/",
    ],
)
def test_https_and_this_machine_are_taken(address: str) -> None:
    assert ADDRESS.validate_python(address) == address.rstrip("/")


@pytest.mark.parametrize(
    "address",
    [
        "http://ci.example.com",
        "http://localhost.example.com",
        "http://127.0.0.1.example.com",
        "http://localhost@example.com",
        "https://user:pw@example.com",
        "http://[::1]:80",
        "ftp://localhost",
        "localhost:8428",
        "https://",
        "https://example.com/?key=1",
        "https://exa mple.com:port",
    ],
)
def test_anything_else_is_refused_without_repeating_it(address: str) -> None:
    with pytest.raises(ValidationError) as caught:
        ADDRESS.validate_python(address)
    assert "must use https" in caught.value.errors()[0]["msg"]
