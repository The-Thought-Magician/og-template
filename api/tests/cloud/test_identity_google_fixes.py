"""Faults fixed in the Google Identity Platform files, checked without a database: a fake session
stands in for the one the calls use. Nothing here needs the network or Postgres."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call, Refused
from app.cloud.identity import google, google_accounts, google_admin, google_lockout, google_routes
from app.cloud.identity.google_accounts import code_hash
from app.cloud.identity.google_projects import Ctx
from app.cloud.identity.settings_google import IdentityGoogleSettings
from app.cloud.identity.tables_google import (
    CloudIdentityAttempt,
    CloudIdentityCode,
    CloudIdentityProject,
    CloudIdentityUser,
)

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)


class Nested:
    """The savepoint of the fake: it does nothing on its own."""

    async def __aenter__(self) -> "Nested":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


class Result:
    def __init__(self, value: Any = None) -> None:
        self.value = value

    def scalar_one_or_none(self) -> Any:
        return self.value


class FakeSession:
    """Answers get by key (`gets` first, then `rows`), and execute with the queued results. The
    first `fail_flush` flushes raise an IntegrityError, as a second writer of the same row does."""

    def __init__(
        self,
        rows: dict[Any, Any] | None = None,
        results: list[Any] | None = None,
        gets: list[Any] | None = None,
        fail_flush: int = 0,
    ) -> None:
        self.rows = dict(rows or {})
        self.results = list(results or [])
        self.gets = list(gets or [])
        self.fail_flush = fail_flush
        self.added: list[Any] = []
        self.deleted: list[Any] = []
        self.statements: list[Any] = []

    async def get(self, model: Any, key: Any, with_for_update: bool = False) -> Any:
        del model, with_for_update
        if self.gets:
            return self.gets.pop(0)
        return self.rows.get(key)

    async def execute(self, statement: Any) -> Result:
        self.statements.append(statement)
        return self.results.pop(0) if self.results else Result(None)

    def begin_nested(self) -> Nested:
        return Nested()

    def add(self, row: Any) -> None:
        self.added.append(row)

    async def flush(self) -> None:
        if self.fail_flush:
            self.fail_flush -= 1
            raise IntegrityError("insert", {}, Exception("duplicate key"))

    async def delete(self, row: Any) -> None:
        self.deleted.append(row)


def _fake(**kwargs: Any) -> AsyncSession:
    """A FakeSession where the calls take a session; it only answers what the calls ask."""
    return cast(AsyncSession, FakeSession(**kwargs))


def _call(session: object) -> Call:
    return cast(Call, SimpleNamespace(session=session, now=NOW))


def _ctx(body: dict[str, Any], project: str = "p1") -> Ctx:
    route = google_routes.Route("admin_list", project=project, admin=True)
    row = CloudIdentityProject(project=project, api_key="AIzaKey", config={}, created_at=NOW)
    return Ctx(route=route, body=body, query={}, project=row, raw=b"")


def test_legacy_code_call_is_refused_not_answered() -> None:
    # It handed a reset code to anyone with the public API key, so it is refused for every method.
    for method in ("GET", "POST"):
        route = google_routes.resolve(
            method, "/identitytoolkit/v3/relyingparty/getOobConfirmationCode"
        )
        assert route.name == "refuse"
        assert route.reason == google_routes.REFUSED["legacy_code"]
    assert "key_link" not in google.HANDLERS


def test_valid_since_takes_ascii_digits_only() -> None:
    assert google_admin._seconds("1700000000") == 1700000000
    # "²" passes isdigit() but int() refuses it, which used to be a server error.
    with pytest.raises(Refused) as caught:
        google_admin._seconds("²")
    assert caught.value.code == "INVALID_ARGUMENT"


def test_page_size_takes_ascii_digits_only() -> None:
    call = _call(_fake())
    ctx = _ctx({})
    ctx.query["maxResults"] = "²"
    with pytest.raises(Refused) as caught:
        asyncio.run(google_admin.listing(call, ctx))
    assert caught.value.code == "INVALID_MAX_RESULTS"


def test_a_code_reaches_only_the_account_it_was_made_for() -> None:
    code = CloudIdentityCode(local_id="u1", email="old@example.com")
    moved = CloudIdentityUser(project="p1", local_id="u1", email="new@example.com")
    with pytest.raises(Refused) as caught:
        asyncio.run(google_accounts.user_of_code(_fake(rows={("p1", "u1"): moved}), "p1", code))
    assert caught.value.code == "INVALID_OOB_CODE"
    same = CloudIdentityUser(project="p1", local_id="u1", email="old@example.com")
    found = asyncio.run(google_accounts.user_of_code(_fake(rows={("p1", "u1"): same}), "p1", code))
    assert found is same


def test_a_code_without_an_account_is_refused() -> None:
    code = CloudIdentityCode(local_id=None, email="old@example.com")
    with pytest.raises(Refused) as caught:
        asyncio.run(google_accounts.user_of_code(_fake(), "p1", code))
    assert caught.value.code == "INVALID_OOB_CODE"


def test_a_new_address_is_not_taken_from_another_account() -> None:
    user = CloudIdentityUser(project="p1", local_id="u1", email="old@example.com")
    other = CloudIdentityUser(project="p1", local_id="u2", email="taken@example.com")
    with pytest.raises(Refused) as caught:
        asyncio.run(
            google_accounts.change_email(
                _fake(results=[Result(other)]), "p1", user, "taken@example.com"
            )
        )
    assert caught.value.code == "EMAIL_EXISTS"
    assert user.email == "old@example.com"
    # The account may keep an address it already holds, and may take a free one.
    asyncio.run(
        google_accounts.change_email(_fake(results=[Result(user)]), "p1", user, "x@example.com")
    )
    assert user.email == "x@example.com"


def test_a_reset_to_a_taken_address_is_refused_and_changes_nothing() -> None:
    code = "reset-code-1"
    row = CloudIdentityCode(
        code_hash=code_hash(code),
        project="p1",
        email="old@example.com",
        local_id="u1",
        request_type="VERIFY_AND_CHANGE_EMAIL",
        new_email="taken@example.com",
        created_at=NOW,
        expires_at=NOW + timedelta(hours=1),
        used_at=None,
    )
    user = CloudIdentityUser(project="p1", local_id="u1", email="old@example.com")
    other = CloudIdentityUser(project="p1", local_id="u2", email="taken@example.com")
    session = FakeSession(rows={code_hash(code): row, ("p1", "u1"): user}, results=[Result(other)])
    call = _call(session)
    ctx = _ctx({"oobCode": code, "newPassword": "a-long-password"})
    with pytest.raises(Refused) as caught:
        asyncio.run(google_accounts.reset_password(call, ctx))
    assert caught.value.code == "EMAIL_EXISTS"
    assert user.email == "old@example.com"


def test_removing_an_account_removes_the_codes_for_its_address() -> None:
    user = CloudIdentityUser(project="p1", local_id="u1", email="a@example.com")
    session = FakeSession(rows={("p1", "u1"): user})
    asyncio.run(google_accounts.remove_user(cast(AsyncSession, session), "p1", "u1"))
    sql = [
        str(s.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        for s in session.statements
    ]
    codes = [text for text in sql if "cloud_identity_codes" in text]
    assert len(codes) == 1
    assert "a@example.com" in codes[0]
    assert "'u1'" in codes[0]
    assert session.deleted == [user]


def test_a_second_writer_of_the_same_row_is_told_so() -> None:
    session = _fake(fail_flush=1)
    assert asyncio.run(google_accounts.add_once(session, object())) is False
    assert asyncio.run(google_accounts.add_once(session, object())) is True


def test_two_first_wrong_tries_at_once_are_both_counted() -> None:
    existing = CloudIdentityAttempt(
        project="p1", email="a@example.com", failures=4, window_start=NOW, locked_until=None
    )
    # The first read finds no row, the insert loses to the other writer, the second read finds it.
    session = _fake(gets=[None, existing], fail_flush=1)
    settings = IdentityGoogleSettings(identity_google_lock_tries=5, identity_google_lock_minutes=15)
    locked = asyncio.run(
        google_lockout.wrong(session, "p1", "a@example.com", NOW, settings=settings)
    )
    assert locked is True
    assert existing.failures == 0
    assert existing.locked_until == NOW + timedelta(minutes=15)


def test_two_first_set_ups_of_a_project_give_the_same_key() -> None:
    existing = CloudIdentityProject(project="p1", api_key="AIzaExisting", config={}, created_at=NOW)
    call = _call(_fake(gets=[None, existing], fail_flush=1))
    ctx = Ctx(
        route=google_routes.Route("initialize", project="p1", admin=True),
        body={},
        query={},
        project=None,
        raw=b"",
    )
    answer = asyncio.run(google_admin.initialize(call, ctx))
    assert answer["apiKey"] == "AIzaExisting"
