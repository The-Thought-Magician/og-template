"""The admin calls of a project: make, look up, list, change and remove accounts in bulk, make the
links of codes without mail, set the project's configuration and read its password policy.

Every call here runs with a Google key that covers the project (see google_projects). The
answers carry the fields that firebase-admin reads, and they are written the same way.
"""

import asyncio
import base64
import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.auth import passwords
from app.cloud.call import Call, Refused
from app.cloud.identity import google_accounts as accounts
from app.cloud.identity import google_mail as mail
from app.cloud.identity import google_values as v
from app.cloud.identity.google_projects import Ctx, new_api_key
from app.cloud.identity.google_routes import REFUSED
from app.cloud.identity.tables_google import CloudIdentityProject, CloudIdentityUser

MAX_LIST = 1000
MAX_LOOKUP = 100
MAX_BATCH = 1000
CLAIMS_MAX = 1000
LOCAL_ID = re.compile(r"^[A-Za-z0-9_.@:+-]{1,128}$")
PHONE = re.compile(r"^\+[1-9][0-9]{1,14}$")
MFA_STATES = frozenset({"STATE_UNSPECIFIED", "DISABLED", "ENABLED", "MANDATORY"})
# The config fields the admin may set. Others are refused by name.
CONFIG_FIELDS = frozenset(
    {"authorizedDomains", "signIn", "mfa", "passwordPolicyConfig", "autodeleteAnonymousUsers"}
)


def _list_of(body: dict[str, Any], name: str, limit: int) -> list[Any]:
    value = body.get(name)
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > limit:
        raise v.refusal("INVALID_ARGUMENT", f"{name} must be a list of at most {limit} items.")
    return value


def _local_id(raw: str | None) -> str | None:
    if raw is None:
        return None
    if not LOCAL_ID.match(raw):
        raise v.refusal("INVALID_LOCAL_ID", "The user id is not valid.")
    return raw


def _phone(raw: str | None) -> str | None:
    if raw is None:
        return None
    if not PHONE.match(raw):
        raise v.refusal(
            "INVALID_PHONE_NUMBER", "The phone number must be in E.164 form, like +15550001."
        )
    return raw


async def _by_phone(call: Call, project: str, phone: str) -> CloudIdentityUser | None:
    return (
        await call.session.execute(
            select(CloudIdentityUser).where(
                CloudIdentityUser.project == project, CloudIdentityUser.phone_number == phone
            )
        )
    ).scalar_one_or_none()


async def _check_free(
    call: Call, project: str, local_id: str | None, email: str | None, phone: str | None
) -> None:
    if local_id is not None and await call.session.get(CloudIdentityUser, (project, local_id)):
        raise v.refusal("DUPLICATE_LOCAL_ID", "The user id is already in use.")
    if email is not None and await accounts.user_by_email(call.session, project, email):
        raise v.refusal("EMAIL_EXISTS", "The email address is already in use.")
    if phone is not None and await _by_phone(call, project, phone):
        raise v.refusal("PHONE_NUMBER_EXISTS", "The phone number is already in use.")


async def _make(call: Call, project: str, body: dict[str, Any]) -> CloudIdentityUser:
    """One account from an admin body. Checked and written; raises Refused when it cannot be."""
    local_id = _local_id(v.text_of(body, "localId")) or v.new_local_id()
    email = v.email_of(v.text_of(body, "email"))
    phone = _phone(v.text_of(body, "phoneNumber"))
    password = v.text_of(body, "password")
    await _check_free(call, project, local_id, email, phone)
    user = CloudIdentityUser(
        project=project,
        local_id=local_id,
        email=email,
        email_verified=bool(v.flag_of(body, "emailVerified")),
        password_hash=(await asyncio.to_thread(passwords.hash, v.password_of(password)))
        if password is not None
        else None,
        display_name=v.text_of(body, "displayName"),
        photo_url=v.text_of(body, "photoUrl"),
        phone_number=phone,
        disabled=bool(v.flag_of(body, "disabled")),
        valid_since=0,
        custom_attributes={},
        created_at=call.now,
        password_updated_at=call.now if password is not None else None,
    )
    try:
        async with call.session.begin_nested():
            call.session.add(user)
            await call.session.flush()
    except IntegrityError:
        raise v.refusal("DUPLICATE_LOCAL_ID", "The user already exists.") from None
    return user


async def create(call: Call, ctx: Ctx) -> dict[str, Any]:
    assert ctx.project is not None
    user = await _make(call, ctx.project.project, ctx.body)
    return {"kind": "identitytoolkit#SignupNewUserResponse", "localId": user.local_id}


