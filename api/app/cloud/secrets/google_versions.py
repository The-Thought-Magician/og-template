"""Google's secret versions: add, read, list, access, and change a version's state.

The secret's row is locked for every change, as in google_secrets.py.
"""

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from app.cloud import auth, secret_store
from app.cloud.call import Call, Refused
from app.cloud.secrets import google_filter
from app.cloud.secrets import google_path as p
from app.cloud.secrets import google_secrets as secrets
from app.cloud.secrets import google_values as v
from app.models import CloudSecret, CloudSecretVersion

DEFAULT_PAGE = secrets.DEFAULT_PAGE
MAX_PAGE = secrets.MAX_PAGE
VERSION_FIELDS = secrets.VERSION_FIELDS


async def add_version(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    body = p.body(call.request)
    p.only(body, frozenset({"payload"}))
    payload = body.get("payload")
    if not isinstance(payload, dict):
        raise v.bad("payload is required.")
    p.only(payload, frozenset({"data", "dataCrc32c"}))
    if "data" not in payload:
        raise v.bad("payload.data is required.")
    data = v.decode_data(payload["data"])
    if len(data) > v.MAX_DATA:
        raise v.bad("The payload is larger than 64 KiB.")
    given = payload.get("dataCrc32c")
    if given is not None and str(given) != str(v.crc32c(data)):
        raise v.bad("The payload's CRC32C does not match its data.")
    secret = await secrets.secret_of(
        call, caller, route, lock=True, permission="secretmanager.versions.add"
    )
    session = call.session
    last = await session.scalar(
        select(func.max(CloudSecretVersion.number)).where(CloudSecretVersion.secret_id == secret.id)
    )
    version = CloudSecretVersion(
        secret_id=secret.id,
        name=str((last or 0) + 1),
        number=(last or 0) + 1,
        value=None,
        state="ENABLED",
        labels={},
        settings={"client_checksum": given is not None},
        created_at=call.now,
    )
    session.add(version)
    await session.flush()
    version.value = secret_store.seal(
        auth.server_secret(call.settings), data, secret.id, version.id
    )
    secret.updated_at = call.now
    return v.version_json(version, secrets.secret_name(route.place.scope, secret.name), call.now)


def version_name(secret: CloudSecret, number: int) -> str:
    return f"{secrets.secret_name(secret.scope, secret.name)}/versions/{number}"


async def version_of(call: Call, secret: CloudSecret, ref: str | None) -> CloudSecretVersion:
    """The version a reference names: `latest`, a number, or an alias of this secret."""
    text = ref or ""
    number: int | None = None
    if text == "latest":
        found = await call.session.scalar(
            select(CloudSecretVersion)
            .where(CloudSecretVersion.secret_id == secret.id)
            .order_by(CloudSecretVersion.number.desc())
            .limit(1)
        )
        if found is None:
            raise v.missing(
                "SecretVersion", f"{secrets.secret_name(secret.scope, secret.name)}/versions/latest"
            )
        return found
    if text.isdigit() and int(text) >= 1:
        number = int(text)
    elif text in secret.settings.get("version_aliases", {}):
        number = int(secret.settings["version_aliases"][text])
    found = None
    if number is not None:
        found = await call.session.scalar(
            select(CloudSecretVersion).where(
                CloudSecretVersion.secret_id == secret.id, CloudSecretVersion.number == number
            )
        )
    if found is None:
        raise v.missing(
            "SecretVersion", f"{secrets.secret_name(secret.scope, secret.name)}/versions/{text}"
        )
    return found


async def get_version(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    secret = await secrets.secret_of(call, caller, route, lock=False)
    version = await version_of(call, secret, route.version)
    return v.version_json(version, secrets.secret_name(secret.scope, secret.name), call.now)


async def list_versions(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    query = p.query(call.request)
    secret = await secrets.secret_of(call, caller, route, lock=False)
    name = secrets.secret_name(secret.scope, secret.name)
    size = p.page_size(query, DEFAULT_PAGE, MAX_PAGE)
    match = google_filter.compile_filter(query.get("filter"))
    digest = secret_store.digest("versions", name, query.get("filter", ""))
    after = p.page_after(call, query, digest)
    base = [CloudSecretVersion.secret_id == secret.id]

    def keep(row: CloudSecretVersion) -> bool:
        return match is None or match(v.version_record(row, name, call.now))

    found, more = await secrets.scan(call, base, CloudSecretVersion, keep, size, after)
    result: dict[str, Any] = {"versions": [v.version_json(row, name, call.now) for row in found]}
    if more is not None:
        result["nextPageToken"] = p.page_token(call, digest, {"after": more})
    if match is None:
        result["totalSize"] = await call.session.scalar(select(func.count()).where(*base)) or 0
    return result


async def access_version(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    secret = await secrets.secret_of(call, caller, route, lock=False)
    version = await version_of(call, secret, route.version)
    name = version_name(secret, version.number)
    state = v.version_state(version, call.now)
    if state != "ENABLED":
        word = "destroyed" if state == "DESTROYED" else "disabled"
        raise Refused("FAILED_PRECONDITION", f"SecretVersion [{name}] is {word}.", 400)
    plain = secret_store.open_value(
        auth.server_secret(call.settings), version.value or b"", secret.id, version.id
    )
    return {
        "name": name,
        "payload": {"data": v.encode_data(plain), "dataCrc32c": str(v.crc32c(plain))},
    }


async def change_version(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    body = p.body(call.request)
    p.only(body, VERSION_FIELDS)
    secret = await secrets.secret_of(call, caller, route, lock=True)
    version = await version_of(call, secret, route.version)
    name = version_name(secret, version.number)
    secrets.check_etag(
        body.get("etag"), v.version_etag(version, v.version_state(version, call.now))
    )
    state = v.version_state(version, call.now)
    if state == "DESTROYED":
        raise Refused("FAILED_PRECONDITION", f"SecretVersion [{name}] is destroyed.", 400)
    if route.verb == "enable":
        version.state = "ENABLED"
        version.settings = {
            k: x for k, x in version.settings.items() if k != "scheduled_destroy_time"
        }
    elif route.verb == "disable":
        version.state = "DISABLED"
    else:
        _destroy(version, secret, call.now)
    return v.version_json(version, secrets.secret_name(secret.scope, secret.name), call.now)


def _destroy(version: CloudSecretVersion, secret: CloudSecret, now: datetime) -> None:
    """Gone at once, or, with versionDestroyTtl, disabled until the time comes."""
    ttl = int(secret.settings.get("version_destroy_ttl", 0))
    if ttl > 0:
        later = now + timedelta(microseconds=ttl // 1000)
        version.state = "DISABLED"
        version.settings = version.settings | {"scheduled_destroy_time": later.isoformat()}
        return
    version.state = "DESTROYED"
    version.value = None
    version.settings = version.settings | {"destroy_time": now.isoformat()}
