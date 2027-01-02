"""Amazon's operations on values: put, get, batch get, the versions of a secret, their stage labels,
and random passwords. A value is encrypted with its secret and version, so a copied row does not
open, and a value is never logged or put in an error."""

import base64
import binascii
import secrets
import string as text_chars
import uuid
from collections.abc import Sequence

from app.cloud import secret_store
from app.cloud.call import Refused
from app.cloud.secrets.aws_common import (
    CURRENT,
    PREVIOUS,
    Ask,
    Body,
    Params,
    arn,
    epoch,
    expired_versions,
    flag,
    holder,
    invalid,
    live,
    not_found,
    number,
    page,
    page_position,
    reject,
    reject_rotation,
    secret_named,
    stages_of,
    string,
    strings,
    unsupported,
    versions_by_secret,
    visible,
)
from app.models import CloudSecret, CloudSecretVersion

# The largest value, in bytes, and its base64 length.
MAX_VALUE = 65536
MAX_BASE64 = 87384
Payload = tuple[str, bytes]


async def live_versions(ask: Ask, row: CloudSecret) -> list[CloudSecretVersion]:
    """The versions a read can see: deprecated ones past their time are gone."""
    found = await versions_by_secret(ask.session, [row])
    return visible(found[row.id], ask.now)


def payload(params: Params) -> Payload | None:
    """The value a call gives, as ("string" | "binary", bytes). None when it gives neither."""
    text = string(params, "SecretString", 1, MAX_VALUE, nul_ok=True)
    binary = string(params, "SecretBinary", 1, MAX_BASE64, nul_ok=True)
    if text is not None and binary is not None:
        raise unsupported("You must provide either SecretString or SecretBinary, but not both.")
    if text is not None:
        try:
            encoded = text.encode("utf-8")
        except UnicodeEncodeError:
            raise invalid("SecretString is not valid UTF-8 text.") from None
        # The limit counts bytes, as Amazon's does, not characters.
        if len(encoded) > MAX_VALUE:
            raise Refused("ValidationException", "SecretString is outside its allowed length.")
        return "string", encoded
    if binary is not None:
        try:
            raw = base64.b64decode(binary, validate=True)
        except (binascii.Error, ValueError):
            raise invalid("SecretBinary is not valid base64.") from None
        if not 1 <= len(raw) <= MAX_VALUE:
            raise Refused("ValidationException", "SecretBinary is outside its allowed length.")
        return "binary", raw
    return None


def same_value(ask: Ask, row: CloudSecret, version: CloudSecretVersion, data: Payload) -> bool:
    """Whether a version already holds this value, as a retried call would send it."""
    if version.value is None or version.settings.get("kind") != data[0]:
        return False
    plain = secret_store.open_value(ask.server, version.value, row.id, version.id)
    return plain == data[1]


def _strip(versions: Sequence[CloudSecretVersion], stage: str) -> None:
    """Takes a stage label off every version that has it."""
    for version in versions:
        stages = stages_of(version)
        if stage in stages:
            version.labels = {"stages": [s for s in stages if s != stage]}


def _give(version: CloudSecretVersion, stage: str) -> None:
    version.labels = {"stages": stages_of(version) + [stage]}


def _move_labels(versions: list[CloudSecretVersion], stages: Sequence[str]) -> None:
    """Moves each stage to the new version. When AWSCURRENT moves, the old current version
    becomes AWSPREVIOUS, as Amazon does."""
    for stage in stages:
        if stage != CURRENT:
            _strip(versions, stage)
            continue
        old = holder(versions, CURRENT)
        if old is not None:
            _strip(versions, PREVIOUS)
            _strip(versions, CURRENT)
            _give(old, PREVIOUS)


async def put_value(
    ask: Ask, row: CloudSecret, data: Payload, token: str | None, stages: Sequence[str]
) -> CloudSecretVersion:
    """Adds a version. A token that is already a version's id is a retry: the same value gives
    that version back, and another value is refused. Versions past their time are removed."""
    session = ask.session
    versions = (await versions_by_secret(session, [row]))[row.id]
    if token is not None:
        same = next((v for v in versions if v.name == token), None)
        if same is not None:
            if same_value(ask, row, same, data):
                return same
            raise Refused("ResourceExistsException", "A resource with the ID you requested exists.")
    _move_labels(versions, stages)
    number_next = max((v.number for v in versions), default=0) + 1
    version = CloudSecretVersion(
        secret_id=row.id,
        name=token or str(uuid.uuid4()),
        number=number_next,
        state="enabled",
        labels={"stages": list(stages)},
        settings={"kind": data[0]},
        created_at=ask.now,
    )
    session.add(version)
    await session.flush()
    version.value = secret_store.seal(ask.server, data[1], row.id, version.id)
    versions.append(version)
    for gone in expired_versions(versions, ask.now):
        await session.delete(gone)
    row.updated_at = ask.now
    await session.flush()
    return version


def not_found_version(key: str, value: str) -> Refused:
    return Refused(
        "ResourceNotFoundException",
        f"Secrets Manager can't find the specified secret value for {key}: {value}",
    )


def select_version(
    versions: Sequence[CloudSecretVersion], version_id: str | None, stage: str | None
) -> CloudSecretVersion:
    if version_id is not None:
        found = next((v for v in versions if v.name == version_id), None)
        if found is None:
            raise not_found_version("VersionId", version_id)
        if stage is not None and stage not in stages_of(found):
            raise unsupported("The VersionStage is not on the version given by VersionId.")
        return found
    label = stage or CURRENT
    found_stage = holder(versions, label)
    if found_stage is None:
        raise not_found_version("staging label", label)
    return found_stage


