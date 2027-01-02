"""The Oracle mail and AI calls end to end, with the database, the mail sender, the AI provider and
the sign-in faked. No network, no database, no model.
"""

import contextlib
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import DataError

from app import ai as app_ai
from app.cloud import auth
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused, Request
from app.cloud.mailai import (
    amazon_common,
    amazon_mail,
    model_name,
    oracle,
    oracle_ai,
    oracle_mail,
    oracle_path,
)
from app.cloud.mailai.settings_oracle import OracleMailaiSettings
from app.cloud.mailai.tables_amazon import CloudMailSent
from app.platforms import PlatformError
from app.platforms.ai_text import Prompt, Reply, Tokens

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
SUBMIT = "/20220926/actions/submitEmail"
CHAT = "/20231130/actions/chat"
RAW = "/20220926/actions/submitRawEmail"
COMPARTMENT = "ocid1.compartment.oc1..aaaa"


def options(**changes: Any) -> OracleMailaiSettings:
    # _env_file=None: the tests never read a .env file.
    return OracleMailaiSettings(_env_file=None, **changes)  # type: ignore[call-arg]


def caller(**changes: Any) -> Caller:
    values: dict[str, Any] = {
        "key_id": "key-1",
        "queue_prefix": None,
        "group_prefix": None,
        "cloud": "oracle",
        "secret_prefix": None,
        "mail_prefix": "ops@",
        "ai_prefix": "cohere.",
        "ai_user_id": uuid4(),
    }
    values.update(changes)
    return Caller(**values)


def mail_body() -> dict[str, Any]:
    return {
        "sender": {
            "senderAddress": {"email": "ops@example.org", "name": "Ops"},
            "compartmentId": COMPARTMENT,
        },
        "recipients": {"to": [{"email": "ann@example.net"}]},
        "subject": "Hello",
        "bodyText": "Text.",
    }


def chat_body(model: str = "cohere.command-r") -> dict[str, Any]:
    return {
        "compartmentId": COMPARTMENT,
        "servingMode": {"servingType": "ON_DEMAND", "modelId": model},
        "chatRequest": {
            "apiFormat": "GENERIC",
            "messages": [{"role": "USER", "content": [{"type": "TEXT", "text": "Hi"}]}],
        },
    }


@dataclass
class FakeSession:
    rows: list[Any] = field(default_factory=list)
    users: dict[Any, Any] = field(default_factory=dict)

    def add(self, row: Any) -> None:
        self.rows.append(row)

    async def get(self, model: object, key: object) -> object:
        return self.users.get(key)


@dataclass
class FakeMailer:
    sent: list[Any] = field(default_factory=list)
    fail: bool = False

    async def send(self, email: Any) -> None:
        if self.fail:
            raise PlatformError("Fake", 500, "down")
        self.sent.append(email)


@pytest.fixture(autouse=True)
def no_database(monkeypatch: pytest.MonkeyPatch) -> None:
    """The lock and the 24-hour count are database calls: faked with a count of zero."""

    async def nothing(*_: object) -> None:
        return None

    async def none_sent(*_: object) -> int:
        return 0

    monkeypatch.setattr(amazon_common, "lock", nothing)
    monkeypatch.setattr(amazon_mail, "sent_in_window", none_sent)


def make_call(session: FakeSession, body: bytes, path: str = SUBMIT) -> Call:
    request = Request(
        method="POST",
        raw_path=path,
        query="",
        headers={},
        body=body,
        request_id="req-1",
    )
    settings = SimpleNamespace(ai_text_provider="fake")
    return Call(request, session, settings, NOW, None)  # type: ignore[arg-type]


# Email through the app's mail sender.


async def test_mail_is_refused_when_the_app_has_no_mail_sender() -> None:
    with pytest.raises(Refused) as caught:
        await oracle_mail.send(make_call(FakeSession(), b"{}"), caller(), None, options(), {})
    assert caught.value.code == "ServiceUnavailable"
    assert caught.value.status == 503


