import asyncio
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.main import create_app
from app.models import Base, InviteEmail, TeamInvite, TeamMember, User
from app.platforms import PlatformError
from app.platforms.email import Email, outbox

PASSWORD = "a long password"
Join = Callable[[str], Awaitable[AsyncClient]]


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.boards_enabled = True
    settings.free_team_people = 4
    return settings


@pytest.fixture
async def join(app: FastAPI) -> AsyncIterator[Join]:
    """A signed up person with their own cookies. The email is <name>@example.com."""
    clients: list[AsyncClient] = []

    async def sign_up(name: str) -> AsyncClient:
        client = AsyncClient(transport=ASGITransport(app), base_url="http://test")
        clients.append(client)
        response = await client.post(
            "/api/auth/signup", json={"email": f"{name}@example.com", "password": PASSWORD}
        )
        assert response.status_code == 201
        return client

    yield sign_up
    for client in clients:
        await client.aclose()


async def user_id(app: FastAPI, name: str) -> UUID:
    async with app.state.sessions() as session:
        found = await session.scalar(select(User.id).where(User.email == f"{name}@example.com"))
    assert found is not None
    return found


async def add(app: FastAPI, team: str, name: str, role: str) -> None:
    person = await user_id(app, name)
    async with app.state.sessions.begin() as session:
        session.add(TeamMember(team_id=UUID(team), user_id=person, role=role))


async def confirm(app: FastAPI, name: str) -> None:
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(User)
            .where(User.email == f"{name}@example.com")
            .values(email_confirmed_at=datetime.now(UTC))
        )


async def recorded_sends(app: FastAPI) -> int:
    async with app.state.sessions() as session:
        return await session.scalar(select(func.count()).select_from(InviteEmail)) or 0


async def make_team(client: AsyncClient, name: str = "Crew") -> str:
    response = await client.post("/api/teams", json={"name": name})
    assert response.status_code == 201
    return response.json()["id"]


async def make_pro(app: FastAPI, name: str, plan: str = "pro") -> None:
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(User).where(User.email == f"{name}@example.com").values(plan=plan)
        )


async def invite(client: AsyncClient, team: str, name: str, role: str = "member") -> Response:
    body = {"email": f"{name}@example.com", "role": role}
    return await client.post(f"/api/teams/{team}/invites", json=body)


async def token_for(client: AsyncClient, team: str, name: str, role: str = "member") -> str:
    response = await invite(client, team, name, role)
    assert response.status_code == 201
    return response.json()["link"].split("#token=")[1]


async def accept(client: AsyncClient, token: str) -> Response:
    return await client.post("/api/teams/invites/accept", json={"token": token})


async def team_of(client: AsyncClient, team: str) -> dict[str, object]:
    response = await client.get(f"/api/teams/{team}")
    assert response.status_code == 200
    return response.json()


async def roles(client: AsyncClient, team: str) -> dict[str, str]:
    people = (await client.get(f"/api/teams/{team}")).json()["people"]
    return {person["email"].split("@")[0]: person["role"] for person in people}


async def expire_invites(app: FastAPI) -> None:
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(TeamInvite).values(expires_at=TeamInvite.expires_at - timedelta(days=8))
        )