def value_body(ask: Ask, row: CloudSecret, version: CloudSecretVersion) -> Body:
    if version.value is None:
        raise not_found()
    data = secret_store.open_value(ask.server, version.value, row.id, version.id)
    body: Body = {
        "ARN": arn(ask.call, row.name, row.settings["suffix"]),
        "Name": row.name,
        "VersionId": version.name,
        "VersionStages": stages_of(version),
        "CreatedDate": epoch(version.created_at),
    }
    if version.settings.get("kind") == "binary":
        body["SecretBinary"] = base64.b64encode(data).decode()
    else:
        body["SecretString"] = data.decode("utf-8")
    return body


async def put_secret_value(ask: Ask) -> Body:
    params = ask.params
    reject(params, ("RotationToken",), reject_rotation())
    row = await secret_named(ask, _secret_id(params), lock=True)
    live(row)
    data = payload(params)
    if data is None:
        raise unsupported("You must provide either SecretString or SecretBinary.")
    token = string(params, "ClientRequestToken", 32, 64)
    stages = strings(params, "VersionStages", 1, 20) or [CURRENT]
    version = await put_value(ask, row, data, token, stages)
    return {
        "ARN": arn(ask.call, row.name, row.settings["suffix"]),
        "Name": row.name,
        "VersionId": version.name,
        "VersionStages": stages_of(version),
    }


def _secret_id(params: Params) -> str:
    secret_id = string(params, "SecretId", 1, 2048, required=True)
    assert secret_id is not None
    return secret_id


async def get_secret_value(ask: Ask) -> Body:
    params = ask.params
    row = await secret_named(ask, _secret_id(params))
    live(row)
    version_id = string(params, "VersionId", 32, 64)
    stage = string(params, "VersionStage", 1, 256)
    version = select_version(await live_versions(ask, row), version_id, stage)
    return value_body(ask, row, version)


async def update_version_stage(ask: Ask) -> Body:
    params = ask.params
    row = await secret_named(ask, _secret_id(params), lock=True)
    live(row)
    stage = string(params, "VersionStage", 1, 256, required=True)
    assert stage is not None
    remove_id = string(params, "RemoveFromVersionId", 32, 64)
    move_id = string(params, "MoveToVersionId", 32, 64)
    if remove_id is None and move_id is None:
        raise invalid("Give MoveToVersionId or RemoveFromVersionId.")
    versions = await live_versions(ask, row)
    by_name = {v.name: v for v in versions}
    if remove_id is not None:
        old = by_name.get(remove_id)
        if old is None:
            raise not_found_version("VersionId", remove_id)
        if stage not in stages_of(old):
            raise invalid("The staging label is not on the version given by RemoveFromVersionId.")
        old.labels = {"stages": [s for s in stages_of(old) if s != stage]}
    if move_id is not None:
        target = by_name.get(move_id)
        if target is None:
            raise not_found_version("VersionId", move_id)
        current = holder(versions, stage)
        if current is not None and current is not target:
            raise invalid("The staging label is on another version. Give RemoveFromVersionId.")
        if current is None:
            _give(target, stage)
    return {"ARN": arn(ask.call, row.name, row.settings["suffix"]), "Name": row.name}


async def list_secret_version_ids(ask: Ask) -> Body:
    params = ask.params
    row = await secret_named(ask, _secret_id(params))
    live(row)
    limit = number(params, "MaxResults", 1, 100) or 100
    include = flag(params, "IncludeDeprecated")
    token = string(params, "NextToken", 1, 4096)
    parts: tuple[object, ...] = ("versions", row.id, include)
    start = page_position(ask, token, parts).get("n", 0) if token is not None else 0
    shown_all = [
        v for v in await live_versions(ask, row) if (include or stages_of(v)) and v.number > start
    ]
    shown = shown_all[:limit]
    entries: list[Body] = []
    for version in shown:
        entry: Body = {"VersionId": version.name, "CreatedDate": epoch(version.created_at)}
        if stages_of(version):
            entry["VersionStages"] = stages_of(version)
        entries.append(entry)
    body: Body = {
        "ARN": arn(ask.call, row.name, row.settings["suffix"]),
        "Name": row.name,
        "Versions": entries,
    }
    if len(shown_all) > limit:
        body["NextToken"] = page(ask, parts, {"n": shown[-1].number})
    return body


# The characters Amazon uses by default, and the ones it leaves out with ExcludePunctuation.
PUNCTUATION = "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"


async def get_random_password(ask: Ask) -> Body:
    params = ask.params
    length = number(params, "PasswordLength", 1, 4096) or 32
    exclude = string(params, "ExcludeCharacters", 0, 4096) or ""
    pools = [
        ("" if flag(params, "ExcludeLowercase") else text_chars.ascii_lowercase),
        ("" if flag(params, "ExcludeUppercase") else text_chars.ascii_uppercase),
        ("" if flag(params, "ExcludeNumbers") else text_chars.digits),
        ("" if flag(params, "ExcludePunctuation") else PUNCTUATION),
        (" " if flag(params, "IncludeSpace") else ""),
    ]
    sets = ["".join(c for c in pool if c not in exclude) for pool in pools]
    sets = [chosen for chosen in sets if chosen]
    if not sets:
        raise invalid("No characters are left to make a password from.")
    require = flag(params, "RequireEachIncludedType", True)
    if require and length < len(sets):
        raise invalid("PasswordLength is too short to hold every included type.")
    pool = "".join(sets)
    chars = [secrets.choice(pool) for _ in range(length)]
    if require:
        spots = secrets.SystemRandom().sample(range(length), len(sets))
        for spot, chosen in zip(spots, sets, strict=True):
            chars[spot] = secrets.choice(chosen)
    return {"RandomPassword": "".join(chars)}
