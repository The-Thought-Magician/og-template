"""Tests for the sign-in, code, lock and limit faults fixed in the Amazon Cognito part.

No database and no network: the fakes stand in for the session, the call, the mailer and the users.
"""

import base64
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call, Refused
from app.cloud.identity import (
    amazon_auth,
    amazon_codes,
    amazon_common,
    amazon_groups,
    amazon_identity,
    amazon_mfa,
    amazon_self,
    amazon_tokens,
    amazon_users,
)
from app.cloud.identity.amazon_users import CONFIRMED, FORCE_CHANGE
from app.cloud.identity.tables_amazon import CognitoClient, CognitoPool, CognitoUser


def _now() -> datetime:
    return datetime(2027, 1, 1, tzinfo=UTC)


class _Scalar:
    """A session whose only query is a count: it answers `value` to every scalar()."""

    def __init__(self, value: int) -> None:
        self.value = value

    async def scalar(self, _query: object) -> int:
        return self.value


class _Sending(_Scalar):
    """A session that takes the writes of a code: execute, add and flush."""

    def __init__(self, value: int) -> None:
        super().__init__(value)
        self.added: list[Any] = []

    async def execute(self, _statement: object) -> None:
        return None

    def add(self, row: object) -> None:
        self.added.append(row)

    async def flush(self) -> None:
        return None


class _Mailer:
    def __init__(self) -> None:
        self.sent: list[Any] = []

    async def send(self, message: object) -> None:
        self.sent.append(message)


def _settings(on: bool = True) -> Any:
    return SimpleNamespace(
        identity_amazon_email=on, identity_amazon_code_minutes=15, identity_amazon_lock_tries=5
    )


def _user(**fields: Any) -> CognitoUser:
    base: dict[str, Any] = {
        "id": 1,
        "sub": "sub-1",
        "username": "someone",
        "enabled": True,
        "status": CONFIRMED,
        "mfa_on": False,
        "mfa_secret": None,
        "mfa_verified": False,
        "mfa_step": None,
        "failed_tries": 0,
        "locked_until": None,
        "password_hash": "hash",
        "attributes": {},
        "updated_at": None,
    }
    return cast(CognitoUser, SimpleNamespace(**(base | fields)))


def _pool_and_client(hidden: bool = False) -> tuple[CognitoClient, CognitoPool]:
    client = cast(
        CognitoClient,
        SimpleNamespace(
            id="client1",
            config={"PreventUserExistenceErrors": "ENABLED" if hidden else "LEGACY"},
        ),
    )
    pool = cast(CognitoPool, SimpleNamespace(id="pool1", config={}))
    return client, pool


# A token whose body is deeply nested: read before it is checked, it must be refused, not crash.
def test_token_with_a_deeply_nested_body_is_refused_not_crashed() -> None:
    head = base64.urlsafe_b64encode(b'{"alg":"RS256","kid":"k"}').rstrip(b"=").decode()
    body = base64.urlsafe_b64encode(b"[" * 100_000).rstrip(b"=").decode()
    with pytest.raises(amazon_tokens.TokenRefused):
        amazon_tokens.peek(f"{head}.{body}.sig")


# A seed is never swapped while a code is on: that would let an access token alone replace it.
async def test_authenticator_is_not_replaced_while_a_code_is_on() -> None:
    user = _user(mfa_on=True, mfa_secret=b"old-seed", mfa_verified=True, mfa_step=7)
    ask = cast(amazon_common.Ask, SimpleNamespace(call=SimpleNamespace(settings=None), now=_now()))
    with pytest.raises(Refused) as caught:
        await amazon_mfa.associate(ask, user)
    assert caught.value.code == "NotAuthorizedException"
    assert user.mfa_secret == b"old-seed"
    assert user.mfa_verified is True


async def test_authenticator_is_set_up_when_no_code_is_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(amazon_mfa, "server_secret", lambda _settings: "server-secret")
    monkeypatch.setattr(amazon_mfa, "seal", lambda _server, _seed: b"sealed")
    user = _user(mfa_on=False)
    ask = cast(amazon_common.Ask, SimpleNamespace(call=SimpleNamespace(settings=None), now=_now()))
    out = await amazon_mfa.associate(ask, user)
    assert "SecretCode" in out
    assert user.mfa_secret == b"sealed"
    assert user.mfa_verified is False


async def test_disabled_user_finishes_no_totp_challenge(monkeypatch: pytest.MonkeyPatch) -> None:
    # A code challenge begun before an admin disabled the user must not end in tokens.
    async def _found(_session: object, _pool: object, _sub: str, lock: bool = False) -> Any:
        return _user(enabled=False, mfa_on=True)

    monkeypatch.setattr(amazon_auth, "_open_session", lambda *_args: "sub-1")
    monkeypatch.setattr(amazon_auth, "_user_by_sub", _found)
    client, pool = _pool_and_client()
    ask = cast(amazon_common.Ask, SimpleNamespace(params={}, session=None, call=None, now=_now()))
    with pytest.raises(Refused) as caught:
        await amazon_auth._respond(
            ask, client, pool, amazon_auth.TOTP, {"SOFTWARE_TOKEN_MFA_CODE": "123456"}
        )
    assert caught.value.code == "NotAuthorizedException"


