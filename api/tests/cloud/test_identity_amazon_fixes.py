"""Tests for the faults fixed by reading the Amazon Cognito part, one or more per fault.

No database and no network: the fakes below stand in for the session, the call and the client.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.exc import IntegrityError

from app.cloud.call import Refused
from app.cloud.identity import amazon_auth, amazon_clients, amazon_mfa, amazon_users
from app.cloud.identity.amazon_common import add_new, page_in
from app.cloud.identity.amazon_identity import _cognito_providers


class _Nested:
    """A savepoint stand-in: leaving it raises the integrity error, as a unique constraint does."""

    def __init__(self, fail: bool) -> None:
        self.fail = fail

    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *exc: object) -> bool:
        if self.fail:
            raise IntegrityError("insert", {}, Exception("duplicate"))
        return False


class _Session:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.added: list[object] = []

    def begin_nested(self) -> _Nested:
        return _Nested(self.fail)

    def add(self, row: object) -> None:
        self.added.append(row)


class _Client:
    id = "client1"


def _secret_of(_: Any, __: Any) -> str:
    return "s3cret-value-for-tests-0123456789"


async def test_add_new_refuses_the_loser_of_a_race() -> None:
    taken = Refused("UsernameExistsException", "taken", 400)
    with pytest.raises(Refused) as caught:
        await add_new(_Session(fail=True), object(), taken)  # type: ignore[arg-type]
    assert caught.value.code == "UsernameExistsException"


async def test_add_new_is_quiet_on_a_duplicate_when_no_refusal_is_given() -> None:
    # Group membership: adding a member twice does nothing, as Cognito does.
    await add_new(_Session(fail=True), object(), None)  # type: ignore[arg-type]


async def test_add_new_adds_a_new_row() -> None:
    session = _Session()
    row = object()
    await add_new(session, row, None)  # type: ignore[arg-type]
    assert session.added == [row]


@pytest.mark.parametrize("token", [5, ["x"], {"a": 1}])
def test_page_token_of_the_wrong_type_is_refused_not_crashed(token: object) -> None:
    # A number or a list in NextToken used to reach the token check and fail as a server error.
    with pytest.raises(Refused) as caught:
        page_in(None, token, "pools")  # type: ignore[arg-type]
    assert caught.value.code == "InvalidParameterException"


def test_totp_code_with_other_digits_is_refused_not_crashed() -> None:
    # isdigit accepts other scripts' digits, and compare_digest then raised TypeError.
    arabic_indic = "\u0661\u0662\u0663\u0664\u0665\u0666"
    assert amazon_mfa.matching_step(b"0" * 20, arabic_indic, _now(), None) is None


def test_client_secret_hash_with_other_characters_is_refused_not_crashed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(amazon_clients, "secret_of", _secret_of)
    call = SimpleNamespace(settings=None)
    with pytest.raises(Refused) as caught:
        amazon_clients.secret_hash_ok(call, _Client(), "name", "\u00e9")  # type: ignore[arg-type]
    assert caught.value.code == "NotAuthorizedException"


def test_refresh_client_secret_with_other_characters_is_refused_not_crashed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(amazon_auth, "secret_of", _secret_of)
    ask = SimpleNamespace(call=SimpleNamespace(settings=None))
    with pytest.raises(Refused) as caught:
        amazon_auth._client_secret(ask, _Client(), "\u00e9")  # type: ignore[arg-type]
    assert caught.value.code == "NotAuthorizedException"


def test_cognito_providers_must_be_a_list() -> None:
    with pytest.raises(Refused) as caught:
        _cognito_providers({"CognitoIdentityProviders": 7})
    assert caught.value.code == "InvalidParameterException"


def test_self_service_may_not_set_the_verified_flags() -> None:
    with pytest.raises(Refused):
        amazon_users._new_attributes({"email_verified": "true"}, amazon_users.SELF_PROTECTED)
    with pytest.raises(Refused):
        amazon_users._new_attributes({"phone_number_verified": "true"}, amazon_users.SELF_PROTECTED)
    # An admin may still set them.
    assert amazon_users._new_attributes({"email_verified": "true"}) == {"email_verified": "true"}


def _now() -> datetime:
    return datetime(2027, 1, 1, tzinfo=UTC)
