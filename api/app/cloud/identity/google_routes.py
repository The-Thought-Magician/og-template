"""Which call an address and method are. The addresses of the client calls carry no project; the
API key in `?key=` names it. The admin calls carry the project in the path.

A call that is known but not built gets a `refuse` route with the sentence that says so. A call
that is not known at all gets NOT_FOUND. Nothing from the address goes into a query or a file.
"""

import re
from dataclasses import dataclass

from app.cloud.call import Refused

PROJECT = r"[A-Za-z0-9._-]{1,255}"
ADMIN_ACCOUNTS = re.compile(rf"^/v1/projects/({PROJECT})/accounts(?::([A-Za-z]+))?$")
ADMIN_PROJECT = re.compile(
    rf"^/v2/projects/({PROJECT})/"
    r"(config|identityPlatform:initializeAuth|tenants(?:/.*)?|oauthIdpConfigs(?:/.*)?"
    r"|defaultSupportedIdpConfigs(?:/.*)?|inboundSamlConfigs(?:/.*)?)$"
)
CLAIMED = re.compile(
    r"^/(v1/accounts:|v1/token$|v2/accounts[:/]|v2/passwordPolicy$|v2/recaptchaConfig$"
    rf"|v2/defaultSupportedIdps$|v1/projects/{PROJECT}/accounts([:/]|$)"
    rf"|v2/projects/{PROJECT}/(config$|identityPlatform:|tenants|oauthIdpConfigs"
    rf"|defaultSupportedIdpConfigs|inboundSamlConfigs)"
    r"|identitytoolkit/v3/relyingparty/|robot/v1/metadata/(x509|jwk)/)"
)
V3_PREFIX = "/identitytoolkit/v3/relyingparty/"
X509_PATH = "/robot/v1/metadata/x509/securetoken@system.gserviceaccount.com"
JWK_PATH = "/robot/v1/metadata/jwk/securetoken@system.gserviceaccount.com"

# (method, address) to the name of the handler, for the calls that carry the API key.
CLIENT: dict[tuple[str, str], str] = {
    ("POST", "/v1/accounts:signUp"): "sign_up",
    ("POST", "/v1/accounts:signInWithPassword"): "sign_in_password",
    ("POST", "/v1/accounts:signInWithCustomToken"): "sign_in_custom",
    ("POST", "/v1/accounts:signInWithEmailLink"): "sign_in_link",
    ("POST", "/v1/accounts:lookup"): "lookup_self",
    ("POST", "/v1/accounts:update"): "update_self",
    ("POST", "/v1/accounts:delete"): "delete_self",
    ("POST", "/v1/accounts:sendOobCode"): "send_code",
    ("POST", "/v1/accounts:resetPassword"): "reset_password",
    ("POST", "/v1/accounts:createAuthUri"): "create_auth_uri",
    ("POST", "/v2/accounts/mfaEnrollment:start"): "mfa_enroll_start",
    ("POST", "/v2/accounts/mfaEnrollment:finalize"): "mfa_enroll_finish",
    ("POST", "/v2/accounts/mfaEnrollment:withdraw"): "mfa_withdraw",
    ("POST", "/v2/accounts/mfaSignIn:start"): "mfa_sign_in_start",
    ("POST", "/v2/accounts/mfaSignIn:finalize"): "mfa_sign_in_finish",
    ("POST", "/v1/token"): "refresh_token",
    ("GET", "/v2/passwordPolicy"): "password_policy",
    ("GET", X509_PATH): "certificates",
    ("GET", JWK_PATH): "jwks",
}
# The legacy relyingparty names of the v3 API, for the same handlers. Their bodies are the same.
V3: dict[tuple[str, str], str] = {
    ("POST", "signupNewUser"): "sign_up",
    ("POST", "verifyPassword"): "sign_in_password",
    ("POST", "verifyCustomToken"): "sign_in_custom",
    ("POST", "emailLinkSignin"): "sign_in_link",
    ("POST", "getAccountInfo"): "lookup_self",
    ("POST", "setAccountInfo"): "update_self",
    ("POST", "deleteAccount"): "delete_self",
    ("POST", "resetPassword"): "reset_password",
    ("POST", "createAuthUri"): "create_auth_uri",
}
# The admin calls, by the action after the colon. "" is the create call.
ADMIN: dict[tuple[str, str], str] = {
    ("POST", ""): "admin_create",
    ("POST", "lookup"): "admin_lookup",
    ("GET", "batchGet"): "admin_list",
    ("POST", "update"): "admin_update",
    ("POST", "delete"): "admin_delete",
    ("POST", "batchDelete"): "admin_batch_delete",
    ("POST", "batchCreate"): "admin_batch_create",
    ("POST", "sendOobCode"): "admin_link",
}
PROJECT_CALLS: dict[tuple[str, str], str] = {
    ("GET", "config"): "get_config",
    ("PATCH", "config"): "update_config",
    ("POST", "identityPlatform:initializeAuth"): "initialize",
}
REFUSED = {
    "idp": "Sign-in with another company's account (OAuth, SAML, OIDC) is not built here.",
    "phone": "Phone numbers and SMS codes are not built here: use e-mail or an authenticator app.",
    "tenant": "Tenants (several sign-in groups in one project) are not built here.",
    "query": "Searching accounts by a filter is not built here: list them, or look one up by id.",
    "recaptcha": "reCAPTCHA settings are not built here: send no captcha token.",
    "revoke": "Revoking provider tokens is not built here.",
    "idps": "The default list of identity providers is not built here.",
    "import": "Importing and exporting a whole set of accounts is not built here.",
    "keys": "The public keys of the sign-in cookies are not built here.",
    "legacy_code": (
        "The legacy call that hands out a code is not built here: codes go by mail, "
        "or an admin gets the link with an admin key."
    ),
    "blocking": "Blocking functions are not built here.",
}
# The legacy names that are known but not built, with the REFUSED key that says why.
V3_REFUSED = {
    "downloadAccount": "import",
    "uploadAccount": "import",
    "publicKeys": "keys",
    "setProjectConfig": "blocking",
    "getProjectConfig": "blocking",
    "getOobConfirmationCode": "legacy_code",
}