async def test_mail_from_another_address_is_refused() -> None:
    body = mail_body()
    body["sender"]["senderAddress"]["email"] = "someone@example.org"
    with pytest.raises(Refused) as caught:
        await oracle_mail.send(
            make_call(FakeSession(), b"{}"), caller(), FakeMailer(), options(), body
        )
    assert caught.value.status == 403
    assert caught.value.message == oracle_mail.NOT_YOURS


async def test_mail_from_a_key_without_a_prefix_is_refused() -> None:
    with pytest.raises(Refused) as caught:
        await oracle_mail.send(
            make_call(FakeSession(), b"{}"),
            caller(mail_prefix=None),
            FakeMailer(),
            options(),
            mail_body(),
        )
    assert caught.value.message == oracle_mail.NOT_YOURS


async def test_mail_over_the_daily_limit_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    async def two_sent(*_: object) -> int:
        return 2

    monkeypatch.setattr(amazon_mail, "sent_in_window", two_sent)
    mailer = FakeMailer()
    with pytest.raises(Refused) as caught:
        await oracle_mail.send(
            make_call(FakeSession(), b"{}"),
            caller(),
            mailer,
            options(cloud_mailai_oracle_send_a_day=2),
            mail_body(),
        )
    assert caught.value.code == "LimitExceeded"
    assert mailer.sent == []


async def test_a_mail_the_sender_refuses_is_not_recorded() -> None:
    session = FakeSession()
    with pytest.raises(Refused) as caught:
        await oracle_mail.send(
            make_call(session, b"{}"), caller(), FakeMailer(fail=True), options(), mail_body()
        )
    assert caught.value.status == 503
    assert session.rows == []


async def test_a_sent_mail_is_recorded_and_answered_with_its_ids() -> None:
    session = FakeSession()
    mailer = FakeMailer()
    call = make_call(session, b"{}")
    out = await oracle_mail.send(call, caller(), mailer, options(), mail_body())
    assert len(mailer.sent) == 1
    assert mailer.sent[0].sender == "Ops <ops@example.org>"
    assert mailer.sent[0].to == "ann@example.net"
    assert mailer.sent[0].subject == "Hello"
    (row,) = session.rows
    assert isinstance(row, CloudMailSent)
    assert (row.key_id, row.sent_at, row.message_id) == ("key-1", NOW, out["messageId"])
    assert out["suppressedRecipients"] == []
    assert out["envelopeId"] != out["messageId"]


# AI text through the app's provider and daily limits.


@dataclass
class FakeWriter:
    """The app's provider: it answers with the reply, or fails like an unreachable provider."""

    reply: Reply | None = None
    fail: bool = False

    async def answer(self, prompt: Prompt) -> Reply:
        if self.fail:
            raise PlatformError("fake")
        assert self.reply is not None
        return self.reply


@dataclass
class FakeTaken:
    """A request the app has taken: it answers through the provider."""

    reply: Reply | None = None
    fail: bool = False

    @property
    def writer(self) -> FakeWriter:
        return FakeWriter(self.reply, self.fail)


def fake_take(taken: FakeTaken, error: HTTPException | None = None) -> Any:
    async def take(session: Any, settings: Any, writer: Any, user: Any, team: Any) -> Any:
        if error is not None:
            raise error
        return taken

    return take


@pytest.fixture
def user_session() -> FakeSession:
    session = FakeSession()
    return session


async def test_chat_needs_the_app_provider(user_session: FakeSession) -> None:
    with pytest.raises(Refused) as caught:
        await oracle_ai.answer(make_call(user_session, b""), caller(), None, 4096, chat_body())
    assert caught.value.code == "ServiceUnavailable"
    assert caught.value.message == oracle_ai.NOT_SET


async def test_chat_for_a_model_the_key_may_not_use_is_refused(
    user_session: FakeSession,
) -> None:
    with pytest.raises(Refused) as caught:
        await oracle_ai.answer(
            make_call(user_session, b""),
            caller(),
            object(),  # type: ignore[arg-type]
            4096,
            chat_body("meta.llama"),
        )
    assert caught.value.status == 403


