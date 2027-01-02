"""The mail of the codes: a link to reset a password, verify an email, or sign in with an email.

The mail goes through the app's own sender, which the server gives to `set_sender` at start.
It is sent only when `IDENTITY_GOOGLE_EMAIL` is on and a sender is set; otherwise the call is
refused with a sentence, and the code is not made in the first place.
"""

from urllib.parse import urlencode

from app.cloud.auth import public_url
from app.cloud.call import Refused
from app.cloud.identity.settings_google import IdentityGoogleSettings
from app.config import Settings
from app.platforms.email import Email, Sender

SENDER: Sender | None = None
SUBJECTS = {
    "PASSWORD_RESET": "Reset your password",
    "VERIFY_EMAIL": "Confirm your email address",
    "EMAIL_SIGNIN": "Your sign-in link",
    "VERIFY_AND_CHANGE_EMAIL": "Confirm your new email address",
    "RECOVER_EMAIL": "Undo the change to your email address",
}
MODES = {
    "PASSWORD_RESET": "resetPassword",
    "VERIFY_EMAIL": "verifyEmail",
    "EMAIL_SIGNIN": "signIn",
    "VERIFY_AND_CHANGE_EMAIL": "verifyAndChangeEmail",
    "RECOVER_EMAIL": "recoverEmail",
}
OFF = "Mail is off here: the codes are not sent. Use the admin call that returns the link."


def set_sender(sender: Sender | None) -> None:
    """Called once by the server's start, with the app's own sender or None."""
    global SENDER
    SENDER = sender


def link_for(settings: Settings, mode: str, code: str, api_key: str, lang: str = "en") -> str:
    """The address the mail carries. It is our own address unless the settings name another."""
    base = (
        IdentityGoogleSettings().identity_google_link_base
        or f"{public_url(settings)}/__/auth/action"
    )
    query = urlencode({"mode": MODES[mode], "oobCode": code, "apiKey": api_key, "lang": lang})
    return f"{base.rstrip('/')}?{query}"


async def send(settings: Settings, to: str, request_type: str, link: str) -> None:
    """Sends the mail. Raises Refused when the mail is off or no sender is set."""
    if not IdentityGoogleSettings().identity_google_email:
        raise Refused("OPERATION_NOT_ALLOWED", OFF, 400)
    if SENDER is None:
        raise Refused(
            "OPERATION_NOT_ALLOWED", "No mail sender is set up here, so no code is sent.", 400
        )
    text = (
        f"Open this link to continue:\n\n{link}\n\nIf you did not ask for this, ignore this mail.\n"
    )
    mail = Email(sender=settings.email_from, to=to, subject=SUBJECTS[request_type], text=text)
    await SENDER.send(mail)