async def lookup(call: Call, ctx: Ctx) -> dict[str, Any]:
    assert ctx.project is not None
    project = ctx.project.project
    ids = _list_of(ctx.body, "localId", MAX_LOOKUP)
    emails = _list_of(ctx.body, "email", MAX_LOOKUP)
    phones = _list_of(ctx.body, "phoneNumber", MAX_LOOKUP)
    if len(ids) + len(emails) + len(phones) > MAX_LOOKUP:
        raise v.refusal("TOO_MANY_IDENTIFIERS", "Look up at most 100 accounts at a time.")
    found: list[CloudIdentityUser] = []
    for item in ids:
        row = await call.session.get(CloudIdentityUser, (project, str(item)))
        if row is not None:
            found.append(row)
    for item in emails:
        row = await accounts.user_by_email(call.session, project, str(item).lower())
        if row is not None:
            found.append(row)
    for item in phones:
        row = await _by_phone(call, project, str(item))
        if row is not None:
            found.append(row)
    if not found:
        return {"kind": "identitytoolkit#GetAccountInfoResponse"}
    return {
        "kind": "identitytoolkit#GetAccountInfoResponse",
        "users": [await _json(call, project, row) for row in _unique(found)],
    }


def _unique(rows: list[CloudIdentityUser]) -> list[CloudIdentityUser]:
    seen: dict[str, CloudIdentityUser] = {}
    for row in rows:
        seen.setdefault(row.local_id, row)
    return list(seen.values())


async def _json(call: Call, project: str, row: CloudIdentityUser) -> dict[str, Any]:
    factors = await accounts.factors_json(call.session, project, row.local_id)
    return v.user_json(row, factors)


def _token_of(raw: str | None) -> tuple[str, str] | None:
    """The project and the last id of a page, read from the token the listing gave out."""
    if raw is None:
        return None
    try:
        project, local_id = base64.urlsafe_b64decode(raw.encode()).decode().split("\n", 1)
    except (ValueError, UnicodeDecodeError):
        raise v.refusal("INVALID_PAGE_TOKEN", "The page token is not valid.") from None
    return project, local_id


async def listing(call: Call, ctx: Ctx) -> dict[str, Any]:
    assert ctx.project is not None
    project = ctx.project.project
    raw_max = ctx.query.get("maxResults", str(MAX_LIST))
    # ASCII digits only: int() fails on other characters that isdigit() accepts.
    if not raw_max.isascii() or not raw_max.isdigit() or not 1 <= int(raw_max) <= MAX_LIST:
        raise v.refusal("INVALID_MAX_RESULTS", f"maxResults is a number from 1 to {MAX_LIST}.")
    after = _token_of(ctx.query.get("nextPageToken"))
    start_after = after[1] if after and after[0] == project else ""
    rows = list(
        (
            await call.session.execute(
                select(CloudIdentityUser)
                .where(
                    CloudIdentityUser.project == project, CloudIdentityUser.local_id > start_after
                )
                .order_by(CloudIdentityUser.local_id)
                .limit(int(raw_max) + 1)
            )
        ).scalars()
    )
    page, more = rows[: int(raw_max)], len(rows) > int(raw_max)
    answer: dict[str, Any] = {
        "kind": "identitytoolkit#DownloadAccountResponse",
        "users": [await _json(call, project, row) for row in page],
    }
    if more and page:
        token = f"{project}\n{page[-1].local_id}".encode()
        answer["nextPageToken"] = base64.urlsafe_b64encode(token).decode()
    return answer


async def update(call: Call, ctx: Ctx) -> dict[str, Any]:
    assert ctx.project is not None
    project = ctx.project.project
    body = ctx.body
    local_id = _local_id(v.text_of(body, "localId")) or ""
    user = await call.session.get(CloudIdentityUser, (project, local_id))
    if user is None:
        raise v.refusal("USER_NOT_FOUND", "There is no user record for this id.")
    email = v.email_of(v.text_of(body, "email"))
    if email is not None and email != user.email:
        if await accounts.user_by_email(call.session, project, email) is not None:
            raise v.refusal("EMAIL_EXISTS", "The email address is already in use.")
        user.email, user.email_verified = email, False
    phone = _phone(v.text_of(body, "phoneNumber"))
    if phone is not None and phone != user.phone_number:
        if await _by_phone(call, project, phone) is not None:
            raise v.refusal("PHONE_NUMBER_EXISTS", "The phone number is already in use.")
        user.phone_number = phone
    password = v.text_of(body, "password")
    if password is not None:
        user.password_hash = await asyncio.to_thread(passwords.hash, v.password_of(password))
        user.password_updated_at = call.now
    for field, column in (("displayName", "display_name"), ("photoUrl", "photo_url")):
        value = v.text_of(body, field)
        if value is not None:
            setattr(user, column, value)
    flags = {"emailVerified": "email_verified", "disableUser": "disabled"}
    for field, column in flags.items():
        value = v.flag_of(body, field)
        if value is not None:
            setattr(user, column, value)
    if body.get("validSince") is not None:
        user.valid_since = _seconds(body["validSince"])
    if body.get("customAttributes") is not None:
        user.custom_attributes = _claims(v.text_of(body, "customAttributes") or "{}")
    _remove(user, body)
    await call.session.flush()
    return {"kind": "identitytoolkit#SetAccountInfoResponse", "localId": user.local_id}