async def test_disabled_user_finishes_no_set_up_challenge(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _found(_session: object, _pool: object, _sub: str, lock: bool = False) -> Any:
        return _user(enabled=False, mfa_on=True)

    monkeypatch.setattr(amazon_auth, "_open_session", lambda *_args: "sub-1")
    monkeypatch.setattr(amazon_auth, "_user_by_sub", _found)
    client, pool = _pool_and_client()
    ask = cast(amazon_common.Ask, SimpleNamespace(params={}, session=None, call=None, now=_now()))
    with pytest.raises(Refused) as caught:
        await amazon_auth._respond(ask, client, pool, amazon_auth.MFA_SETUP, {})
    assert caught.value.code == "NotAuthorizedException"


async def test_new_password_session_cannot_set_a_password_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # After the password is set the user is CONFIRMED; the old Session must not set another.
    async def _found(_session: object, _pool: object, _sub: str, lock: bool = False) -> Any:
        return _user(status=CONFIRMED)

    monkeypatch.setattr(amazon_auth, "_open_session", lambda *_args: "sub-1")
    monkeypatch.setattr(amazon_auth, "_user_by_sub", _found)
    client, pool = _pool_and_client()
    ask = cast(amazon_common.Ask, SimpleNamespace(params={}, session=None, call=None, now=_now()))
    with pytest.raises(Refused) as caught:
        await amazon_auth._respond(
            ask, client, pool, amazon_auth.NEW_PASSWORD, {"NEW_PASSWORD": "Abcdef1!"}
        )
    assert caught.value.code == "NotAuthorizedException"


async def test_new_password_session_works_once_while_the_password_is_forced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _found(_session: object, _pool: object, _sub: str, lock: bool = False) -> Any:
        return _user(status=FORCE_CHANGE, attributes={})

    seen: dict[str, Any] = {}

    def _after(ask: object, client: object, pool: object, user: object) -> dict[str, Any]:
        seen["status"] = user.status  # type: ignore[attr-defined]
        return {"done": True}

    async def _issue(ask: object, client: object, pool: object, user: object) -> dict[str, Any]:
        return _after(ask, client, pool, user)

    monkeypatch.setattr(amazon_auth, "_open_session", lambda *_args: "sub-1")
    monkeypatch.setattr(amazon_auth, "_user_by_sub", _found)
    monkeypatch.setattr(amazon_auth, "secret_hash_ok", lambda *_args: None)
    monkeypatch.setattr(amazon_auth, "check_password", lambda *_args: None)
    hasher = SimpleNamespace(hash=lambda _new: "new-hash")
    monkeypatch.setattr(amazon_auth, "passwords", hasher)
    monkeypatch.setattr(amazon_auth, "_after_password", _issue)
    client, pool = _pool_and_client()
    ask = cast(
        amazon_common.Ask,
        SimpleNamespace(params={}, session=None, call=SimpleNamespace(settings=None), now=_now()),
    )
    out = await amazon_auth._respond(
        ask, client, pool, amazon_auth.NEW_PASSWORD, {"NEW_PASSWORD": "Abcdef1!"}
    )
    assert out == {"done": True}
    assert seen["status"] == CONFIRMED


async def test_forgot_password_hidden_answer_for_a_user_without_email(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Hidden pools answer with the blank details, so the missing email does not show the account.
    async def _client_and_pool(_session: object, _client_id: str) -> tuple[Any, Any]:
        return _pool_and_client(hidden=True)

    async def _user_found(_session: object, _pool: object, _name: str) -> Any:
        return _user(attributes={})

    monkeypatch.setattr(amazon_auth, "client_and_pool", _client_and_pool)
    monkeypatch.setattr(amazon_auth, "user_of", _user_found)
    monkeypatch.setattr(amazon_auth, "secret_hash_ok", lambda *_args: None)
    ask = cast(
        amazon_common.Ask,
        SimpleNamespace(
            params={"ClientId": "client1", "Username": "someone"}, session=None, call=None
        ),
    )
    out = await amazon_auth.forgot_password(ask)
    assert out == {"CodeDeliveryDetails": amazon_codes.blank()}


async def test_resend_code_hidden_answer_for_a_confirmed_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _client_and_pool(_session: object, _client_id: str) -> tuple[Any, Any]:
        return _pool_and_client(hidden=True)

    async def _user_found(_session: object, _pool: object, _name: str) -> Any:
        return _user(status=CONFIRMED, attributes={"email": "a@example.com"})

    monkeypatch.setattr(amazon_users, "client_and_pool", _client_and_pool)
    monkeypatch.setattr(amazon_users, "user_of", _user_found)
    monkeypatch.setattr(amazon_users, "secret_hash_ok", lambda *_args: None)
    ask = cast(
        amazon_common.Ask,
        SimpleNamespace(
            params={"ClientId": "client1", "Username": "someone"}, session=None, call=None
        ),
    )
    out = await amazon_users.resend_confirmation_code(ask)
    assert out == {"CodeDeliveryDetails": amazon_codes.blank()}


async def test_resend_code_for_a_confirmed_user_is_refused_when_not_hidden(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _client_and_pool(_session: object, _client_id: str) -> tuple[Any, Any]:
        return _pool_and_client(hidden=False)

    async def _user_found(_session: object, _pool: object, _name: str) -> Any:
        return _user(status=CONFIRMED, attributes={"email": "a@example.com"})

    monkeypatch.setattr(amazon_users, "client_and_pool", _client_and_pool)
    monkeypatch.setattr(amazon_users, "user_of", _user_found)
    monkeypatch.setattr(amazon_users, "secret_hash_ok", lambda *_args: None)
    ask = cast(
        amazon_common.Ask,
        SimpleNamespace(
            params={"ClientId": "client1", "Username": "someone"}, session=None, call=None
        ),
    )
    with pytest.raises(Refused) as caught:
        await amazon_users.resend_confirmation_code(ask)
    assert caught.value.code == "UserNotFoundException"


async def test_code_send_is_refused_after_the_hourly_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(amazon_codes, "amazon_settings", lambda: _settings())
    mailer = _Mailer()
    call = cast(
        Call,
        SimpleNamespace(
            session=_Scalar(amazon_codes.MAX_SENDS_PER_HOUR),
            mailer=mailer,
            now=_now(),
            settings=None,
        ),
    )
    with pytest.raises(Refused) as caught:
        await amazon_codes.send(
            call,
            cast(CognitoPool, SimpleNamespace(id="pool1")),
            "sub-1",
            "a@example.com",
            amazon_codes.FORGOT,
            "x",
        )
    assert caught.value.code == "LimitExceededException"
    assert mailer.sent == []


async def test_code_send_goes_on_under_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(amazon_codes, "amazon_settings", lambda: _settings())
    monkeypatch.setattr(amazon_codes, "digest_key", lambda _settings: b"key")
    mailer = _Mailer()
    session = _Sending(amazon_codes.MAX_SENDS_PER_HOUR - 1)
    settings = SimpleNamespace(email_from="from@example.com")
    call = cast(
        Call, SimpleNamespace(session=session, mailer=mailer, now=_now(), settings=settings)
    )
    out = await amazon_codes.send(
        call,
        cast(CognitoPool, SimpleNamespace(id="pool1")),
        "sub-1",
        "a@example.com",
        amazon_codes.FORGOT,
        "x",
    )
    assert out["DeliveryMedium"] == "EMAIL"
    assert len(mailer.sent) == 1
    # The row is dated with the call's own time, so the hourly count is right in a test and live.
    assert session.added[0].created_at == _now()


async def test_hidden_pool_gets_the_blank_answer_when_a_code_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _refused(*_args: object) -> dict[str, str]:
        raise Refused("LimitExceededException", "Too many codes were asked for. Try again later.")

    monkeypatch.setattr(amazon_codes, "send", _refused)
    call = cast(Call, SimpleNamespace())
    pool = cast(CognitoPool, SimpleNamespace(id="p"))
    out = await amazon_codes.send_for(
        call,
        pool,
        "s",
        "a@example.com",
        "forgot",
        "x",
        True,
    )
    assert out == amazon_codes.blank()


async def test_open_pool_still_refuses_when_a_code_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _refused(*_args: object) -> dict[str, str]:
        raise Refused("LimitExceededException", "Too many codes were asked for. Try again later.")

    monkeypatch.setattr(amazon_codes, "send", _refused)
    call = cast(Call, SimpleNamespace())
    pool = cast(CognitoPool, SimpleNamespace(id="p"))
    with pytest.raises(Refused):
        await amazon_codes.send_for(
            call,
            pool,
            "s",
            "a@example.com",
            "forgot",
            "x",
            False,
        )


async def test_change_password_refused_while_locked_and_not_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    counted: list[int] = []

    async def _count(_ask: object, user_id: int) -> None:
        counted.append(user_id)

    async def _mine(_ask: object) -> tuple[Any, Any]:
        return SimpleNamespace(config={}), _user(locked_until=_now() + timedelta(minutes=5))

    monkeypatch.setattr(amazon_self, "_mine", _mine)
    monkeypatch.setattr(amazon_self, "count_wrong", _count)
    ask = cast(
        amazon_common.Ask,
        SimpleNamespace(
            params={"ProposedPassword": "Abcdef1!", "PreviousPassword": "old"}, now=_now()
        ),
    )
    with pytest.raises(Refused) as caught:
        await amazon_self.change_password(ask)
    assert caught.value.code == "NotAuthorizedException"
    assert counted == []


async def test_change_password_wrong_old_password_is_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    counted: list[int] = []

    async def _count(_ask: object, user_id: int) -> None:
        counted.append(user_id)

    async def _mine(_ask: object) -> tuple[Any, Any]:
        return SimpleNamespace(config={}), _user(id=9)

    async def _wrong(_hashed: str, _password: str) -> bool:
        return False

    monkeypatch.setattr(amazon_self, "_mine", _mine)
    monkeypatch.setattr(amazon_self, "count_wrong", _count)
    monkeypatch.setattr(amazon_self, "_verify", _wrong)
    ask = cast(
        amazon_common.Ask,
        SimpleNamespace(
            params={"ProposedPassword": "Abcdef1!", "PreviousPassword": "old"}, now=_now()
        ),
    )
    with pytest.raises(Refused) as caught:
        await amazon_self.change_password(ask)
    assert caught.value.code == "NotAuthorizedException"
    assert counted == [9]


async def test_change_password_right_old_password_clears_the_tries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = _user(failed_tries=3, locked_until=None)

    async def _mine(_ask: object) -> tuple[Any, Any]:
        return SimpleNamespace(config={}), user

    async def _right(_hashed: str, _password: str) -> bool:
        return True

    monkeypatch.setattr(amazon_self, "_mine", _mine)
    monkeypatch.setattr(amazon_self, "_verify", _right)
    monkeypatch.setattr(amazon_self, "check_password", lambda *_args: None)
    monkeypatch.setattr(amazon_self, "passwords", SimpleNamespace(hash=lambda _new: "new-hash"))
    ask = cast(
        amazon_common.Ask,
        SimpleNamespace(
            params={"ProposedPassword": "Abcdef1!", "PreviousPassword": "old"}, now=_now()
        ),
    )
    await amazon_self.change_password(ask)
    assert user.password_hash == "new-hash"
    assert user.failed_tries == 0


async def test_pool_count_lock_is_taken_on_the_key_and_kind() -> None:
    class _Recording:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict[str, str]]] = []

        async def execute(self, statement: object, params: dict[str, str]) -> None:
            self.calls.append((str(statement), params))

    session = _Recording()
    await amazon_common.lock_pool_count(cast(AsyncSession, session), "key1", "pools")
    assert session.calls[0][0].startswith("SELECT pg_advisory_xact_lock")
    assert session.calls[0][1] == {"key": "identity-amazon-limit:pools:key1"}


async def test_tags_above_the_limit_are_refused_and_not_stored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = SimpleNamespace(config={})
    tags: dict[str, str] = {}

    async def _tagged(_ask: object, _arn: str) -> tuple[Any, dict[str, str]]:
        return row, tags

    monkeypatch.setattr(amazon_groups, "_tagged", _tagged)
    many = {f"k{i}": "v" for i in range(amazon_groups.MAX_TAGS + 1)}
    ask = cast(amazon_common.Ask, SimpleNamespace(params={"ResourceArn": "arn", "Tags": many}))
    with pytest.raises(Refused) as caught:
        await amazon_groups.tag_resource(ask)
    assert caught.value.code == "InvalidParameterException"
    assert row.config == {}


async def test_tags_at_the_limit_are_stored(monkeypatch: pytest.MonkeyPatch) -> None:
    row = SimpleNamespace(config={})
    tags: dict[str, str] = {}

    async def _tagged(_ask: object, _arn: str) -> tuple[Any, dict[str, str]]:
        return row, tags

    monkeypatch.setattr(amazon_groups, "_tagged", _tagged)
    exact = {f"k{i}": "v" for i in range(amazon_groups.MAX_TAGS)}
    ask = cast(amazon_common.Ask, SimpleNamespace(params={"ResourceArn": "arn", "Tags": exact}))
    await amazon_groups.tag_resource(ask)
    assert row.config["UserPoolTags"] == exact


async def test_delete_identities_refuses_more_than_the_limit() -> None:
    ids = [f"us-east-1:{i}" for i in range(amazon_identity.MAX_DELETE + 1)]
    ask = cast(
        amazon_common.Ask,
        SimpleNamespace(params={"IdentityIdsToDelete": ids}, session=None, caller=None),
    )
    with pytest.raises(Refused) as caught:
        await amazon_identity.delete_identities(ask)
    assert caught.value.code == "InvalidParameterException"
