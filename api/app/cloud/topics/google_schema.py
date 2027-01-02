"""Pub/Sub schemas: create, revisions, and the checks of a message against a schema.

A schema is a topic-table row named `schema:<id>`, which no topic can take, since a topic name has
no colon. Its settings hold the type, and its revisions, oldest first: the last one is the
current definition. Avro is checked here (see google_avro.py). Protocol buffers need Google's own
compiler to read a `.proto`, so they are refused with that sentence, and nothing is stored.
"""

from typing import Any
from uuid import uuid4

from sqlalchemy import select

from app.cloud.call import Call
from app.cloud.topics import feeds
from app.cloud.topics import google_avro as avro
from app.cloud.topics import google_values as v
from app.models import CloudTopic

PREFIX = "schema:"
REVISION_MAX = 20
DEFINITION_MAX = 300 * 1024
TYPES = ("TYPE_UNSPECIFIED", "PROTOCOL_BUFFER", "AVRO")
ENCODINGS = ("ENCODING_UNSPECIFIED", "JSON", "BINARY")
PROTO_REFUSED = (
    "Protocol buffer schemas are not built: reading a .proto needs a compiler this server does "
    "not have. Use an Avro schema."
)
UNKNOWN = "This schema call is not known."


def _enum(value: Any, names: tuple[str, ...], what: str) -> str:
    """An enum as its name, or as the number the official clients send for it."""
    if value is None:
        return names[0]
    if isinstance(value, bool):
        raise v.bad(f"{what} is not one of its values.")
    if isinstance(value, int):
        if 0 <= value < len(names):
            return names[value]
        raise v.bad(f"{what} is not one of its values.")
    if isinstance(value, str) and value in names:
        return value
    raise v.bad(f"{what} is not one of its values.")


def full_name(project: str, sid: str) -> str:
    return f"projects/{project}/schemas/{sid}"


def _sid_of(full: str, project: str) -> str:
    prefix = f"projects/{project}/schemas/"
    if not full.startswith(prefix):
        raise v.bad(f"{full} is not a schema of this project.")
    return v.name_of(v.TOPIC_ID, full[len(prefix) :], "The schema name")


async def _row(call: Call, project: str, sid: str) -> CloudTopic | None:
    found = await call.session.execute(
        select(CloudTopic).where(
            CloudTopic.cloud == "google",
            CloudTopic.scope == project,
            CloudTopic.name == PREFIX + sid,
        )
    )
    return found.scalar_one_or_none()


async def _row_or_missing(call: Call, project: str, sid: str) -> CloudTopic:
    row = await _row(call, project, sid)
    if row is None:
        raise v.missing(f"Schema not found: {full_name(project, sid)}.")
    return row


def _revision(definition: str, now: Any) -> dict[str, str]:
    return {"id": uuid4().hex[:8], "definition": definition, "created": v.stamp(now)}


def _as_json(project: str, row: CloudTopic) -> dict[str, Any]:
    """A schema as its current revision shows it."""
    sid = row.name[len(PREFIX) :]
    last = row.settings["revisions"][-1]
    return {
        "name": full_name(project, sid),
        "type": row.settings["type"],
        "definition": last["definition"],
        "revisionId": last["id"],
        "revisionCreateTime": last["created"],
    }


def _schema_of(raw: Any, default: str | None) -> tuple[str, str]:
    """A Schema object as (type, definition). An unset type takes `default`, or is refused."""
    if not isinstance(raw, dict):
        raise v.bad("A schema must be an object with a type and a definition.")
    kind = _enum(raw.get("type"), TYPES, "type")
    if kind == "TYPE_UNSPECIFIED":
        if default is None:
            raise v.bad("A schema needs a type: AVRO or PROTOCOL_BUFFER.")
        kind = default
    elif default is not None and kind != default:
        raise v.bad("The type of a schema cannot change between revisions.")
    definition = v.text_of(raw.get("definition"), "definition")
    return kind, definition


def check_definition(kind: str, definition: str) -> None:
    """Refuses a definition that is too large, that is not Avro, or that needs a compiler."""
    if kind == "PROTOCOL_BUFFER":
        raise v.later(PROTO_REFUSED)
    if len(definition.encode()) > DEFINITION_MAX:
        raise v.bad("The schema definition is larger than 300 KB.")
    try:
        avro.parse(definition)
    except avro.Invalid as err:
        raise v.bad(f"The schema is not valid: {err}") from None


def problem(kind: str, definition: str, encoding: str, data: bytes) -> str | None:
    """Why the data does not match the definition, or None when it does."""
    check_definition(kind, definition)
    node = avro.parse(definition)
    try:
        if encoding == "JSON":
            avro.check_json(node, data)
        else:
            avro.check_binary(node, data)
    except avro.Invalid as err:
        return str(err)
    return None