async def test_chat_needs_an_app_user_for_the_key(user_session: FakeSession) -> None:
    with pytest.raises(Refused) as caught:
        await oracle_ai.answer(
            make_call(user_session, b""),
            caller(ai_user_id=None),
            object(),  # type: ignore[arg-type]
            4096,
            chat_body(),
        )
    assert caught.value.message == oracle_ai.NO_USER


async def test_chat_for_a_gone_user_is_refused(user_session: FakeSession) -> None:
    with pytest.raises(Refused) as caught:
        await oracle_ai.answer(
            make_call(user_session, b""),
            caller(),
            object(),  # type: ignore[arg-type]
            4096,
            chat_body(),
        )
    assert caught.value.message == oracle_ai.GONE


async def test_chat_over_the_daily_limit_is_refused(
    monkeypatch: pytest.MonkeyPatch, user_session: FakeSession
) -> None:
    user = SimpleNamespace(id="u")
    mine = caller()
    user_session.users[mine.ai_user_id] = user
    monkeypatch.setattr(
        app_ai, "take", fake_take(FakeTaken(), HTTPException(429, "Used up for today."))
    )
    with pytest.raises(Refused) as caught:
        await oracle_ai.answer(
            make_call(user_session, b""),
            mine,
            object(),  # type: ignore[arg-type]
            4096,
            chat_body(),
        )
    assert caught.value.code == "TooManyRequests"
    assert caught.value.message == "Used up for today."


async def test_chat_refused_by_the_app_is_an_oracle_refusal(
    monkeypatch: pytest.MonkeyPatch, user_session: FakeSession
) -> None:
    mine = caller()
    user_session.users[mine.ai_user_id] = SimpleNamespace(id="u")
    monkeypatch.setattr(app_ai, "take", fake_take(FakeTaken(), HTTPException(403, "Owner only.")))
    with pytest.raises(Refused) as caught:
        await oracle_ai.answer(
            make_call(user_session, b""),
            mine,
            object(),  # type: ignore[arg-type]
            4096,
            chat_body(),
        )
    assert (caught.value.code, caught.value.status) == ("NotAuthorizedOrNotFound", 403)


async def test_chat_the_provider_does_not_answer_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, user_session: FakeSession
) -> None:
    mine = caller()
    user_session.users[mine.ai_user_id] = SimpleNamespace(id="u")
    taken = FakeTaken(fail=True)
    monkeypatch.setattr(app_ai, "take", fake_take(taken))
    with pytest.raises(Refused) as caught:
        await oracle_ai.answer(
            make_call(user_session, b""),
            mine,
            object(),  # type: ignore[arg-type]
            4096,
            chat_body(),
        )
    assert caught.value.status == 503
    assert caught.value.message == oracle_ai.UNAVAILABLE


async def test_a_chat_answer_names_the_model_of_the_provider(
    monkeypatch: pytest.MonkeyPatch, user_session: FakeSession
) -> None:
    mine = caller()
    user_session.users[mine.ai_user_id] = SimpleNamespace(id="u")
    taken = FakeTaken(reply=Reply("Hello.", Tokens(input=4, output=1), "end"))
    monkeypatch.setattr(app_ai, "take", fake_take(taken))
    monkeypatch.setattr(oracle_ai, "model_of", lambda provider: f"{provider}-model")
    out = await oracle_ai.answer(
        make_call(user_session, b""),
        mine,
        object(),  # type: ignore[arg-type]
        4096,
        chat_body(),
    )
    assert out["modelId"] == "fake-model"
    assert out["chatResponse"]["choices"][0]["message"]["content"][0]["text"] == "Hello."


def test_the_provider_model_is_read_from_its_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = SimpleNamespace(fake_model="the-model")
    loaded = SimpleNamespace(Settings=SimpleNamespace(read=lambda: settings))
    monkeypatch.setattr(model_name, "load", lambda feature, name: loaded)
    model_name.model_of.cache_clear()
    assert model_name.model_of("fake") == "the-model"
    model_name.model_of.cache_clear()
    settings.fake_model = ""
    assert model_name.model_of("fake") == ""
    model_name.model_of.cache_clear()


