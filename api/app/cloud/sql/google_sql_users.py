"""Cloud SQL users (Postgres roles) and databases.

The server runs the change with psycopg's identifiers and literals, so a name or a password from
the caller is never put into the SQL text. Our rows keep the list the API shows.
"""

from typing import Any

from psycopg import sql
from sqlalchemy import select

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.sql import google_engine as engine
from app.cloud.sql import google_path as paths
from app.cloud.sql import google_values as values
from app.cloud.sql.google_path import Route
from app.cloud.sql.google_sql_common import SERVICE, dict_of, fetch, require
from app.cloud.sql.tables_google import SqlDatabase, SqlInstance, SqlOperation, SqlUser

USER_FIELDS = frozenset({"name", "password", "host", "type", "kind", "instance", "project"})
DATABASE_FIELDS = frozenset({"name", "charset", "collation", "instance", "project", "kind"})
NO_QUERY = frozenset()
USER_QUERY = frozenset({"name", "host"})


async def _instance(call: Call, caller: auth.Caller, route: Route) -> SqlInstance:
    """The instance of the route, settled, and running. Users and databases need its server."""
    project, name = route.values[0], route.values[1]
    require(caller, name)
    row = await fetch(call.session, project, name)
    await engine.settle(call.session, call.settings, row)
    if row.phase != "running":
        raise Refused("FAILED_PRECONDITION", "The instance is not running.", 400)
    return row


async def _user(session: Any, instance_id: str, name: str) -> SqlUser | None:
    return await session.scalar(
        select(SqlUser).where(SqlUser.instance_id == instance_id, SqlUser.name == name)
    )


async def _database(session: Any, instance_id: str, name: str) -> SqlDatabase | None:
    return await session.scalar(
        select(SqlDatabase).where(SqlDatabase.instance_id == instance_id, SqlDatabase.name == name)
    )


def _op(call: Call, row: SqlInstance, op_type: str, target: str) -> dict[str, Any]:
    op: SqlOperation = engine.record(
        call.session, SERVICE, row.project, row.region, op_type, target, "DONE"
    )
    return values.operation_json(op)


def _check_user_host(body: dict[str, Any]) -> None:
    """Postgres roles have no host. An empty host or `%` is the only one Google sends."""
    if body.get("host", "") not in ("", "%"):
        raise values.refuse_unbuilt("A user with a host other than empty or %")
    if body.get("type", "BUILT_IN") != "BUILT_IN":
        raise values.refuse_unbuilt("A user of that type, such as IAM or Active Directory")


def _password_literal(body: dict[str, Any]) -> str:
    return values.password_of(body.get("password"))


async def insert_user(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    row = await _instance(call, caller, route)
    paths.only_keys(route.body, USER_FIELDS, "field")
    _check_user_host(route.body)
    name = values.name_of(route.body.get("name"), "user")
    password = _password_literal(route.body)
    if await _user(call.session, row.id, name) is not None:
        raise Refused("ALREADY_EXISTS", "The user already exists.", 409)
    statement = sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
        sql.Identifier(name), sql.Literal(password)
    )
    await engine.query(call.settings, row, statement)
    call.session.add(SqlUser(instance_id=row.id, name=name))
    return _op(call, row, "CREATE_USER", name)


