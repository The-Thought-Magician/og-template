"""The OData options of the Graph list calls: the page size and skip, the filter clauses and their
size, the select and the order. Each option that is not read is refused with a sentence that names
the problem; each one that is read changes the answer. The list is the users list, as a client
reads it, against the test database; nothing reaches the network.
"""

from urllib.parse import parse_qsl, urlsplit

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.cloud.identity import azure_odata, azure_users
from app.config import Settings

from . import identity_azure_support as shared
from .identity_azure_support import (
    call,
    data,
    make_user,
    settings_on,
)

session = shared.session  # the database session of the helpers, as a fixture

USERS = "/v1.0/users"


async def _list(session: AsyncSession, settings: Settings, query: str) -> dict:
    answer = await azure_users.run(call(session, settings, "GET", USERS, query=query), [])
    return data(answer)


async def _refused(session: AsyncSession, settings: Settings, query: str) -> str:
    with pytest.raises(Refused) as refused:
        await azure_users.run(call(session, settings, "GET", USERS, query=query), [])
    assert refused.value.status == 400
    assert refused.value.code == azure_odata.BAD_QUERY
    return refused.value.message


async def test_a_page_size_and_a_skip_are_numbers_in_range(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    for name in ("Ann", "Ben", "Cid"):
        await make_user(session, settings, name, f"{name.lower()}@example.test")
    assert await _refused(session, settings, "$top=0") == "$top must be a number from 1 to 999."
    assert await _refused(session, settings, "$top=1000") == "$top must be a number from 1 to 999."
    assert await _refused(session, settings, "$top=two") == "$top must be a number from 1 to 999."
    assert await _refused(session, settings, "$skip=x") == (
        "$skip must be a number that is not too large."
    )
    assert await _refused(session, settings, "$skip=10000001") == (
        "$skip must be a number that is not too large."
    )
    page = await _list(session, settings, "$top=1&$skip=1&$orderby=displayName")
    assert [row["displayName"] for row in page["value"]] == ["Ben"]
    next_query = dict(parse_qsl(urlsplit(page["@odata.nextLink"]).query))
    assert next_query == {"$top": "1", "$skip": "2", "$orderby": "displayName"}


async def test_a_filter_is_refused_when_a_value_is_too_long_or_has_too_many_parts(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    long_value = "a" * 257
    assert await _refused(session, settings, f"$filter=displayName eq '{long_value}'") == (
        "A $filter value is too long."
    )
    many = " and ".join(["displayName eq 'a'"] * 11)
    assert await _refused(session, settings, f"$filter={many}") == (
        "The $filter has too many parts."
    )
    split = "$filter=displayName eq 'Ann and Ben'"
    assert await _refused(session, settings, split) == "A $filter value must be in single quotes."


async def test_a_select_names_only_the_fields_the_server_has(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    await make_user(session, settings, "Ann", "ann@example.test")
    assert await _refused(session, settings, "$select=displayName,secret") == (
        "This server cannot select secret."
    )
    picked = await _list(session, settings, "$select=displayName")
    assert picked["value"][0]["displayName"] == "Ann"


async def test_an_order_takes_one_known_field_and_asc_or_desc(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    for name in ("Ann", "Ben"):
        await make_user(session, settings, name, f"{name.lower()}@example.test")
    assert await _refused(session, settings, "$orderby=secret") == (
        "This server cannot order by that field."
    )
    assert await _refused(session, settings, "$orderby=displayName desc extra") == (
        "This server cannot order by that field."
    )
    assert await _refused(session, settings, "$orderby=displayName up") == (
        "$orderby takes asc or desc."
    )
    descending = await _list(session, settings, "$orderby=displayName desc")
    assert [row["displayName"] for row in descending["value"]] == ["Ben", "Ann"]


async def test_a_filter_reads_eq_and_startswith_only_and_refuses_the_rest(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    for name in ("Ann", "Amy", "Ben"):
        await make_user(session, settings, name, f"{name.lower()}@example.test")
    starts = await _list(session, settings, "$filter=startswith(displayName,'A')&$count=TRUE")
    assert sorted(row["displayName"] for row in starts["value"]) == ["Amy", "Ann"]
    assert starts["@odata.count"] == 2
    assert await _refused(session, settings, "$filter=displayName ne 'Ann'") == (
        "This server reads only 'eq' and 'startswith' in $filter."
    )
    assert await _refused(session, settings, "$filter=mail eq 'x'") == (
        "This server cannot filter on mail."
    )


async def test_a_search_or_a_skip_token_is_refused_as_not_read(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    assert await _refused(session, settings, "$search=Ann") == (
        "This server does not read $search or $skiptoken."
    )
    assert await _refused(session, settings, "$skiptoken=abc") == (
        "This server does not read $search or $skiptoken."
    )