# The dispatcher: switches, method, sign-in and the answer's shape.


def signed(monkeypatch: pytest.MonkeyPatch, who: Caller) -> None:
    async def verified(call: Call) -> Caller:
        return who

    monkeypatch.setattr(auth, "oracle_caller", verified)


async def test_a_call_while_its_switch_is_off_is_refused(user_session: FakeSession) -> None:
    for path in (SUBMIT, CHAT):
        with pytest.raises(Refused) as caught:
            await oracle.answer(make_call(user_session, b"{}", path), None, None, options())
        assert caught.value.status == 503


async def test_a_get_is_refused_in_oracle_shape(user_session: FakeSession) -> None:
    call = make_call(user_session, b"", SUBMIT)
    get = Request(method="GET", raw_path=SUBMIT, query="", headers={}, body=b"", request_id="r")
    with pytest.raises(Refused) as caught:
        await oracle.answer(
            Call(get, user_session, call.settings, NOW, None),  # type: ignore[arg-type]
            None,
            None,
            options(cloud_mailai_oracle_send_enabled=True),
        )
    assert caught.value.status == 405


async def test_a_raw_mail_call_is_refused_with_a_sentence(user_session: FakeSession) -> None:
    call = make_call(user_session, b"", RAW)
    with pytest.raises(Refused) as caught:
        await oracle.answer(call, None, None, options(cloud_mailai_oracle_send_enabled=True))
    assert caught.value.status == 501
    assert caught.value.message == oracle_path.NOT_BUILT[RAW]


async def test_a_signed_mail_call_is_answered_in_oracle_shape(
    monkeypatch: pytest.MonkeyPatch, user_session: FakeSession
) -> None:
    signed(monkeypatch, caller())
    mailer = FakeMailer()
    call = make_call(user_session, json.dumps(mail_body()).encode())
    response = await oracle.answer(
        call, mailer, None, options(cloud_mailai_oracle_send_enabled=True)
    )
    assert response.status_code == 200
    assert response.headers["opc-request-id"] == "req-1"
    assert len(mailer.sent) == 1
    assert "messageId" in json.loads(bytes(response.body))


async def test_a_signed_chat_call_is_answered_in_oracle_shape(
    monkeypatch: pytest.MonkeyPatch, user_session: FakeSession
) -> None:
    mine = caller()
    user_session.users[mine.ai_user_id] = SimpleNamespace(id="u")
    signed(monkeypatch, mine)
    monkeypatch.setattr(app_ai, "take", fake_take(FakeTaken(reply=Reply("Yes.", None, "length"))))
    monkeypatch.setattr(oracle_ai, "model_of", lambda provider: "real-model")
    call = make_call(user_session, json.dumps(chat_body()).encode(), CHAT)
    response = await oracle.answer(
        call,
        None,
        object(),  # type: ignore[arg-type]
        options(cloud_mailai_oracle_ai_enabled=True),
    )
    body = json.loads(bytes(response.body))
    assert response.status_code == 200
    assert body["modelId"] == "real-model"
    assert body["chatResponse"]["choices"][0]["finishReason"] == "length"


# The entry point that reads the HTTP request.


class FakeHttp:
    def __init__(self, raw_path: str, body: bytes) -> None:
        self.scope = {"raw_path": raw_path.encode(), "query_string": b""}
        self.method = "POST"
        self.headers: dict[str, str] = {}
        self._body = body

    async def stream(self) -> AsyncIterator[bytes]:
        yield self._body


class FakeSessions:
    def __init__(self, session: FakeSession) -> None:
        self.session = session

    @contextlib.asynccontextmanager
    async def begin(self) -> AsyncIterator[FakeSession]:
        yield self.session