async def list_users(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    row = await _instance(call, caller, route)
    paths.check_query(route.query, NO_QUERY)
    users = (
        await call.session.scalars(
            select(SqlUser).where(SqlUser.instance_id == row.id).order_by(SqlUser.name)
        )
    ).all()
    return {"kind": "sql#usersList", "items": [values.user_json(row, u) for u in users]}


async def get_user(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    row = await _instance(call, caller, route)
    user = await _user(call.session, row.id, route.values[2])
    if user is None:
        raise Refused("NOT_FOUND", "The user does not exist.", 404)
    return values.user_json(row, user)


async def update_user(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    """Sets the password. The user is named in the query, as Google's call takes it."""
    row = await _instance(call, caller, route)
    paths.check_query(route.query, USER_QUERY)
    name = route.query.get("name")
    if not name:
        raise Refused("INVALID_ARGUMENT", "The query must name the user.", 400)
    paths.only_keys(route.body, USER_FIELDS, "field")
    _check_user_host(route.body)
    if await _user(call.session, row.id, name) is None:
        raise Refused("NOT_FOUND", "The user does not exist.", 404)
    password = _password_literal(route.body)
    statement = sql.SQL("ALTER ROLE {} PASSWORD {}").format(
        sql.Identifier(name), sql.Literal(password)
    )
    await engine.query(call.settings, row, statement)
    return _op(call, row, "UPDATE_USER", name)


async def delete_user(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    row = await _instance(call, caller, route)
    paths.check_query(route.query, USER_QUERY)
    name = route.query.get("name", "")
    user = await _user(call.session, row.id, name)
    if user is None:
        raise Refused("NOT_FOUND", "The user does not exist.", 404)
    if name == "postgres":
        raise Refused("FAILED_PRECONDITION", "The postgres user cannot be removed.", 400)
    await engine.query(call.settings, row, sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))
    await call.session.delete(user)
    return _op(call, row, "DELETE_USER", name)


def _check_database(body: dict[str, Any]) -> None:
    if body.get("charset", "UTF8") != "UTF8":
        raise values.refuse_unbuilt("A character set other than UTF8")
    if body.get("collation", "") not in ("", "en_US.utf8"):
        raise values.refuse_unbuilt("A collation other than the server's default")


async def insert_database(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    row = await _instance(call, caller, route)
    paths.only_keys(route.body, DATABASE_FIELDS, "field")
    _check_database(route.body)
    name = values.name_of(route.body.get("name"), "database")
    if await _database(call.session, row.id, name) is not None:
        raise Refused("ALREADY_EXISTS", "The database already exists.", 409)
    await engine.query(
        call.settings, row, sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name))
    )
    collation = route.body.get("collation", "")
    call.session.add(
        SqlDatabase(instance_id=row.id, name=name, charset="UTF8", collation=collation)
    )
    return _op(call, row, "CREATE_DATABASE", name)


async def list_databases(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    row = await _instance(call, caller, route)
    paths.check_query(route.query, NO_QUERY)
    found = (
        await call.session.scalars(
            select(SqlDatabase).where(SqlDatabase.instance_id == row.id).order_by(SqlDatabase.name)
        )
    ).all()
    return {"kind": "sql#databasesList", "items": [values.database_json(row, d) for d in found]}


async def get_database(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    row = await _instance(call, caller, route)
    found = await _database(call.session, row.id, route.values[2])
    if found is None:
        raise Refused("NOT_FOUND", "The database does not exist.", 404)
    return values.database_json(row, found)


async def change_database(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    """A change of charset or collation is refused; an exact repeat of the row is accepted."""
    row = await _instance(call, caller, route)
    paths.only_keys(dict_of(route.body, "body"), DATABASE_FIELDS, "field")
    _check_database(route.body)
    if await _database(call.session, row.id, route.values[2]) is None:
        raise Refused("NOT_FOUND", "The database does not exist.", 404)
    return _op(call, row, "UPDATE_DATABASE", route.values[2])


async def delete_database(call: Call, caller: auth.Caller, route: Route) -> dict[str, Any]:
    row = await _instance(call, caller, route)
    name = route.values[2]
    found = await _database(call.session, row.id, name)
    if found is None:
        raise Refused("NOT_FOUND", "The database does not exist.", 404)
    if name == "postgres":
        raise Refused("FAILED_PRECONDITION", "The postgres database cannot be removed.", 400)
    await engine.query(call.settings, row, sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))
    await call.session.delete(found)
    return _op(call, row, "DELETE_DATABASE", name)


HANDLERS: dict[str, Any] = {
    "POST projects/*/instances/*/users": insert_user,
    "GET projects/*/instances/*/users": list_users,
    "GET projects/*/instances/*/users/*": get_user,
    "PUT projects/*/instances/*/users": update_user,
    "DELETE projects/*/instances/*/users": delete_user,
    "POST projects/*/instances/*/databases": insert_database,
    "GET projects/*/instances/*/databases": list_databases,
    "GET projects/*/instances/*/databases/*": get_database,
    "PATCH projects/*/instances/*/databases/*": change_database,
    "PUT projects/*/instances/*/databases/*": change_database,
    "DELETE projects/*/instances/*/databases/*": delete_database,
}
