import pytest

from app.platforms import secure_address


@pytest.mark.parametrize(
    "value",
    [
        "https://sso.example.com",
        "http://localhost:8080",
        "http://127.0.0.1:9200",
        "https://a.test/b",
    ],
)
def test_https_and_this_machine_are_accepted(value: str) -> None:
    assert secure_address(value + "/") == value


@pytest.mark.parametrize(
    "value",
    [
        "http://sso.example.com",
        "ftp://sso.example.com",
        "https://",
        "sso.example.com",
        "http://localhost.example.com",
        "http://127.0.0.1.example.com",
        "http://localhost@sso.example.com",
        "http://[::1",
    ],
)
def test_other_addresses_are_refused_without_being_echoed(value: str) -> None:
    with pytest.raises(ValueError) as caught:
        secure_address(value)
    assert str(caught.value) == "This address must use https, except on localhost."