@dataclass(frozen=True)
class Route:
    name: str
    # The project named in the address, for the admin calls. None for the client calls.
    project: str | None = None
    admin: bool = False
    # For `refuse`: the sentence the caller reads.
    reason: str = ""


def claims(raw_path: str) -> bool:
    """Whether the address is one of Identity Platform's. Called before the other clouds' tests
    are asked, so it must be exact."""
    return CLAIMED.match(raw_path) is not None


def _refuse(reason: str) -> Route:
    return Route("refuse", reason=reason)


def resolve(method: str, raw_path: str) -> Route:
    """The route of a call. Raises Refused with NOT_FOUND for an address that is not one of ours."""
    if raw_path.startswith(V3_PREFIX):
        action = raw_path[len(V3_PREFIX) :]
        if action in V3_REFUSED:
            return _refuse(REFUSED[V3_REFUSED[action]])
        name = V3.get((method, action))
        if name is None:
            raise Refused("NOT_FOUND", "No call of this name is made here.", 404)
        return Route(name)
    found = ADMIN_ACCOUNTS.match(raw_path)
    if found:
        # The search is known but not built, so it is refused with its sentence, not NOT_FOUND.
        if (method, found.group(2)) == ("POST", "query"):
            return _refuse(REFUSED["query"])
        name = ADMIN.get((method, found.group(2) or ""))
        if name is None:
            raise Refused("NOT_FOUND", "No call of this name is made here.", 404)
        return Route(name, project=found.group(1), admin=True)
    found = ADMIN_PROJECT.match(raw_path)
    if found:
        return _project_route(method, found.group(1), found.group(2))
    if (method, raw_path) in CLIENT:
        return Route(CLIENT[(method, raw_path)])
    return _other(method, raw_path)


def _project_route(method: str, project: str, rest: str) -> Route:
    if rest.startswith("tenants"):
        return _refuse(REFUSED["tenant"])
    if rest.startswith(("oauthIdpConfigs", "defaultSupportedIdpConfigs", "inboundSamlConfigs")):
        return _refuse(REFUSED["idp"])
    name = PROJECT_CALLS.get((method, rest))
    if name is None:
        raise Refused("NOT_FOUND", "No call of this name is made here.", 404)
    return Route(name, project=project, admin=True)


def _other(method: str, raw_path: str) -> Route:
    if raw_path == "/v1/accounts:signInWithIdp" and method == "POST":
        return _refuse(REFUSED["idp"])
    if raw_path == "/v1/accounts:signInWithPhoneNumber" and method == "POST":
        return _refuse(REFUSED["phone"])
    if raw_path == "/v2/accounts:revokeToken" and method == "POST":
        return _refuse(REFUSED["revoke"])
    if raw_path == "/v2/recaptchaConfig" and method == "GET":
        return _refuse(REFUSED["recaptcha"])
    if raw_path == "/v2/defaultSupportedIdps" and method == "GET":
        return _refuse(REFUSED["idps"])
    raise Refused("NOT_FOUND", "No call of this name is made here.", 404)
