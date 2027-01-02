"""Which scopes a sign-in may ask for, and which audience its access token gets.

The sign-in knows two kinds of scope: the OpenID ones (openid, profile, email, offline_access), and
Microsoft Graph's (the full Graph address, or a short name such as `User.Read`). Any other scope is
refused with `invalid_scope`. A sign-in with a Graph scope gets a Graph token; one without gets a
token for the application itself.
"""

import re

from app.cloud.identity.azure_token import GRAPH_AUDIENCE

OPENID = frozenset({"openid", "profile", "email", "offline_access"})
GRAPH_URL = "https://graph.microsoft.com/"
SHORT_GRAPH = re.compile(r"[A-Za-z]+\.[A-Za-z.]+")
MAX_SCOPES = 32


def parse(text: str | None) -> list[str] | None:
    """The scopes of a space-separated text, or None when one is not allowed here."""
    scopes = sorted(set((text or "").split()))
    if not scopes or len(scopes) > MAX_SCOPES:
        return None
    for scope in scopes:
        if scope in OPENID or (scope.startswith(GRAPH_URL) and len(scope) > len(GRAPH_URL)):
            continue
        if SHORT_GRAPH.fullmatch(scope):
            continue
        return None
    return scopes


def is_openid(scope: str) -> bool:
    return scope in OPENID


def audience(scopes: list[str]) -> str | None:
    """Graph when any scope is Graph's; None means the token is for the application itself."""
    return GRAPH_AUDIENCE if any(not is_openid(scope) for scope in scopes) else None


def text_of(scopes: list[str]) -> str:
    return " ".join(scopes)