def _need_room(revisions: list[Any]) -> None:
    if len(revisions) >= REVISION_MAX:
        raise v.precondition(f"A schema keeps at most {REVISION_MAX} revisions.")


def _set(row: CloudTopic, revisions: list[Any]) -> None:
    row.settings = {**row.settings, "revisions": revisions}


async def create(call: Call, project: str, query: dict[str, str], body: dict[str, Any]) -> dict:
    given = query.get("schemaId") or str(body.get("name", "")).rsplit("/", 1)[-1]
    if not given:
        raise v.bad("schemaId is needed to name the schema.")
    sid = v.name_of(v.TOPIC_ID, given, "schemaId")
    if await _row(call, project, sid) is not None:
        raise v.exists(f"Schema already exists: {full_name(project, sid)}.")
    kind, definition = _schema_of(body, None)
    check_definition(kind, definition)
    row = CloudTopic(
        cloud="google",
        scope=project,
        name=PREFIX + sid,
        settings={"kind": "schema", "type": kind, "revisions": [_revision(definition, call.now)]},
    )
    call.session.add(row)
    await call.session.flush()
    return _as_json(project, row)


async def get(call: Call, project: str, sid: str) -> dict[str, Any]:
    return _as_json(project, await _row_or_missing(call, project, sid))


async def list_schemas(call: Call, project: str, query: dict[str, str], prefix: str | None) -> dict:
    size, token = v.page_of(query)
    found = await call.session.scalars(
        select(CloudTopic).where(CloudTopic.cloud == "google", CloudTopic.scope == project)
    )
    rows = [
        row
        for row in found
        if row.name.startswith(PREFIX) and feeds.allowed(prefix, row.name[len(PREFIX) :])
    ]
    page, following = v.window(rows, token, size, lambda row: row.name[len(PREFIX) :])
    out: dict[str, Any] = {"schemas": [_as_json(project, row) for row in page]}
    if following:
        out["nextPageToken"] = following
    return out


async def delete(call: Call, project: str, sid: str) -> dict[str, Any]:
    await call.session.delete(await _row_or_missing(call, project, sid))
    return {}


async def commit(call: Call, project: str, sid: str, body: dict[str, Any]) -> dict[str, Any]:
    row = await _row_or_missing(call, project, sid)
    kind, definition = _schema_of(body.get("schema"), row.settings["type"])
    check_definition(kind, definition)
    revisions = list(row.settings["revisions"])
    _need_room(revisions)
    revisions.append(_revision(definition, call.now))
    _set(row, revisions)
    await call.session.flush()
    return _as_json(project, row)


async def rollback(call: Call, project: str, sid: str, body: dict[str, Any]) -> dict[str, Any]:
    """Makes a new revision with the definition of an old one. Old revisions are not changed."""
    row = await _row_or_missing(call, project, sid)
    wanted = v.text_of(body.get("revisionId"), "revisionId")
    old = [rev for rev in row.settings["revisions"] if rev["id"] == wanted]
    if not old:
        raise v.missing(f"Revision not found: {wanted}.")
    revisions = list(row.settings["revisions"])
    _need_room(revisions)
    revisions.append(_revision(old[0]["definition"], call.now))
    _set(row, revisions)
    await call.session.flush()
    return _as_json(project, row)


async def delete_revision(call: Call, project: str, sid: str, query: dict[str, str]) -> dict:
    row = await _row_or_missing(call, project, sid)
    wanted = v.text_of(query.get("revisionId", ""), "revisionId")
    revisions = list(row.settings["revisions"])
    keep = [rev for rev in revisions if rev["id"] != wanted]
    if len(keep) == len(revisions):
        raise v.missing(f"Revision not found: {wanted}.")
    if not keep:
        raise v.precondition("A schema keeps at least one revision.")
    _set(row, keep)
    await call.session.flush()
    return _as_json(project, row)


async def list_revisions(call: Call, project: str, sid: str) -> dict[str, Any]:
    row = await _row_or_missing(call, project, sid)
    out = []
    for rev in row.settings["revisions"]:
        out.append(
            {
                "name": full_name(project, sid),
                "type": row.settings["type"],
                "definition": rev["definition"],
                "revisionId": rev["id"],
                "revisionCreateTime": rev["created"],
            }
        )
    return {"schemas": out}


async def validate_schema(body: dict[str, Any]) -> dict[str, Any]:
    kind, definition = _schema_of(body.get("schema"), None)
    check_definition(kind, definition)
    return {}


