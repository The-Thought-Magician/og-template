"""The pages a person sees while signing in: the password, the second step, the consent and the
device code entry. Every value that comes from a request is escaped, and each page sends no-store
headers so that a code is never kept by a browser.
"""

import base64
import hashlib
from html import escape

from starlette.responses import HTMLResponse

STYLE = (
    "body{font-family:system-ui,sans-serif;max-width:26rem;"
    "margin:3rem auto;padding:0 1rem;color:#1b1b1b}"
    "label{display:block;margin:.8rem 0 .2rem}input{width:100%;padding:.5rem;box-sizing:border-box}"
    "button{margin-top:1rem;padding:.5rem 1rem}.error{color:#a40000}code{font-size:1.1rem}"
)
HEADERS = {
    "cache-control": "no-store",
    "pragma": "no-cache",
    "referrer-policy": "no-referrer",
    "x-frame-options": "DENY",
    "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; "
    "frame-ancestors 'none'",
}


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    html = (
        '<!DOCTYPE html><html><head><meta charset="utf-8">'
        f"<title>{escape(title)}</title><style>{STYLE}</style></head>"
        f"<body><h1>{escape(title)}</h1>{body}</body></html>"
    )
    return HTMLResponse(html, status, headers=HEADERS)


def _error(message: str) -> str:
    return f'<p class="error">{escape(message)}</p>' if message else ""


def _hidden(name: str, value: str) -> str:
    return f'<input type="hidden" name="{escape(name)}" value="{escape(value)}">'


# The one script of the form_post page. Its hash is the only script the page's header allows.
FORM_SCRIPT = "document.forms[0].submit();"


def form_post(action: str, values: dict[str, str]) -> HTMLResponse:
    """The answer of a form_post sign-in: a form that posts the result to the application's address.
    It submits itself; a button is there for a browser that runs no script."""
    fields = "".join(_hidden(name, value) for name, value in values.items())
    digest = base64.b64encode(hashlib.sha256(FORM_SCRIPT.encode()).digest()).decode()
    html = (
        '<!DOCTYPE html><html><head><meta charset="utf-8"><title>Signing in</title></head><body>'
        f'<form method="post" action="{escape(action)}">{fields}'
        '<noscript><button type="submit">Continue</button></noscript></form>'
        f"<script>{FORM_SCRIPT}</script></body></html>"
    )
    headers = dict(HEADERS) | {
        "content-security-policy": f"default-src 'none'; script-src 'sha256-{digest}'; "
        "frame-ancestors 'none'"
    }
    return HTMLResponse(html, 200, headers=headers)


def message(title: str, text: str, status: int = 200) -> HTMLResponse:
    """A page with one sentence and no form, for a refusal that cannot go back to the app."""
    return _page(title, f"<p>{escape(text)}</p>", status)


def password(action: str, pending: str, email: str, error: str = "") -> HTMLResponse:
    body = (
        f'<form method="post" action="{escape(action)}">'
        + _hidden("pending", pending)
        + _hidden("step", "password")
        + '<label for="upn">Email</label>'
        + f'<input id="upn" name="username" type="email" value="{escape(email)}" '
        'autocomplete="username">'
        + '<label for="pw">Password</label>'
        + '<input id="pw" name="password" type="password" autocomplete="current-password">'
        + '<button type="submit">Next</button></form>'
        + _error(error)
    )
    return _page("Sign in", body)


def second_step(
    action: str,
    pending: str,
    mode: str,
    secret_b32: str = "",
    mail_allowed: bool = False,
    error: str = "",
) -> HTMLResponse:
    """`mode` is "code" (an enrolled authenticator), or "enroll" (the secret is shown once to
    add)."""
    if mode == "enroll":
        intro = (
            "<p>Add this key to an authenticator app, then type the six digit code it shows.</p>"
            f"<p><code>{escape(secret_b32)}</code></p>"
        )
    else:
        intro = "<p>Type the six digit code from your authenticator app.</p>"
    form = (
        f'<form method="post" action="{escape(action)}">'
        + _hidden("pending", pending)
        + _hidden("step", "code")
        + '<label for="code">Code</label>'
        + '<input id="code" name="code" inputmode="numeric" autocomplete="one-time-code">'
        + '<button type="submit">Next</button></form>'
    )
    mail = ""
    if mail_allowed:
        mail = (
            f'<form method="post" action="{escape(action)}">'
            + _hidden("pending", pending)
            + _hidden("step", "mail")
            + '<button type="submit">Email me a code</button></form>'
        )
    return _page("Second step", intro + form + mail + _error(error))


def consent(action: str, pending: str, app_name: str, scopes: list[str]) -> HTMLResponse:
    items = "".join(f"<li>{escape(scope)}</li>" for scope in scopes)
    body = (
        f"<p><strong>{escape(app_name)}</strong> asks for:</p><ul>{items}</ul>"
        f'<form method="post" action="{escape(action)}">'
        + _hidden("pending", pending)
        + _hidden("step", "consent")
        + '<button name="allow" value="yes" type="submit">Allow</button> '
        + '<button name="allow" value="no" type="submit">Cancel</button></form>'
    )
    return _page("Allow access", body)


def device_entry(action: str, error: str = "") -> HTMLResponse:
    body = (
        f'<form method="post" action="{escape(action)}">'
        + '<label for="uc">Code from your device</label>'
        + '<input id="uc" name="user_code" autocomplete="off">'
        + '<button type="submit">Next</button></form>'
        + _error(error)
    )
    return _page("Enter the code", body)


def locked() -> HTMLResponse:
    return _page(
        "Too many tries", "<p>Too many wrong tries. Wait a while, then try again.</p>", 200
    )
