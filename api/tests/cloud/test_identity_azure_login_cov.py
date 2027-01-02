"""The browser sign-in of a person, step by step, through the sign-in's own addresses: the authorize
request is checked and answered (or sent back with the error), the password, the authenticator
code or a mail code, the lock after wrong tries, the consent, and the one-time code that the
application trades for tokens. Each wrong or late step is answered with the page that says so."""

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import pytest
from pwdlib.hashers.argon2 import Argon2Hasher
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.auth import passwords
from app.cloud import auth
from app.cloud.identity import azure_pages
from app.cloud.identity.tables_azure import EntraUser
from app.cloud.identity.tables_azure_signin import EntraConsent, EntraSignInState
from app.config import Settings

from . import identity_azure_support as shared
from .identity_azure_support import (
    NOW,
    PASSWORD,
    REDIRECT,
    UPN,
    VERIFIER,
    authorize,
    authorize_path,
    data,
    make_app,
    make_user,
    pending_of,
    post_form,
    query_of,
    settings_on,
    shown_secret,
    text_of,
    totp_now,
)

session = shared.session  # the database session of the helpers, as a fixture


@dataclass
class Outbox:
    """A mail sender that keeps the mails, or fails every send when it is asked to."""

    fail: bool = False
    sent: list[Any] = field(default_factory=list)

    async def send(self, mail: Any) -> None:
        if self.fail:
            raise RuntimeError("no route to the mail server")
        self.sent.append(mail)


@pytest.fixture(autouse=True)
def sign_in_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """The sign-in reads its own settings from the environment: three tries lock for 15 minutes,
    the second step is on, and mail codes are off unless a test turns them on."""
    monkeypatch.setenv("IDENTITY_AZURE_LOCK_TRIES", "3")
    monkeypatch.setenv("IDENTITY_AZURE_LOCK_MINUTES", "15")
    monkeypatch.setenv("IDENTITY_AZURE_SECOND_STEP", "true")
    monkeypatch.setenv("IDENTITY_AZURE_EMAIL", "false")
    monkeypatch.setenv("IDENTITY_AZURE_CODE_MINUTES", "10")


def _path(settings: Settings) -> str:
    return authorize_path(auth.azure_tenant(settings))


async def _password(
    session: AsyncSession,
    settings: Settings,
    pending: str,
    password: str = PASSWORD,
    now: datetime = NOW,
    username: str = UPN,
    mailer: Any = None,
) -> Response:
    fields = {"pending": pending, "step": "password", "username": username, "password": password}
    return await post_form(session, settings, _path(settings), fields, now, mailer)


async def _code(
    session: AsyncSession,
    settings: Settings,
    pending: str,
    code: str,
    now: datetime = NOW,
    step: str = "code",
    mailer: Any = None,
) -> Response:
    fields = {"pending": pending, "step": step, "code": code}
    return await post_form(session, settings, _path(settings), fields, now, mailer)


async def _consent(
    session: AsyncSession, settings: Settings, pending: str, allow: str = "yes", now: datetime = NOW
) -> Response:
    fields = {"pending": pending, "step": "consent", "allow": allow}
    return await post_form(session, settings, _path(settings), fields, now)


async def _exchange(session: AsyncSession, settings: Settings, app_id: str, code: str) -> Response:
    """The application trades its one-time code and its verifier for the tokens."""
    fields = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": REDIRECT,
        "client_id": app_id,
        "code_verifier": VERIFIER,
    }
    path = f"/{auth.azure_tenant(settings)}/oauth2/v2.0/token"
    return await post_form(session, settings, path, fields)


async def _enrolled_sign_in(session: AsyncSession, settings: Settings, app_id: str) -> str:
    """A first sign-in that makes the authenticator and gives consent; returns the secret of the
    authenticator."""
    page = await authorize(session, settings, app_id)
    page = await _password(session, settings, pending_of(page))
    secret = shown_secret(page)
    consent = await _code(session, settings, pending_of(page), totp_now(secret))
    final = await _consent(session, settings, pending_of(consent))
    assert final.status_code == 302
    return secret


