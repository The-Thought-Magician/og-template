"""Function URLs, as their settings: the address of a function, with its auth type, CORS rules and
invoke mode.

The address is served by amazon_function_urls_serve.py, on this server's own address, at
/lambda-url/<id>/.
Each function has at most one address per qualifier, as Lambda gives it.
"""

from __future__ import annotations

import secrets
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.compute import amazon_functions_store as store
from app.cloud.compute.amazon_functions_common import (
    Ask,
    Reply,
    check_key,
    conflict,
    function_arn,
    function_ref,
    invalid,
    iso,
    not_found,
    page,
    qualifier_or_none,
    refuse_feature,
)
from app.cloud.compute.tables_amazon_lambda import CloudFunctionUrl

AUTH_TYPES = ("NONE", "AWS_IAM")
METHODS = ("GET", "PUT", "HEAD", "PATCH", "DELETE", "POST", "*")
MAX_LIST = 100
MAX_AGE = 86400
NO_URL = "The resource you requested does not exist."


def _names(value: Any, what: str) -> list[str]:
    if (
        not isinstance(value, list)
        or len(value) > MAX_LIST
        or not all(isinstance(item, str) for item in value)
    ):
        raise invalid(f"{what} is a list of at most {MAX_LIST} text values.")
    return list(value)


def cors_of(value: Any) -> dict[str, Any]:
    """The CORS rules, as Lambda names them. Each part is checked; none is dropped silently."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise invalid("Cors is an object with AllowOrigins, AllowMethods and the rest.")
    out: dict[str, Any] = {}
    if "AllowCredentials" in value:
        if not isinstance(value["AllowCredentials"], bool):
            raise invalid("AllowCredentials is true or false.")
        out["AllowCredentials"] = value["AllowCredentials"]
    for key in ("AllowHeaders", "AllowOrigins", "ExposeHeaders"):
        if key in value:
            out[key] = _names(value[key], key)
    if "AllowMethods" in value:
        methods = _names(value["AllowMethods"], "AllowMethods")
        if any(item not in METHODS for item in methods):
            raise invalid("AllowMethods takes GET, PUT, HEAD, PATCH, DELETE, POST or *.")
        out["AllowMethods"] = methods
    if "MaxAge" in value:
        age = value["MaxAge"]
        if not isinstance(age, int) or isinstance(age, bool) or not 0 <= age <= MAX_AGE:
            raise invalid(f"MaxAge is a whole number from 0 to {MAX_AGE}.")
        out["MaxAge"] = age
    return out


def _auth(value: Any, *, required: bool) -> str | None:
    if value is None:
        if required:
            raise invalid("AuthType is NONE or AWS_IAM.")
        return None
    if value not in AUTH_TYPES:
        raise invalid("AuthType is NONE or AWS_IAM.")
    return str(value)


def _mode(value: Any) -> str | None:
    if value is None:
        return None
    if value == "RESPONSE_STREAM":
        raise refuse_feature("Streamed answers")
    if value != "BUFFERED":
        raise invalid("InvokeMode is BUFFERED.")
    return "BUFFERED"


def host_of(headers: Any) -> str:
    """The host the caller wrote, so the address leads back to this server. Lower and upper case are
    both tried."""
    return str(headers.get("host") or headers.get("Host") or "127.0.0.1")


def address(host: str, url_id: str) -> str:
    return f"http://{host}/lambda-url/{url_id}/"


def shape(settings: Any, region: str, row: CloudFunctionUrl, host: str) -> dict[str, Any]:
    """Lambda's FunctionUrlConfig for one address."""
    out: dict[str, Any] = {
        "FunctionUrl": address(host, row.url_id),
        "FunctionArn": function_arn(settings, region, row.function_name, row.qualifier or None),
        "AuthType": row.auth_type,
        "CreationTime": iso(row.created_at),
        "LastModifiedTime": iso(row.updated_at),
        "InvokeMode": row.invoke_mode,
    }
    if row.cors:
        out["Cors"] = dict(row.cors)
    return out