async def test_the_maker_of_a_team_owns_it(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    response = await ada.post("/api/teams", json={"name": "  Crew  "})
    assert response.status_code == 201
    made = response.json()
    assert made == {"id": made["id"], "name": "Crew", "role": "owner", "pro": False}
    assert (await ada.get("/api/teams")).json() == [made]
    assert await team_of(ada, made["id"]) == {
        **made,
        "limits": {"people": 4, "boards": 10},
        "people": [
            {
                "user_id": str(await user_id(app, "ada")),
                "name": None,
                "email": "ada@example.com",
                "role": "owner",
            }
        ],
        "invites": [],
    }


async def test_each_person_lists_only_their_teams_oldest_first(join: Join) -> None:
    ada, bob = await join("ada"), await join("bob")
    first = await make_team(ada, "One")
    second = await make_team(ada, "Two")
    await make_team(bob, "Other")
    assert [team["id"] for team in (await ada.get("/api/teams")).json()] == [first, second]


# Each of these turns the reading order around, so a name could show as something else.
OVERRIDES = [f"a{chr(code)}b" for code in (*range(0x202A, 0x202F), *range(0x2066, 0x206A))]


@pytest.mark.parametrize(
    "name", ["", "   ", "a" * 81, "a\nb", "a\x00b", "\u200b", *OVERRIDES], ids=repr
)
async def test_a_team_name_must_be_readable(join: Join, name: str) -> None:
    ada = await join("ada")
    team = await make_team(ada, "a" * 80)
    assert (await ada.post("/api/teams", json={"name": name})).status_code == 422
    assert (await ada.post(f"/api/teams/{team}", json={"name": name})).status_code == 422


RANK = {"viewer": 0, "member": 1, "owner": 2}
NEW_INVITE = {"email": "new@example.com", "role": "viewer"}
# Method, path, body, the lowest role that may, and the answer to it.
ROUTES = [
    ("GET", "/api/teams/{team}", None, "viewer", 200),
    ("POST", "/api/teams/{team}", {"name": "New"}, "owner", 204),
    ("DELETE", "/api/teams/{team}", None, "owner", 204),
    ("POST", "/api/teams/{team}/invites", NEW_INVITE, "owner", 201),
    ("DELETE", "/api/teams/{team}/invites/{invite}", None, "owner", 204),
    ("POST", "/api/teams/{team}/people/{person}", {"role": "viewer"}, "owner", 204),
    ("DELETE", "/api/teams/{team}/people/{person}", None, "owner", 204),
]


@pytest.mark.parametrize("who", ["owner", "member", "viewer", "outsider", "unknown team"])
@pytest.mark.parametrize("route", ROUTES, ids=[f"{method} {path}" for method, path, *_ in ROUTES])
async def test_every_role_on_every_route(
    app: FastAPI,
    settings: Settings,
    join: Join,
    route: tuple[str, str, dict[str, str] | None, str, int],
    who: str,
) -> None:
    method, path, body, lowest, done = route
    settings.free_team_people = 10
    owner = await join("owner")
    team = await make_team(owner)
    clients = {"owner": owner, "unknown team": owner}
    for name in ("member", "viewer", "target", "outsider"):
        clients[name] = await join(name)
    for name, role in (("member", "member"), ("viewer", "viewer"), ("target", "member")):
        await add(app, team, name, role)
    await invite(owner, team, "guest")
    [waiting] = (await team_of(owner, team))["invites"]  # pyright: ignore[reportGeneralTypeIssues]
    url = path.format(
        team=uuid4() if who == "unknown team" else team,
        invite=waiting["id"],
        person=await user_id(app, "target"),
    )

    response = await clients[who].request(method, url, json=body)

    if who in ("outsider", "unknown team"):
        assert (response.status_code, response.json()) == (
            404,
            {"detail": "That team does not exist."},
        )
    elif RANK[who] < RANK[lowest]:
        assert response.status_code == 403
    else:
        assert response.status_code == done


async def test_signed_out_visitors_are_refused(client: AsyncClient) -> None:
    team, other = uuid4(), uuid4()
    for method, path, body, *_ in ROUTES:
        url = path.format(team=team, invite=other, person=other)
        assert (await client.request(method, url, json=body)).status_code == 401
    assert (await client.get("/api/teams")).status_code == 401
    assert (await client.post("/api/teams", json={"name": "Crew"})).status_code == 401
    assert (await accept(client, "a-token")).status_code == 401


async def test_owners_rename_and_delete(app: FastAPI, join: Join) -> None:
    ada, bob = await join("ada"), await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    token = await token_for(ada, team, "cyd")
    assert (await ada.post(f"/api/teams/{team}", json={"name": "Band"})).status_code == 204
    assert (await team_of(bob, team))["name"] == "Band"
    assert (await ada.delete(f"/api/teams/{team}")).status_code == 204
    assert (await bob.get("/api/teams")).json() == []
    assert (await accept(await join("cyd"), token)).status_code == 400


async def test_only_owners_see_open_invites(app: FastAPI, join: Join) -> None:
    ada, bob = await join("ada"), await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    await invite(ada, team, "old")
    await expire_invites(app)
    await invite(ada, team, "cyd", "viewer")
    [shown] = (await team_of(ada, team))["invites"]  # pyright: ignore[reportGeneralTypeIssues]
    assert (shown["email"], shown["role"]) == ("cyd@example.com", "viewer")
    assert set(shown) == {"id", "email", "role", "expires_at"}
    assert (await team_of(bob, team))["invites"] == []


async def test_an_invite_is_emailed_with_its_link(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    await confirm(app, "ada")
    team = await make_team(ada, "Win a prize")
    app.state.email.sent.clear()
    response = await ada.post(
        f"/api/teams/{team}/invites", json={"email": "Bob@Example.com", "role": "viewer"}
    )
    assert response.status_code == 201
    link = response.json()["link"]
    assert link.startswith("http://localhost:3000/invite#token=")
    assert response.json()["emailed"] is True
    [sent] = app.state.email.sent
    assert sent.to == "bob@example.com"
    assert sent.subject == "OG Template: You are invited to a team"
    assert link in sent.text and "ada@example.com" in sent.text
    # The sender picks the team's name, so it could say anything to a stranger.
    assert "Win a prize" not in sent.text + sent.subject


class BrokenMail:
    async def send(self, email: Email) -> None:
        raise PlatformError("Fake", 500)


async def test_an_invite_stands_when_the_email_fails_or_there_is_no_sender(
    app: FastAPI, join: Join, tmp_path: Path
) -> None:
    ada = await join("ada")
    await confirm(app, "ada")
    team = await make_team(ada)
    for sender in (BrokenMail(), None, outbox.Outbox(tmp_path)):
        app.state.email = sender
        response = await invite(ada, team, "bob")
        assert response.status_code == 201
        assert response.json()["emailed"] is False
    # The outbox only writes to disk.
    assert len(await asyncio.to_thread(os.listdir, tmp_path)) == 1
    assert len((await team_of(ada, team))["invites"]) == 1  # pyright: ignore[reportArgumentType]


async def test_an_unconfirmed_inviter_gets_the_link_but_sends_no_email(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    app.state.email.sent.clear()
    response = await invite(ada, team, "bob")
    assert (response.status_code, response.json()["emailed"]) == (201, False)
    assert app.state.email.sent == []
    assert await recorded_sends(app) == 0
    token = response.json()["link"].split("#token=")[1]
    assert (await accept(await join("bob"), token)).status_code == 200


async def test_each_inviter_sends_a_limited_number_of_emails_a_day(
    app: FastAPI, settings: Settings, join: Join
) -> None:
    settings.invite_emails_a_day = 2
    ada, bob = await join("ada"), await join("bob")
    await confirm(app, "ada")
    await confirm(app, "bob")
    one, two = await make_team(ada, "One"), await make_team(ada, "Two")
    app.state.email.sent.clear()
    # Every send counts, over all teams and to one address as well.
    for team, emailed in ((one, True), (one, True), (two, False)):
        response = await invite(ada, team, "cyd")
        assert (response.status_code, response.json()["emailed"]) == (201, emailed)
    assert len(app.state.email.sent) == 2
    assert len((await team_of(ada, two))["invites"]) == 1  # pyright: ignore[reportArgumentType]
    # Another inviter has their own count.
    assert (await invite(bob, await make_team(bob), "cyd")).json()["emailed"] is True

    async with app.state.sessions.begin() as session:
        await session.execute(
            update(InviteEmail).values(created_at=InviteEmail.created_at - timedelta(days=1))
        )
    assert (await invite(ada, two, "cyd")).json()["emailed"] is True
    # Ada's old rows went when the new one was added. Bob's waits for his next send.
    assert await recorded_sends(app) == 2


async def test_the_outbox_does_not_count(
    app: FastAPI, settings: Settings, join: Join, tmp_path: Path
) -> None:
    settings.invite_emails_a_day = 0
    ada = await join("ada")
    await confirm(app, "ada")
    team = await make_team(ada)
    app.state.email = outbox.Outbox(tmp_path)
    assert (await invite(ada, team, "bob")).json()["emailed"] is False
    assert len(await asyncio.to_thread(os.listdir, tmp_path)) == 1
    assert await recorded_sends(app) == 0


async def test_inviting_again_replaces_the_link_and_needs_no_new_place(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    first = await token_for(ada, team, "bob")
    await token_for(ada, team, "cyd")
    await token_for(ada, team, "dee")
    assert (await invite(ada, team, "eve")).status_code == 409
    second = await token_for(ada, team, "bob", "viewer")
    bob = await join("bob")
    assert (await accept(bob, first)).status_code == 400
    assert (await accept(bob, second)).json()["role"] == "viewer"


async def test_a_full_free_team_refuses_an_invite(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    await join("bob")
    await add(app, team, "bob", "member")
    await token_for(ada, team, "cyd")
    await token_for(ada, team, "dee")
    response = await invite(ada, team, "eve")
    assert response.status_code == 409
    assert response.json() == {
        "detail": "A free team holds 4 people, counting open invites. "
        "Upgrade to Pro, or remove a person or an invite."
    }
    # An expired invite holds no place, and renewing it takes one again.
    await expire_invites(app)
    await token_for(ada, team, "eve")
    await token_for(ada, team, "fay")
    assert (await invite(ada, team, "cyd")).status_code == 409


async def test_a_member_cannot_be_invited(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    response = await invite(ada, team, "ada")
    assert (response.status_code, response.json()) == (
        409,
        {"detail": "That person is already in the team."},
    )


async def test_a_removed_invite_stops_working(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    other = await make_team(ada, "Other")
    token = await token_for(ada, team, "bob")
    [waiting] = (await team_of(ada, team))["invites"]  # pyright: ignore[reportGeneralTypeIssues]
    # Another team's invite is not this team's.
    missing = await ada.delete(f"/api/teams/{other}/invites/{waiting['id']}")
    assert (missing.status_code, missing.json()) == (404, {"detail": "That invite does not exist."})
    assert (await ada.delete(f"/api/teams/{team}/invites/{waiting['id']}")).status_code == 204
    assert (await accept(await join("bob"), token)).status_code == 400


async def test_accepting_joins_once_and_confirms_no_email(app: FastAPI, join: Join) -> None:
    ada, bob = await join("ada"), await join("bob")
    team = await make_team(ada)
    token = await token_for(ada, team, "bob", "viewer")
    response = await accept(bob, token)
    assert response.status_code == 200
    assert response.json() == {"id": team, "name": "Crew", "role": "viewer", "pro": False}
    assert await roles(bob, team) == {"ada": "owner", "bob": "viewer"}
    assert (await bob.get("/api/auth/me")).json()["email_confirmed"] is False
    used = await accept(bob, token)
    assert (used.status_code, used.json()) == (
        400,
        {"detail": "That invite has been used or has expired."},
    )


async def test_an_unknown_or_expired_link_is_refused(app: FastAPI, join: Join) -> None:
    ada, bob = await join("ada"), await join("bob")
    team = await make_team(ada)
    token = await token_for(ada, team, "bob")
    assert (await accept(bob, "not-a-token")).status_code == 400
    await expire_invites(app)
    assert (await accept(bob, token)).status_code == 400


async def test_another_address_cannot_use_the_link(join: Join) -> None:
    ada, eve = await join("ada"), await join("eve")
    team = await make_team(ada)
    token = await token_for(ada, team, "bob")
    response = await accept(eve, token)
    assert (response.status_code, response.json()) == (
        403,
        {"detail": "Sign in with the email address that was invited."},
    )
    assert (await accept(await join("bob"), token)).status_code == 200


async def test_someone_already_in_the_team_keeps_their_role(app: FastAPI, join: Join) -> None:
    ada, bob = await join("ada"), await join("bob")
    team = await make_team(ada)
    token = await token_for(ada, team, "bob", "viewer")
    await add(app, team, "bob", "owner")
    assert (await accept(bob, token)).json()["role"] == "owner"
    assert (await team_of(ada, team))["invites"] == []


async def test_a_team_is_pro_while_an_owner_is(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    await make_pro(app, "bob")
    assert (await team_of(ada, team))["pro"] is False
    await make_pro(app, "ada")
    shown = await team_of(ada, team)
    assert (shown["pro"], shown["limits"]) == (True, None)
    assert [team["pro"] for team in (await ada.get("/api/teams")).json()] == [True]


async def test_falling_back_to_free_keeps_people_and_stops_adding(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    await make_pro(app, "ada")
    for name in ("bob", "cyd", "dee"):
        await join(name)
        await add(app, team, name, "member")
    token = await token_for(ada, team, "eve")
    await token_for(ada, team, "fay")
    await make_pro(app, "ada", "free")

    assert len(await roles(ada, team)) == 4
    assert (await invite(ada, team, "gil")).status_code == 409
    eve = await join("eve")
    assert (await accept(eve, token)).status_code == 409
    assert len(await roles(ada, team)) == 4
    # The link was not used up.
    await make_pro(app, "ada")
    assert (await accept(eve, token)).status_code == 200


async def test_accepting_counts_only_the_people_in_the_team(
    app: FastAPI, settings: Settings, join: Join
) -> None:
    settings.free_team_people = 10
    ada = await join("ada")
    team = await make_team(ada)
    await make_pro(app, "ada")
    for number in range(8):
        await join(f"member{number}")
        await add(app, team, f"member{number}", "member")
    bob, cyd = await token_for(ada, team, "bob"), await token_for(ada, team, "cyd")
    await make_pro(app, "ada", "free")

    assert (await accept(await join("bob"), bob)).status_code == 200
    full = await accept(await join("cyd"), cyd)
    assert (full.status_code, full.json()) == (
        409,
        {"detail": "A free team holds 10 people, and this one is full."},
    )


async def test_the_last_free_place_can_be_accepted(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    tokens = {name: await token_for(ada, team, name) for name in ("bob", "cyd", "dee")}
    for name, token in tokens.items():
        assert (await accept(await join(name), token)).status_code == 200


async def test_owners_change_roles(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    bob = await user_id(app, "bob")
    for role in ("viewer", "owner"):
        url = f"/api/teams/{team}/people/{bob}"
        assert (await ada.post(url, json={"role": role})).status_code == 204
        assert (await roles(ada, team))["bob"] == role
    assert (await ada.post(url, json={"role": "boss"})).status_code == 422


async def test_a_person_outside_the_team_cannot_be_changed(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    await join("bob")
    team = await make_team(ada)
    url = f"/api/teams/{team}/people/{await user_id(app, 'bob')}"
    for response in (await ada.post(url, json={"role": "viewer"}), await ada.delete(url)):
        assert (response.status_code, response.json()) == (
            404,
            {"detail": "That person is not in the team."},
        )


@pytest.mark.parametrize("role", ["member", "viewer"])
async def test_anyone_can_leave(app: FastAPI, join: Join, role: str) -> None:
    ada, bob = await join("ada"), await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", role)
    url = f"/api/teams/{team}/people/{await user_id(app, 'bob')}"
    assert (await bob.delete(url)).status_code == 204
    assert (await bob.get(f"/api/teams/{team}")).status_code == 404


async def test_a_team_keeps_an_owner(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    url = f"/api/teams/{team}/people/{await user_id(app, 'ada')}"
    assert (await ada.post(url, json={"role": "owner"})).status_code == 204
    for response in (await ada.post(url, json={"role": "member"}), await ada.delete(url)):
        assert (response.status_code, response.json()) == (
            409,
            {"detail": "A team needs an owner. Make someone else an owner first."},
        )
    assert await roles(ada, team) == {"ada": "owner"}


@asynccontextmanager
async def holding(app: FastAPI, statement: str) -> AsyncIterator[AsyncSession]:
    """Holds a database lock until the block ends, so requests pile up behind it."""
    async with app.state.sessions.begin() as session:
        await session.execute(text(statement))
        yield session


async def waiting(app: FastAPI, requests: list[asyncio.Task[Response]]) -> None:
    """Returns once every request waits for a lock, or has answered."""
    query = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    async with asyncio.timeout(10):
        while True:
            async with app.state.sessions() as session:
                blocked = await session.scalar(query)
            if blocked + sum(request.done() for request in requests) >= len(requests):
                return
            await asyncio.sleep(0.01)


async def together(app: FastAPI, table: str, *requests: Awaitable[Response]) -> list[Response]:
    """Runs requests so that each has read what it reads before any of them writes to the table.
    Only the team lock can then keep the second from deciding on what the first is changing."""
    async with holding(app, f"LOCK TABLE {table} IN SHARE MODE"):
        tasks = [asyncio.ensure_future(request) for request in requests]
        await waiting(app, tasks)
    return [await task for task in tasks]


def codes_of(responses: list[Response]) -> list[int]:
    return sorted(response.status_code for response in responses)


async def test_two_owners_leaving_at_once_leave_one(app: FastAPI, join: Join) -> None:
    ada, bob = await join("ada"), await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "owner")
    answers = await together(
        app,
        "team_members",
        ada.delete(f"/api/teams/{team}/people/{await user_id(app, 'ada')}"),
        bob.delete(f"/api/teams/{team}/people/{await user_id(app, 'bob')}"),
    )
    assert codes_of(answers) == [204, 409]


async def test_two_invites_for_the_last_place_give_one(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    await token_for(ada, team, "bob")
    await token_for(ada, team, "cyd")
    answers = await together(
        app, "team_invites", invite(ada, team, "dee"), invite(ada, team, "eve")
    )
    assert codes_of(answers) == [201, 409]
    assert len((await team_of(ada, team))["invites"]) == 3  # pyright: ignore[reportArgumentType]


async def test_one_link_accepted_twice_at_once_joins_once(app: FastAPI, join: Join) -> None:
    ada, bob = await join("ada"), await join("bob")
    team = await make_team(ada)
    token = await token_for(ada, team, "bob")
    answers = await together(app, "team_members", accept(bob, token), accept(bob, token))
    assert codes_of(answers) == [200, 400]
    assert await roles(ada, team) == {"ada": "owner", "bob": "member"}


async def test_two_people_accepting_the_last_place_at_once_give_one(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    await make_pro(app, "ada")
    for name in ("member1", "member2"):
        await join(name)
        await add(app, team, name, "member")
    bob, cyd = await join("bob"), await join("cyd")
    first, second = await token_for(ada, team, "bob"), await token_for(ada, team, "cyd")
    await make_pro(app, "ada", "free")
    answers = await together(app, "team_members", accept(bob, first), accept(cyd, second))
    assert codes_of(answers) == [200, 409]


async def test_invites_in_two_teams_at_once_cannot_pass_the_email_limit(
    app: FastAPI, settings: Settings, join: Join
) -> None:
    settings.invite_emails_a_day = 1
    ada = await join("ada")
    await confirm(app, "ada")
    one, two = await make_team(ada, "One"), await make_team(ada, "Two")
    answers = await together(app, "invite_emails", invite(ada, one, "bob"), invite(ada, two, "cyd"))
    assert codes_of(answers) == [201, 201]
    assert sorted(answer.json()["emailed"] for answer in answers) == [False, True]


@pytest.mark.parametrize(
    ("change", "answer"),
    [
        ("DELETE FROM team_members WHERE role = 'owner' AND user_id = :owner", 404),
        ("UPDATE team_members SET role = 'viewer' WHERE user_id = :owner", 403),
    ],
    ids=["removed", "made a viewer"],
)
async def test_an_owner_changed_while_their_request_waits_is_refused(
    app: FastAPI, join: Join, change: str, answer: int
) -> None:
    ada, bob = await join("ada"), await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "owner")
    async with holding(app, "SELECT id FROM teams FOR UPDATE") as session:
        request = asyncio.ensure_future(ada.post(f"/api/teams/{team}", json={"name": "Mine"}))
        await waiting(app, [request])
        await session.execute(text(change), {"owner": await user_id(app, "ada")})
    assert (await request).status_code == answer
    assert (await team_of(bob, team))["name"] == "Crew"


async def test_the_link_is_in_no_log_and_not_in_the_database(
    app: FastAPI, join: Join, caplog: pytest.LogCaptureFixture
) -> None:
    ada, bob = await join("ada"), await join("bob")
    await confirm(app, "ada")
    team = await make_team(ada)
    with caplog.at_level(logging.DEBUG):
        app.state.email, sender = BrokenMail(), app.state.email
        token = await token_for(ada, team, "bob")
        app.state.email = sender
        async with app.state.sessions() as session:
            rows = [
                row
                for table in Base.metadata.sorted_tables
                for row in await session.scalars(
                    text(f"SELECT row_to_json(t)::text FROM {table.name} t")
                )
            ]
        assert (await accept(bob, token)).status_code == 200
    assert "Email was not sent" in caplog.text
    assert token not in caplog.text
    assert not [row for row in rows if token in row]


async def test_the_name_is_set_and_cleared_and_shown_to_the_team(join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    response = await ada.post("/api/auth/name", json={"name": "  Ada L  "})
    assert (response.status_code, response.json()["name"]) == (200, "Ada L")
    assert (await ada.get("/api/auth/me")).json()["name"] == "Ada L"
    [person] = (await team_of(ada, team))["people"]  # pyright: ignore[reportGeneralTypeIssues]
    assert person["name"] == "Ada L"
    assert (await ada.post("/api/auth/name", json={"name": "  "})).json()["name"] is None
    for name in ("a" * 81, "a\tb", "\u200b", *OVERRIDES):
        assert (await ada.post("/api/auth/name", json={"name": name})).status_code == 422


async def test_a_name_may_hold_the_joiners_that_writing_needs(join: Join) -> None:
    ada = await join("ada")
    # Hindi with a zero width joiner, then with a non-joiner, and an emoji made of three.
    for name in (
        "\u0915\u094d\u200d\u0937\u092e\u093e",
        "\u0915\u094d\u200c\u0937",
        "\U0001f468\u200d\U0001f469\u200d\U0001f467",
    ):
        assert (await ada.post("/api/auth/name", json={"name": name})).json()["name"] == name
        assert (await ada.post("/api/teams", json={"name": name})).json()["name"] == name


async def test_teams_are_off_without_a_feature_that_uses_them(settings: Settings) -> None:
    for boards in (False, True):
        settings.boards_enabled = boards
        app = create_app(settings)
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app), base_url="http://test") as client,
        ):
            config = (await client.get("/api/config")).json()
            assert (config["boards"], config["teams"]) == (boards, boards)
            assert (await client.get("/api/teams")).status_code == (401 if boards else 404)
