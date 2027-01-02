"""The sign-in pages of people, rendered as a browser reads them: each page has the form its step
needs, escapes every value that came from a request, and offers a mail code only when mail can be
sent. The pages are plain functions, so these tests need no database and no network.
"""

import base64
import hashlib
import re

from starlette.responses import Response

from app.cloud.identity import azure_pages


def _body(response: Response) -> str:
    return bytes(response.body).decode()


def test_the_code_step_asks_for_a_code_and_shows_no_key() -> None:
    """An enrolled person types the code from the app; no secret is shown on the page."""
    page = azure_pages.second_step("/a", "tok", "code")
    text = _body(page)
    assert "Type the six digit code from your authenticator app." in text
    assert "<code>" not in text
    assert 'name="step" value="code"' in text
    assert "Email me a code" not in text
    assert page.headers["cache-control"] == "no-store"


def test_the_enroll_step_shows_the_key_once_escaped_with_the_error_and_mail_option() -> None:
    page = azure_pages.second_step(
        '/a"b', "tok", "enroll", secret_b32="ABC<2", mail_allowed=True, error="Not right."
    )
    text = _body(page)
    assert "<code>ABC&lt;2</code>" in text
    assert 'action="/a&quot;b"' in text
    assert 'name="step" value="mail"' in text
    assert "Email me a code" in text
    assert '<p class="error">Not right.</p>' in text


def test_the_consent_page_names_the_app_and_each_scope_and_escapes_them() -> None:
    page = azure_pages.consent("/c", "tok", "<Shop>", ["openid", "User.Read"])
    text = _body(page)
    assert "<strong>&lt;Shop&gt;</strong> asks for:" in text
    assert "<li>openid</li><li>User.Read</li>" in text
    assert 'name="allow" value="yes"' in text
    assert 'name="allow" value="no"' in text
    assert 'name="step" value="consent"' in text


def test_the_device_entry_page_shows_its_error_only_when_it_has_one() -> None:
    clean = _body(azure_pages.device_entry("/d"))
    assert 'name="user_code"' in clean
    assert 'class="error"' not in clean
    wrong = _body(azure_pages.device_entry("/d", "That code is not known."))
    assert '<p class="error">That code is not known.</p>' in wrong


def test_a_message_page_escapes_its_sentence_and_keeps_its_status() -> None:
    page = azure_pages.message("Sign in", "<b>no</b>", 404)
    assert page.status_code == 404
    assert "&lt;b&gt;no&lt;/b&gt;" in _body(page)


def test_the_form_post_page_names_the_hash_of_its_one_script() -> None:
    """The page runs one script, and its header allows only that script's hash."""
    page = azure_pages.form_post("https://app.test/cb?x=1", {"code": "c<1>", "state": "s"})
    text = _body(page)
    assert 'action="https://app.test/cb?x=1"' in text
    assert 'name="code" value="c&lt;1&gt;"' in text
    assert "<script>document.forms[0].submit();</script>" in text
    digest = base64.b64encode(hashlib.sha256(azure_pages.FORM_SCRIPT.encode()).digest()).decode()
    found = re.search(r"script-src 'sha256-([^']+)'", page.headers["content-security-policy"])
    assert found is not None and found.group(1) == digest


def test_the_password_page_keeps_the_typed_email_and_shows_a_sentence() -> None:
    page = azure_pages.password(
        "/p", "tok", 'ann"@x.test', "The email or the password is not right."
    )
    text = _body(page)
    assert 'value="ann&quot;@x.test"' in text
    assert 'name="password" type="password"' in text
    assert "The email or the password is not right." in text
    assert 'class="error"' in text