def _seconds(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise v.refusal("INVALID_ARGUMENT", "validSince is a number of seconds.")
    if not str(value).isascii() or not str(value).isdigit():
        raise v.refusal("INVALID_ARGUMENT", "validSince is a number of seconds.")
    return int(value)


def _claims(raw: str) -> dict[str, Any]:
    if len(raw.encode()) > CLAIMS_MAX:
        raise v.refusal("CLAIMS_TOO_LARGE", f"Custom claims are at most {CLAIMS_MAX} bytes.")
    try:
        data = json.loads(raw)
    except ValueError:
        raise v.refusal("INVALID_CLAIMS", "Custom claims must be a JSON object.") from None
    if not isinstance(data, dict):
        raise v.refusal("INVALID_CLAIMS", "Custom claims must be a JSON object.")
    return data


def _remove(user: CloudIdentityUser, body: dict[str, Any]) -> None:
    fields = {
        "DISPLAY_NAME": "display_name",
        "PHOTO_URL": "photo_url",
        "PHONE_NUMBER": "phone_number",
    }
    for name in body.get("deleteAttribute") or []:
        if name not in fields:
            raise v.refusal(
                "INVALID_ARGUMENT", "deleteAttribute takes DISPLAY_NAME, PHOTO_URL or PHONE_NUMBER."
            )
        setattr(user, fields[name], None)
    for name in body.get("deleteProvider") or []:
        if name != "password":
            raise v.refusal(
                "OPERATION_NOT_ALLOWED", "Only the password sign-in can be removed here."
            )
        user.password_hash = None


async def delete(call: Call, ctx: Ctx) -> dict[str, Any]:
    assert ctx.project is not None
    local_id = v.text_of(ctx.body, "localId") or ""
    if await call.session.get(CloudIdentityUser, (ctx.project.project, local_id)) is None:
        raise v.refusal("USER_NOT_FOUND", "There is no user record for this id.")
    await accounts.remove_user(call.session, ctx.project.project, local_id)
    # The official admin SDK checks for this kind, and refuses an answer without it.
    return {"kind": "identitytoolkit#DeleteAccountResponse"}


async def batch_delete(call: Call, ctx: Ctx) -> dict[str, Any]:
    assert ctx.project is not None
    project = ctx.project.project
    errors = []
    for index, raw in enumerate(_list_of(ctx.body, "localIds", MAX_BATCH)):
        if not isinstance(raw, str):
            errors.append({"index": index, "message": "The user id must be a string."})
            continue
        if await call.session.get(CloudIdentityUser, (project, raw)) is None:
            errors.append({"index": index, "message": "USER_NOT_FOUND"})
            continue
        await accounts.remove_user(call.session, project, raw)
    return {"errors": errors} if errors else {}


async def batch_create(call: Call, ctx: Ctx) -> dict[str, Any]:
    assert ctx.project is not None
    project = ctx.project.project
    errors = []
    for index, item in enumerate(_list_of(ctx.body, "users", MAX_BATCH)):
        if not isinstance(item, dict):
            errors.append({"index": index, "message": "Each user must be an object."})
            continue
        if item.get("passwordHash") is not None:
            raise Refused("OPERATION_NOT_ALLOWED", REFUSED["import"], 400)
        try:
            await _make(call, project, item)
        except Refused as refused:
            errors.append({"index": index, "message": refused.code})
    return {"error": errors} if errors else {}


async def admin_link(call: Call, ctx: Ctx) -> dict[str, Any]:
    """The link of a code, for the admin to send itself. No mail is sent here."""
    assert ctx.project is not None
    project = ctx.project.project
    kind = v.text_of(ctx.body, "requestType") or ""
    if kind not in accounts.REQUEST_TYPES:
        raise v.refusal("INVALID_REQ_TYPE", "requestType is not one this server makes a link for.")
    email = v.email_of(v.text_of(ctx.body, "email"))
    if email is None:
        raise v.refusal("MISSING_EMAIL", "Send the email address.")
    user = await accounts.user_by_email(call.session, project, email)
    if user is None and kind in ("PASSWORD_RESET", "VERIFY_EMAIL", "VERIFY_AND_CHANGE_EMAIL"):
        raise v.refusal("EMAIL_NOT_FOUND", "There is no user record for this email.")
    new_email = None
    if kind == "VERIFY_AND_CHANGE_EMAIL":
        new_email = v.email_of(v.text_of(ctx.body, "newEmail"))
    local_id = user.local_id if user else None
    code = await accounts.new_code(call, project, email, kind, local_id, new_email)
    link = mail.link_for(call.settings, kind, code, ctx.project.api_key)
    return {
        "kind": "identitytoolkit#GetOobConfirmationCodeResponse",
        "email": email,
        "oobLink": link,
    }


async def initialize(call: Call, ctx: Ctx) -> dict[str, Any]:
    """Sets the project up, once. Called again, it gives back what is there."""
    project = ctx.route.project or ""
    row = await call.session.get(CloudIdentityProject, project)
    if row is None:
        row = CloudIdentityProject(
            project=project, api_key=new_api_key(), config={}, created_at=call.now
        )
        if not await accounts.add_once(call.session, row):
            # Another call set the project up first: give back that one.
            row = await call.session.get(CloudIdentityProject, project)
        assert row is not None
    return {
        "kind": "identitytoolkit#InitializeAuthResponse",
        "name": f"projects/{project}",
        "apiKey": row.api_key,
    }


async def get_config(call: Call, ctx: Ctx) -> dict[str, Any]:
    del call
    assert ctx.project is not None
    row = ctx.project
    return {**row.config, "name": f"projects/{row.project}/config", "apiKey": row.api_key}


async def update_config(call: Call, ctx: Ctx) -> dict[str, Any]:
    assert ctx.project is not None
    row = ctx.project
    mask = ctx.query.get("updateMask")
    fields = [name for name in (mask or "").split(",") if name] if mask else list(ctx.body)
    config = dict(row.config)
    for field in fields:
        if field not in CONFIG_FIELDS:
            raise Refused(
                "OPERATION_NOT_ALLOWED", f"The config field {field} is not built here.", 400
            )
        if field not in ctx.body:
            config.pop(field, None)
            continue
        config[field] = _config_value(field, ctx.body[field])
    row.config = config
    await call.session.flush()
    return {**config, "name": f"projects/{row.project}/config", "apiKey": row.api_key}


def _config_value(field: str, value: Any) -> Any:
    if field == "authorizedDomains":
        if not isinstance(value, list) or len(value) > 100:
            raise v.refusal(
                "INVALID_ARGUMENT", "authorizedDomains is a list of up to 100 host names."
            )
        if not all(isinstance(domain, str) for domain in value):
            raise v.refusal("INVALID_ARGUMENT", "authorizedDomains holds host names only.")
        return value
    if field == "autodeleteAnonymousUsers":
        if not isinstance(value, bool):
            raise v.refusal("INVALID_ARGUMENT", "autodeleteAnonymousUsers is true or false.")
        return value
    if not isinstance(value, dict):
        raise v.refusal("INVALID_ARGUMENT", f"{field} is an object.")
    if field == "mfa" and value.get("state", "STATE_UNSPECIFIED") not in MFA_STATES:
        raise v.refusal("INVALID_ARGUMENT", "mfa.state is not one of the cloud's states.")
    return value


async def password_policy(call: Call, ctx: Ctx) -> dict[str, Any]:
    """The policy this server keeps: the length only. The enforcement state says OFF, because no
    other rule is checked here."""
    del call
    assert ctx.project is not None
    return {
        "enforcementState": "OFF",
        "schemaVersion": 1,
        "customStrengthOptions": {
            "minPasswordLength": v.PASSWORD_MIN,
            "maxPasswordLength": v.PASSWORD_MAX,
            "containsLowercaseCharacter": False,
            "containsUppercaseCharacter": False,
            "containsNumericCharacter": False,
            "containsNonAlphanumericCharacter": False,
        },
        "allowedNonAlphanumericCharacters": [],
        "forceUpgradeOnSignin": False,
    }