async def validate_message(call: Call, project: str, body: dict[str, Any]) -> dict[str, Any]:
    encoding = _enum(body.get("encoding"), ENCODINGS, "encoding")
    if encoding == "ENCODING_UNSPECIFIED":
        raise v.bad("An encoding is needed: JSON or BINARY.")
    data = v.decode(body.get("message", ""))
    if "name" in body:
        row = await _row_or_missing(call, project, _sid_of(str(body["name"]), project))
        kind = row.settings["type"]
        definition = row.settings["revisions"][-1]["definition"]
    elif "schema" in body:
        kind, definition = _schema_of(body["schema"], None)
    else:
        raise v.bad("A message is checked against a schema name or a schema.")
    reason = problem(kind, definition, encoding, data)
    if reason is not None:
        raise v.bad(f"The message does not match the schema: {reason}")
    return {}


async def topic_schema(call: Call, project: str, value: Any) -> dict[str, Any] | None:
    """The schemaSettings of a topic, checked. None removes them."""
    if not value:
        return None
    if not isinstance(value, dict):
        raise v.bad("schemaSettings must be an object.")
    sid = _sid_of(v.text_of(value.get("schema"), "schema"), project)
    row = await _row_or_missing(call, project, sid)
    encoding = _enum(value.get("encoding"), ENCODINGS, "encoding")
    if encoding == "ENCODING_UNSPECIFIED":
        raise v.bad("schemaSettings needs an encoding: JSON or BINARY.")
    ids = [rev["id"] for rev in row.settings["revisions"]]
    out: dict[str, Any] = {"schema": PREFIX + sid, "encoding": encoding}
    for key, field in (("first", "firstRevisionId"), ("last", "lastRevisionId")):
        if value.get(field):
            given = v.text_of(value[field], field)
            if given not in ids:
                raise v.missing(f"Revision not found: {given}.")
            out[key] = given
    return out


def schema_settings_json(project: str, settings: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "schema": full_name(project, settings["schema"][len(PREFIX) :]),
        "encoding": settings["encoding"],
    }
    if settings.get("first"):
        out["firstRevisionId"] = settings["first"]
    if settings.get("last"):
        out["lastRevisionId"] = settings["last"]
    return out


async def check_for_topic(call: Call, project: str, settings: dict[str, Any], data: bytes) -> None:
    """A message of a schema topic must match one revision in the topic's range, or be refused."""
    row = await call.session.execute(
        select(CloudTopic).where(
            CloudTopic.cloud == "google",
            CloudTopic.scope == project,
            CloudTopic.name == settings["schema"],
        )
    )
    found = row.scalar_one_or_none()
    if found is None:
        sid = settings["schema"][len(PREFIX) :]
        raise v.missing(f"Schema not found: {full_name(project, sid)}.")
    revisions = found.settings["revisions"]
    ids = [rev["id"] for rev in revisions]
    low = ids.index(settings["first"]) if settings.get("first") in ids else 0
    high = ids.index(settings["last"]) if settings.get("last") in ids else len(ids) - 1
    reason = ""
    for rev in revisions[low : high + 1]:
        checked = problem(found.settings["type"], rev["definition"], settings["encoding"], data)
        reason = checked or ""
        if not reason:
            return
    raise v.bad(f"The message does not match the schema: {reason}")


async def route(
    call: Call, project: str, segments: list[str], verb: str, prefix: str | None
) -> dict[str, Any]:
    """The schema calls of Pub/Sub, by their shape: the collection, or one schema and its verb."""
    method = call.request.method
    query = v.query_of(call.request.query)
    if len(segments) == 4:
        if method == "POST" and verb == "":
            return await create(call, project, query, v.parse(call.request.body))
        if method == "GET" and verb == "":
            return await list_schemas(call, project, query, prefix)
        if method == "POST" and verb == "validate":
            return await validate_schema(v.parse(call.request.body))
        if method == "POST" and verb == "validateMessage":
            return await validate_message(call, project, v.parse(call.request.body))
        raise v.missing(UNKNOWN)
    if len(segments) != 5:
        raise v.missing(UNKNOWN)
    sid = v.name_of(v.TOPIC_ID, segments[4], "The schema name")
    if not feeds.allowed(prefix, sid):
        raise v.missing(f"Schema not found: {full_name(project, sid)}.")
    if method == "GET" and verb == "":
        return await get(call, project, sid)
    if method == "DELETE" and verb == "":
        return await delete(call, project, sid)
    if method == "POST" and verb == "commit":
        return await commit(call, project, sid, v.parse(call.request.body))
    if method == "POST" and verb == "rollback":
        return await rollback(call, project, sid, v.parse(call.request.body))
    if method == "DELETE" and verb == "deleteRevision":
        return await delete_revision(call, project, sid, query)
    if method == "GET" and verb == "listRevisions":
        return await list_revisions(call, project, sid)
    raise v.missing(UNKNOWN)