async def _target(ask: Ask) -> tuple[str, str | None]:
    """The function and the qualifier of a call: from the name or ARN, or from the query. Two
    different ones are refused."""
    name, arn_qualifier = function_ref(
        ask.path["FunctionName"], ask.region, ask.settings.functions_account_id
    )
    query = qualifier_or_none(ask.query.get("Qualifier"))
    if query and arn_qualifier and query != arn_qualifier:
        raise invalid("The qualifier in the query and in the function name are different.")
    check_key(ask.caller, name)
    return name, query or arn_qualifier


async def _row(session: AsyncSession, name: str, qualifier: str | None) -> CloudFunctionUrl | None:
    return await session.scalar(
        select(CloudFunctionUrl).where(
            CloudFunctionUrl.function_name == name, CloudFunctionUrl.qualifier == (qualifier or "")
        )
    )


async def create_url(ask: Ask) -> Reply:
    """CreateFunctionUrlConfig: one address for the function, or for the qualifier, with its auth
    type and rules."""
    params = ask.params
    name, qualifier = await _target(ask)
    row = await store.need(ask.session, ask.settings, ask.region, name)
    await store.view_of(ask.session, ask.settings, ask.region, row, qualifier)
    if await _row(ask.session, name, qualifier) is not None:
        raise conflict("A function URL already exists for this function and qualifier.")
    url = CloudFunctionUrl(
        url_id=secrets.token_hex(16),
        function_name=name,
        qualifier=qualifier or "",
        auth_type=_auth(params.get("AuthType"), required=True) or "NONE",
        invoke_mode=_mode(params.get("InvokeMode")) or "BUFFERED",
        cors=cors_of(params.get("Cors")),
        created_at=ask.now,
        updated_at=ask.now,
    )
    ask.session.add(url)
    await ask.session.flush()
    return Reply(status=201, body=shape(ask.settings, ask.region, url, host_of(ask.headers)))


async def get_url(ask: Ask) -> Reply:
    name, qualifier = await _target(ask)
    row = await _row(ask.session, name, qualifier)
    if row is None:
        raise not_found(NO_URL)
    return Reply(body=shape(ask.settings, ask.region, row, host_of(ask.headers)))


async def update_url(ask: Ask) -> Reply:
    """UpdateFunctionUrlConfig: the auth type, the CORS rules and the invoke mode. The address
    itself does not change."""
    params = ask.params
    name, qualifier = await _target(ask)
    row = await _row(ask.session, name, qualifier)
    if row is None:
        raise not_found(NO_URL)
    auth = _auth(params.get("AuthType"), required=False)
    if auth is not None:
        row.auth_type = auth
    if "Cors" in params:
        row.cors = cors_of(params.get("Cors"))
    mode = _mode(params.get("InvokeMode"))
    if mode is not None:
        row.invoke_mode = mode
    row.updated_at = ask.now
    await ask.session.flush()
    return Reply(body=shape(ask.settings, ask.region, row, host_of(ask.headers)))


async def delete_url(ask: Ask) -> Reply:
    name, qualifier = await _target(ask)
    row = await _row(ask.session, name, qualifier)
    if row is None:
        raise not_found(NO_URL)
    await ask.session.delete(row)
    await ask.session.flush()
    return Reply(status=204)


async def list_urls(ask: Ask) -> Reply:
    """The addresses of a function, in order of creation, paged. A key sees them only for a function
    it may use."""
    name, _ = function_ref(ask.path["FunctionName"], ask.region, ask.settings.functions_account_id)
    check_key(ask.caller, name)
    rows = (
        await ask.session.scalars(
            select(CloudFunctionUrl)
            .where(CloudFunctionUrl.function_name == name)
            .order_by(CloudFunctionUrl.id)
        )
    ).all()
    chunk, marker = page(list(rows), ask.query, lambda row: row.url_id)
    host = host_of(ask.headers)
    body: dict[str, Any] = {
        "FunctionUrlConfigs": [shape(ask.settings, ask.region, row, host) for row in chunk]
    }
    if marker:
        body["NextMarker"] = marker
    return Reply(body=body)


async def drop_for_function(session: AsyncSession, name: str) -> None:
    """Deletes every address of a function. Called when the function is deleted, as Lambda deletes
    them with it."""
    await session.execute(delete(CloudFunctionUrl).where(CloudFunctionUrl.function_name == name))
