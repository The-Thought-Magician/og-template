"""The Graph delta calls, followed the way a client follows them: a full listing that goes on past
one page and ends in a delta link, an id filter that limits both the listing and the changes, a
round with no changes, a group whose $select=members shows only member changes, changes past one
page, and a deleted person who is still removed from the groups the delta reports."""

from datetime import timedelta
from urllib.parse import urlsplit

from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.identity.tables_azure import EntraChange, EntraUser
from app.config import Settings

from . import identity_azure_support as shared
from .identity_azure_support import (
    GRAPH,
    NOW,
    app_token,
    data,
    graph,
    make_app,
    make_user,
    settings_on,
)

session = shared.session  # the database session of the helpers, as a fixture

PAGE = 100


async def _token(session: AsyncSession, settings: Settings) -> str:
    app = await make_app(session, settings)
    return app_token(settings, app["id"], app["appId"])


async def _follow(
    session: AsyncSession, settings: Settings, link: str, token: str, extra: str = ""
) -> dict:
    """The next call of a delta round, from the link the last answer gave."""
    parts = urlsplit(link)
    query = "&".join(part for part in (parts.query, extra) if part)
    response = await graph(session, settings, "GET", parts.path, query=query, token=token)
    assert response.status_code == 200
    return data(response)


async def _bulk_users(session: AsyncSession, count: int) -> list[str]:
    """Plain rows for many people, written straight to the table to keep the test quick."""
    ids = [f"bulk-{number:03d}" for number in range(count)]
    for number, user_id in enumerate(ids):
        session.add(
            EntraUser(
                id=user_id,
                user_principal_name=f"bulk{number:03d}@example.test",
                created_at=NOW,
            )
        )
    await session.flush()
    return ids


async def test_a_full_listing_goes_on_past_one_page_and_ends_in_a_delta_link(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    ids = await _bulk_users(session, PAGE + 1)
    first = await graph(session, settings, "GET", "/v1.0/users/delta", token=token)
    page_one = data(first)
    assert len(page_one["value"]) == PAGE
    assert "@odata.deltaLink" not in page_one
    rest = await _follow(session, settings, page_one["@odata.nextLink"], token)
    assert len(rest["value"]) == 1
    assert sorted(item["id"] for item in page_one["value"] + rest["value"]) == sorted(ids)
    assert "@odata.deltaLink" in rest


async def test_the_function_form_of_delta_is_the_same_listing(
    session: AsyncSession, settings: Settings
) -> None:
    # The Graph docs and the official SDK call delta as users/delta(), which is the same call.
    settings = settings_on(settings)
    token = await _token(session, settings)
    await _bulk_users(session, 2)
    plain = data(await graph(session, settings, "GET", "/v1.0/users/delta", token=token))
    function = await graph(session, settings, "GET", "/v1.0/users/delta()", token=token)
    assert function.status_code == 200
    assert data(function)["value"] == plain["value"]


async def test_a_round_with_no_changes_ends_with_an_empty_page_and_a_delta_link(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    full = data(await graph(session, settings, "GET", "/v1.0/users/delta", token=token))
    after_full = await _follow(session, settings, full["@odata.deltaLink"], token)
    assert after_full["value"] == []
    assert "@odata.deltaLink" in after_full


async def test_an_id_filter_limits_the_listing_to_the_ids_asked(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    ann = await make_user(session, settings, "Ann", "ann@example.test")
    await make_user(session, settings, "Ben", "ben@example.test")
    query = f"$filter=id eq '{ann}'"
    listed = await graph(session, settings, "GET", "/v1.0/users/delta", query=query, token=token)
    assert [item["id"] for item in data(listed)["value"]] == [ann]


async def test_an_id_filter_limits_the_changes_to_the_ids_asked(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    full = data(await graph(session, settings, "GET", "/v1.0/users/delta", token=token))
    ann = await make_user(session, settings, "Ann", "ann@example.test")
    await make_user(session, settings, "Ben", "ben@example.test")
    changed = await _follow(
        session, settings, full["@odata.deltaLink"], token, f"$filter=id eq '{ann}'"
    )
    assert [item["id"] for item in changed["value"]] == [ann]


async def test_a_group_with_select_members_shows_member_changes_and_skips_owner_changes(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    full = data(
        await graph(
            session, settings, "GET", "/v1.0/groups/delta", query="$select=members", token=token
        )
    )
    ann = await make_user(session, settings, "Ann", "ann@example.test")
    made = await graph(
        session,
        settings,
        "POST",
        "/v1.0/groups",
        body={"displayName": "Team", "mailNickname": "team", "securityEnabled": True},
        token=token,
    )
    group = data(made)["id"]
    ref = {"@odata.id": f"{GRAPH}/v1.0/directoryObjects/{ann}"}
    await graph(
        session, settings, "POST", f"/v1.0/groups/{group}/members/$ref", body=ref, token=token
    )
    await graph(
        session, settings, "POST", f"/v1.0/groups/{group}/owners/$ref", body=ref, token=token
    )
    changed = await _follow(session, settings, full["@odata.deltaLink"], token)
    assert [item["id"] for item in changed["value"]] == [group]
    assert changed["value"][0]["members@delta"] == [
        {"@odata.type": "#microsoft.graph.user", "id": ann}
    ]


async def test_changes_beyond_one_page_come_in_pages(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    full = data(await graph(session, settings, "GET", "/v1.0/users/delta", token=token))
    ids = await _bulk_users(session, PAGE + 1)
    for number, user_id in enumerate(ids):
        session.add(
            EntraChange(
                kind="users",
                object_id=user_id,
                removed=False,
                at=NOW + timedelta(seconds=number),
            )
        )
    await session.flush()
    first = await _follow(session, settings, full["@odata.deltaLink"], token)
    assert len(first["value"]) == PAGE
    rest = await _follow(session, settings, first["@odata.nextLink"], token)
    assert len(rest["value"]) == 1
    assert "@odata.deltaLink" in rest


async def test_a_person_deleted_from_a_group_is_reported_as_removed_from_it(
    session: AsyncSession, settings: Settings
) -> None:
    settings = settings_on(settings)
    token = await _token(session, settings)
    ann = await make_user(session, settings, "Ann", "ann@example.test")
    made = await graph(
        session,
        settings,
        "POST",
        "/v1.0/groups",
        body={"displayName": "Team", "mailNickname": "team", "securityEnabled": True},
        token=token,
    )
    group = data(made)["id"]
    ref = {"@odata.id": f"{GRAPH}/v1.0/directoryObjects/{ann}"}
    await graph(
        session, settings, "POST", f"/v1.0/groups/{group}/members/$ref", body=ref, token=token
    )
    full = data(
        await graph(
            session, settings, "GET", "/v1.0/groups/delta", query="$select=members", token=token
        )
    )
    await graph(session, settings, "DELETE", f"/v1.0/users/{ann}", token=token)
    changed = await _follow(session, settings, full["@odata.deltaLink"], token)
    removed = [item for item in changed["value"] if item["id"] == group]
    assert removed[0]["members@delta"] == [{"id": ann, "@removed": {"reason": "deleted"}}]