async def test_serve_answers_a_refusal_in_oracle_shape() -> None:
    response = await oracle.serve(
        FakeHttp(SUBMIT, b"{}"),  # type: ignore[arg-type]
        "req-9",
        FakeSessions(FakeSession()),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        None,
        None,
        options(),
    )
    assert response.status_code == 503
    assert response.headers["opc-request-id"] == "req-9"
    assert json.loads(bytes(response.body))["code"] == "ServiceUnavailable"


async def test_serve_hides_an_unexpected_error(monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(*_: object) -> None:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(oracle, "answer", broken)
    response = await oracle.serve(
        FakeHttp(SUBMIT, b"{}"),  # type: ignore[arg-type]
        "req-8",
        FakeSessions(FakeSession()),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        None,
        None,
        options(),
    )
    assert response.status_code == 500
    assert "secret detail" not in bytes(response.body).decode()


async def test_a_subject_with_a_line_break_is_refused_and_nothing_is_sent() -> None:
    session = FakeSession()
    mailer = FakeMailer()
    body = mail_body() | {"subject": "Hello\r\nBcc: x@example.net"}
    with pytest.raises(Refused) as caught:
        await oracle_mail.send(make_call(session, b"{}"), caller(), mailer, options(), body)
    assert caught.value.code == "InvalidParameter"
    assert mailer.sent == []
    assert session.rows == []


async def test_a_display_name_with_a_line_break_is_refused() -> None:
    body = mail_body()
    body["sender"]["senderAddress"]["name"] = "Ops\r\nBcc: x@example.net"
    with pytest.raises(Refused) as caught:
        oracle_mail.parse(body)
    assert caught.value.code == "InvalidParameter"


async def test_chat_with_no_model_name_is_refused_and_its_count_is_undone(
    monkeypatch: pytest.MonkeyPatch, user_session: FakeSession
) -> None:
    mine = caller()
    user_session.users[mine.ai_user_id] = SimpleNamespace(id="u")
    taken = FakeTaken(reply=Reply("Hello.", Tokens(input=4, output=1), "end"))
    monkeypatch.setattr(app_ai, "take", fake_take(taken))
    monkeypatch.setattr(oracle_ai, "model_of", lambda provider: "")
    with pytest.raises(Refused) as caught:
        await oracle_ai.answer(
            make_call(user_session, b""),
            mine,
            object(),  # type: ignore[arg-type]
            4096,
            chat_body(),
        )
    assert (caught.value.code, caught.value.status) == ("ServiceUnavailable", 503)
    assert "model answers" in caught.value.message


@pytest.mark.parametrize(
    ("status", "expected"),
    [(403, ("NotAuthorizedOrNotFound", 403)), (500, ("ServiceUnavailable", 503))],
)
async def test_the_apps_other_refusals_keep_their_meaning_in_oracle_shape(
    monkeypatch: pytest.MonkeyPatch,
    user_session: FakeSession,
    status: int,
    expected: tuple[str, int],
) -> None:
    mine = caller()
    user_session.users[mine.ai_user_id] = SimpleNamespace(id="u")
    error = HTTPException(status, "The app says no.")
    monkeypatch.setattr(app_ai, "take", fake_take(FakeTaken(), error))
    with pytest.raises(Refused) as caught:
        await oracle_ai.answer(
            make_call(user_session, b""),
            mine,
            object(),  # type: ignore[arg-type]
            4096,
            chat_body(),
        )
    assert (caught.value.code, caught.value.status) == expected


async def test_a_database_error_is_answered_as_a_bad_store(monkeypatch: pytest.MonkeyPatch) -> None:
    async def bad_store(*_args: Any) -> None:
        raise DataError("INSERT", {}, Exception("value"))

    monkeypatch.setattr(oracle, "answer", bad_store)
    response = await oracle.serve(
        FakeHttp(SUBMIT, b"{}"),  # type: ignore[arg-type]
        "req-9",
        FakeSessions(FakeSession()),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        None,
        None,
        options(),
    )
    assert response.status_code == 400