async def test_an_authorize_request_for_a_known_app_shows_the_password_page(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    page = await authorize(session, settings, app["appId"])
    assert page.status_code == 200
    assert 'name="username"' in text_of(page)
    assert pending_of(page)


async def test_an_unknown_client_is_shown_a_page_not_sent_anywhere(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    page = await authorize(session, settings, "no-such-client")
    assert page.status_code == 400
    assert "not known on this server" in text_of(page)


async def test_an_unregistered_redirect_address_is_shown_a_page(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    page = await authorize(session, settings, app["appId"], redirect_uri="https://evil.test/cb")
    assert page.status_code == 400
    assert "not registered" in text_of(page)


async def test_an_unsupported_response_type_goes_back_with_an_error_and_no_state(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    back = await authorize(session, settings, app["appId"], response_type="token", state="")
    assert back.status_code == 302
    query = query_of(back.headers["location"])
    assert query == {
        "error": "unsupported_response_type",
        "error_description": "Only the code response type is built here.",
    }


async def test_a_response_mode_that_is_not_known_is_shown_a_page(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    page = await authorize(session, settings, app["appId"], response_mode="bogus")
    assert page.status_code == 400
    assert "response_mode must be" in text_of(page)


async def test_a_domain_hint_of_another_tenant_goes_back_with_invalid_request(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    back = await authorize(session, settings, app["appId"], domain_hint="another-tenant")
    assert back.status_code == 302
    assert query_of(back.headers["location"])["error"] == "invalid_request"


async def test_a_scope_that_is_not_given_goes_back_with_invalid_scope(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    back = await authorize(session, settings, app["appId"], scope="https://evil.test/x")
    assert query_of(back.headers["location"])["error"] == "invalid_scope"


async def test_the_pkce_method_must_be_s256(session: AsyncSession, settings: Settings) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    back = await authorize(session, settings, app["appId"], code_challenge_method="plain")
    assert query_of(back.headers["location"])["error"] == "invalid_request"


async def test_a_prompt_that_is_not_known_is_refused_and_prompt_none_needs_a_sign_in(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    unknown = await authorize(session, settings, app["appId"], prompt="bogus")
    assert query_of(unknown.headers["location"])["error"] == "invalid_request"
    silent = await authorize(session, settings, app["appId"], prompt="none")
    assert query_of(silent.headers["location"])["error"] == "login_required"


async def test_a_step_that_is_not_the_next_one_is_refused(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    page = await authorize(session, settings, app["appId"])
    wrong = await _consent(session, settings, pending_of(page))
    assert wrong.status_code == 400
    assert "not the next one" in text_of(wrong)


async def test_a_pending_state_that_is_garbled_is_refused(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    await make_app(session, settings)
    ended = await _password(session, settings, "not-a-token")
    assert ended.status_code == 400
    assert "This sign-in has ended" in text_of(ended)


async def test_a_pending_state_that_has_run_out_after_ten_minutes_is_refused(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    page = await authorize(session, settings, app["appId"])
    late = NOW + timedelta(minutes=11)
    ended = await _password(session, settings, pending_of(page), now=late)
    assert ended.status_code == 400
    assert "This sign-in has ended" in text_of(ended)


async def test_the_whole_browser_sign_in_gives_a_one_time_code_the_app_trades_for_tokens(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    page = await authorize(session, settings, app["appId"])
    page = await _password(session, settings, pending_of(page))
    assert "<code>" in text_of(page)
    consent = await _code(session, settings, pending_of(page), totp_now(shown_secret(page)))
    assert 'name="allow"' in text_of(consent)
    final = await _consent(session, settings, pending_of(consent))
    assert final.status_code == 302
    code = query_of(final.headers["location"])["code"]
    assert query_of(final.headers["location"])["state"] == "xyz"
    tokens = await _exchange(session, settings, app["appId"], code)
    assert tokens.status_code == 200
    assert data(tokens)["access_token"]


async def test_a_form_post_sign_in_ends_in_a_page_that_posts_the_code_to_the_app(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    page = await authorize(session, settings, app["appId"], response_mode="form_post")
    page = await _password(session, settings, pending_of(page))
    secret = shown_secret(page)
    consent = await _code(session, settings, pending_of(page), totp_now(secret))
    final = await _consent(session, settings, pending_of(consent))
    assert final.status_code == 200
    assert 'name="code"' in text_of(final)
    assert "location" not in final.headers


async def test_a_right_password_with_an_old_hash_stores_the_current_hash(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    user_id = await make_user(session, settings)
    user = await session.get(EntraUser, user_id)
    assert user is not None
    user.password_hash = Argon2Hasher(time_cost=1).hash(PASSWORD)
    await session.flush()
    page = await authorize(session, settings, app["appId"])
    await _password(session, settings, pending_of(page))
    stored = await session.get(EntraUser, user_id)
    assert stored is not None and stored.password_hash is not None
    assert passwords.verify_and_update(PASSWORD, stored.password_hash)[1] is None


async def test_a_disabled_account_is_refused_at_the_password_step(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    user_id = await make_user(session, settings)
    user = await session.get(EntraUser, user_id)
    assert user is not None
    user.account_enabled = False
    await session.flush()
    page = await authorize(session, settings, app["appId"])
    refused = await _password(session, settings, pending_of(page))
    assert refused.status_code == 403
    assert "This account is disabled" in text_of(refused)


async def test_with_the_second_step_off_the_password_goes_straight_to_consent(
    session: AsyncSession, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IDENTITY_AZURE_SECOND_STEP", "false")
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    page = await authorize(session, settings, app["appId"])
    consent = await _password(session, settings, pending_of(page))
    assert 'name="allow"' in text_of(consent)


async def test_a_signed_in_person_with_an_authenticator_is_asked_for_the_code_not_the_key(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    await _enrolled_sign_in(session, settings, app["appId"])
    again = await authorize(session, settings, app["appId"])
    page = await _password(session, settings, pending_of(again))
    assert "Type the six digit code" in text_of(page)
    assert "<code>" not in text_of(page)


async def test_a_wrong_first_code_shows_the_same_key_again_with_the_error(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    page = await authorize(session, settings, app["appId"])
    first = await _password(session, settings, pending_of(page))
    key = shown_secret(first)
    again = await _code(session, settings, pending_of(first), "000000")
    assert shown_secret(again) == key
    assert "The code is not right." in text_of(again)


async def test_a_code_that_is_not_six_digits_is_not_a_code(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    page = await authorize(session, settings, app["appId"])
    first = await _password(session, settings, pending_of(page))
    letters = await _code(session, settings, pending_of(first), "abcdef")
    assert "The code is not right." in text_of(letters)


async def test_a_person_disabled_before_the_code_is_refused(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    user_id = await make_user(session, settings)
    page = await authorize(session, settings, app["appId"])
    first = await _password(session, settings, pending_of(page))
    user = await session.get(EntraUser, user_id)
    assert user is not None
    user.account_enabled = False
    await session.flush()
    refused = await _code(session, settings, pending_of(first), totp_now(shown_secret(first)))
    assert refused.status_code == 403
    assert "disabled or gone" in text_of(refused)


async def test_wrong_codes_lock_the_person_and_the_lock_holds_even_for_a_right_code(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    page = await authorize(session, settings, app["appId"])
    first = await _password(session, settings, pending_of(page))
    secret = shown_secret(first)
    pending = pending_of(first)
    for _ in range(2):
        wrong = await _code(session, settings, pending, "000000")
        assert "The code is not right." in text_of(wrong)
    locked = await _code(session, settings, pending, "000000")
    assert text_of(locked) == text_of(azure_pages.locked())
    held = await _code(session, settings, pending, totp_now(secret))
    assert text_of(held) == text_of(azure_pages.locked())


async def test_a_wrong_code_once_enrolled_shows_the_code_page_with_the_error(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    await _enrolled_sign_in(session, settings, app["appId"])
    again = await authorize(session, settings, app["appId"])
    page = await _password(session, settings, pending_of(again))
    wrong = await _code(session, settings, pending_of(page), "000000")
    assert "The code is not right." in text_of(wrong)
    assert "Type the six digit code" in text_of(wrong)


async def test_a_mail_code_opens_the_second_step_once_and_is_then_removed(
    session: AsyncSession, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IDENTITY_AZURE_EMAIL", "true")
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    await _enrolled_sign_in(session, settings, app["appId"])
    outbox = Outbox()
    again = await authorize(session, settings, app["appId"])
    page = await _password(session, settings, pending_of(again), mailer=outbox)
    assert "Email me a code" in text_of(page)
    sent = await _code(session, settings, pending_of(page), "", step="mail", mailer=outbox)
    assert "A code was sent to your mail." in text_of(sent)
    assert len(outbox.sent) == 1
    mailed = re.search(r"code is (\d{6})", outbox.sent[0].text)
    assert mailed is not None
    # The person consented before, so the right mail code goes straight back to the application.
    back = await _code(session, settings, pending_of(sent), mailed.group(1))
    assert back.status_code == 302
    reused = await _code(session, settings, pending_of(sent), mailed.group(1))
    assert "The code is not right." in text_of(reused)


async def test_a_second_mail_code_inside_a_minute_is_refused_and_later_one_is_sent(
    session: AsyncSession, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IDENTITY_AZURE_EMAIL", "true")
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    await _enrolled_sign_in(session, settings, app["appId"])
    outbox = Outbox()
    again = await authorize(session, settings, app["appId"])
    page = await _password(session, settings, pending_of(again))
    first = await _code(session, settings, pending_of(page), "", step="mail", mailer=outbox)
    soon = await _code(session, settings, pending_of(first), "", step="mail", mailer=outbox)
    assert "A code was sent a moment ago" in text_of(soon)
    assert len(outbox.sent) == 1
    later = NOW + timedelta(seconds=61)
    again_later = await _code(
        session, settings, pending_of(first), "", now=later, step="mail", mailer=outbox
    )
    assert "A code was sent to your mail." in text_of(again_later)
    assert len(outbox.sent) == 2


async def test_a_mail_code_that_has_run_out_is_refused(
    session: AsyncSession, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IDENTITY_AZURE_EMAIL", "true")
    monkeypatch.setenv("IDENTITY_AZURE_CODE_MINUTES", "1")
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    await _enrolled_sign_in(session, settings, app["appId"])
    outbox = Outbox()
    again = await authorize(session, settings, app["appId"])
    page = await _password(session, settings, pending_of(again))
    sent = await _code(session, settings, pending_of(page), "", step="mail", mailer=outbox)
    mailed = re.search(r"code is (\d{6})", outbox.sent[0].text)
    assert mailed is not None
    late = NOW + timedelta(minutes=2)
    refused = await _code(session, settings, pending_of(sent), mailed.group(1), now=late)
    assert "The code is not right." in text_of(refused)


async def test_mail_codes_are_off_unless_the_setting_is_on(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    page = await authorize(session, settings, app["appId"])
    first = await _password(session, settings, pending_of(page))
    off = await _code(session, settings, pending_of(first), "", step="mail", mailer=Outbox())
    assert "Mail codes are off here." in text_of(off)


async def test_a_mail_that_cannot_be_sent_says_which_kind_of_error_it_was(
    session: AsyncSession, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IDENTITY_AZURE_EMAIL", "true")
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    await _enrolled_sign_in(session, settings, app["appId"])
    again = await authorize(session, settings, app["appId"])
    page = await _password(session, settings, pending_of(again))
    failed = await _code(
        session, settings, pending_of(page), "", step="mail", mailer=Outbox(fail=True)
    )
    assert "The code could not be sent (RuntimeError)." in text_of(failed)


async def test_a_refused_consent_goes_back_with_access_denied(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    page = await authorize(session, settings, app["appId"])
    first = await _password(session, settings, pending_of(page))
    consent = await _code(session, settings, pending_of(first), totp_now(shown_secret(first)))
    back = await _consent(session, settings, pending_of(consent), allow="no")
    assert back.status_code == 302
    assert query_of(back.headers["location"])["error"] == "access_denied"


async def test_an_existing_consent_goes_straight_back_and_a_prompt_asks_again(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    await make_user(session, settings)
    secret = await _enrolled_sign_in(session, settings, app["appId"])
    later = NOW + timedelta(seconds=60)
    again = await authorize(session, settings, app["appId"], now=later)
    page = await _password(session, settings, pending_of(again), now=later)
    back = await _code(session, settings, pending_of(page), totp_now(secret, later), now=later)
    assert back.status_code == 302
    assert "code" in query_of(back.headers["location"])
    # A code works once, so the next sign-in uses the next code (thirty seconds on).
    again_later = NOW + timedelta(seconds=120)
    asked = await authorize(session, settings, app["appId"], now=again_later, prompt="consent")
    page = await _password(session, settings, pending_of(asked), now=again_later)
    code = totp_now(secret, again_later)
    consent = await _code(session, settings, pending_of(page), code, now=again_later)
    assert 'name="allow"' in text_of(consent)


async def test_a_wider_scope_asks_for_consent_and_the_answer_widens_the_record(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    user_id = await make_user(session, settings)
    secret = await _enrolled_sign_in(session, settings, app["appId"])
    later = NOW + timedelta(seconds=60)
    wider = await authorize(session, settings, app["appId"], now=later, scope="openid profile")
    page = await _password(session, settings, pending_of(wider), now=later)
    consent = await _code(session, settings, pending_of(page), totp_now(secret, later), now=later)
    assert 'name="allow"' in text_of(consent)
    final = await _consent(session, settings, pending_of(consent), now=later)
    assert final.status_code == 302
    consent = await session.get(EntraConsent, (user_id, app["appId"]))
    assert consent is not None and consent.scope == "openid profile"


async def test_a_consent_from_a_person_who_is_gone_is_refused(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    app = await make_app(session, settings)
    user_id = await make_user(session, settings)
    page = await authorize(session, settings, app["appId"])
    first = await _password(session, settings, pending_of(page))
    consent = await _code(session, settings, pending_of(first), totp_now(shown_secret(first)))
    user = await session.get(EntraUser, user_id)
    assert user is not None
    user.account_enabled = False
    await session.flush()
    refused = await _consent(session, settings, pending_of(consent))
    assert refused.status_code == 403
    assert "disabled or gone" in text_of(refused)


async def test_a_wrong_code_is_counted_on_the_persons_sign_in_state(
    session: AsyncSession, settings: Settings
) -> None:
    """A wrong code counts one try on the person's own sign-in state."""
    settings = settings_on(settings)
    app = await make_app(session, settings)
    user_id = await make_user(session, settings)
    page = await authorize(session, settings, app["appId"])
    first = await _password(session, settings, pending_of(page))
    await _code(session, settings, pending_of(first), "000000")
    row = await session.scalar(select(EntraSignInState).where(EntraSignInState.user_id == user_id))
    assert row is not None and row.failures == 1


async def test_a_mail_code_still_opens_the_sign_in_when_no_authenticator_key_is_on_file(
    session: AsyncSession, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mail code does not need an authenticator: with no key on file (neither made nor pending),
    a code that was mailed still gets the person to consent."""
    monkeypatch.setenv("IDENTITY_AZURE_EMAIL", "true")
    settings = settings_on(settings)
    app = await make_app(session, settings)
    user_id = await make_user(session, settings)
    outbox = Outbox()
    page = await authorize(session, settings, app["appId"])
    first = await _password(session, settings, pending_of(page), mailer=outbox)
    row = await session.scalar(select(EntraSignInState).where(EntraSignInState.user_id == user_id))
    assert row is not None
    row.totp_pending = None
    await session.flush()
    sent = await _code(session, settings, pending_of(first), "", step="mail", mailer=outbox)
    assert "A code was sent to your mail." in text_of(sent)
    mailed = re.search(r"code is (\d{6})", outbox.sent[0].text)
    assert mailed is not None
    consent = await _code(session, settings, pending_of(sent), mailed.group(1))
    assert 'name="allow"' in text_of(consent)
