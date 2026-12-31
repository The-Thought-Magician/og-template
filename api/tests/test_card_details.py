"""Checklists, comments, files and activity on a card, and who is told of a change."""

import logging
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from live_fake import Silent, use
from sqlalchemy import delete
from test_boards import (
    add_card,
    archive,
    board_of,
    card_of,
    lists_of,
    make_board,
    ok,
    refused,
    settings,  # noqa: F401  (a fixture)
    storage,  # noqa: F401  (a fixture)
    upload,
)
from test_teams import Join, add, codes_of, make_team, together, user_id

from app.boards import activity, cards, details
from app.models import CardComment, CardLink, User

NO_FILE = "That file does not exist."
NOT_ALLOWED = "Your role in this team does not allow that."


async def test_checklists_and_their_items(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    card = await add_card(ada, (await lists_of(ada, board))[0])
    url = f"/api/cards/{card}/checklists"
    first = (await ok(ada.post(url, json={"title": "One"}))).json()
    assert first == {"id": first["id"], "title": "One", "items": []}
    second = (await ok(ada.post(url, json={"title": "Two"}))).json()
    await ok(ada.post(f"/api/checklists/{first['id']}", json={"title": "First"}))
    items = f"/api/checklists/{first['id']}/items"
    a, b, c = [(await ok(ada.post(items, json={"text": text}))).json() for text in "abc"]
    assert a == {"id": a["id"], "text": "a", "done": False}
    other = (await ok(ada.post(f"/api/checklists/{second['id']}/items", json={"text": "x"}))).json()

    async def texts() -> list[str]:
        [one, _] = (await card_of(ada, card))["checklists"]
        return [item["text"] for item in one["items"]]

    await ok(ada.post(f"/api/items/{c['id']}", json={"before": a["id"]}))
    assert await texts() == ["c", "a", "b"]
    await ok(ada.post(f"/api/items/{c['id']}", json={"before": None, "text": "C"}))
    assert await texts() == ["a", "b", "C"]
    await ok(ada.post(f"/api/items/{b['id']}", json={"done": True}))
    await ok(ada.post(f"/api/items/{b['id']}", json={"text": "B"}))
    assert await texts() == ["a", "B", "C"]
    for before in (other["id"], str(uuid4())):
        response = ada.post(f"/api/items/{a['id']}", json={"before": before})
        await refused(response, 422, "You cannot move it in front of that one.")
    assert (await card_of(ada, card))["checklist"] == {"done": 1, "total": 4}
    await ok(ada.post(f"/api/items/{b['id']}", json={"done": False}))
    await ok(ada.delete(f"/api/items/{a['id']}"))
    assert await texts() == ["B", "C"]
    await ok(ada.delete(f"/api/checklists/{first['id']}"))
    shown = await card_of(ada, card)
    assert [row["title"] for row in shown["checklists"]] == ["Two"]
    assert shown["checklist"] == {"done": 0, "total": 1}


async def test_a_card_holds_a_limited_number_of_checklists_items_and_files(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("CHECKLISTS_PER_CARD", "ITEMS_PER_CHECKLIST", "FILES_PER_CARD"):
        monkeypatch.setattr(details, name, 1)
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    card = await add_card(ada, (await lists_of(ada, board))[0])
    url = f"/api/cards/{card}/checklists"
    one = (await ok(ada.post(url, json={"title": "One"}))).json()["id"]
    await refused(ada.post(url, json={"title": "Two"}), 409, "A card holds 1 checklists.")
    items = f"/api/checklists/{one}/items"
    await ok(ada.post(items, json={"text": "a"}))
    await refused(ada.post(items, json={"text": "b"}), 409, "A checklist holds 1 items.")
    files = f"/api/cards/{card}/files"
    first = await upload(app, ada)
    second = await upload(app, ada, "more.txt")
    await ok(ada.post(files, json={"file_id": first}))
    # Attaching it again adds nothing, so it needs no room.
    await ok(ada.post(files, json={"file_id": first}))
    await refused(ada.post(files, json={"file_id": second}), 409, "A card holds 1 files.")


async def test_a_comment_is_changed_by_its_author_and_deleted_by_them_or_an_owner(
    app: FastAPI, join: Join
) -> None:
    ada, bob, cyd = await join("ada"), await join("bob"), await join("cyd")
    team = await make_team(ada)
    for name in ("bob", "cyd"):
        await add(app, team, name, "member")
    board = await make_board(ada, team)
    card = await add_card(ada, (await lists_of(ada, board))[0])
    url = f"/api/cards/{card}/comments"
    for text in ("", "  ", "a" * 20_001, "a\x00"):
        assert (await bob.post(url, json={"text": text})).status_code == 422
    one, two = [(await ok(bob.post(url, json={"text": text}))).json()["id"] for text in "ab"]
    for other in (ada, cyd):
        await refused(other.post(f"/api/comments/{one}", json={"text": "x"}), 403, NOT_ALLOWED)
    await refused(cyd.delete(f"/api/comments/{one}"), 403, NOT_ALLOWED)
    await ok(bob.post(f"/api/comments/{one}", json={"text": "A"}))
    assert [row["text"] for row in (await card_of(ada, card))["comments"]] == ["A", "b"]
    await ok(ada.delete(f"/api/comments/{one}"))
    await ok(bob.delete(f"/api/comments/{two}"))
    assert (await card_of(ada, card))["comments"] == []


async def test_those_who_left_show_by_name_or_as_a_former_member(app: FastAPI, join: Join) -> None:
    ada, bob, cyd = await join("ada"), await join("bob"), await join("cyd")
    dee = await join("dee")
    await ok(bob.post("/api/auth/name", json={"name": "Bob B"}))
    team = await make_team(ada)
    for name in ("bob", "cyd", "dee"):
        await add(app, team, name, "member")
    board = await make_board(ada, team)
    card = await add_card(ada, (await lists_of(ada, board))[0])
    for client in (bob, cyd, dee):
        await ok(client.post(f"/api/cards/{card}/comments", json={"text": "Hi"}))
    cyd_id = await user_id(app, "cyd")
    await ok(ada.post(f"/api/cards/{card}/people/{cyd_id}"))
    for name in ("bob", "cyd"):
        await ok(ada.delete(f"/api/teams/{team}/people/{await user_id(app, name)}"))
    # An account that is gone leaves its comments too.
    async with app.state.sessions.begin() as session:
        await session.execute(delete(User).where(User.email == "dee@example.com"))

    response = await ada.get(f"/api/cards/{card}")
    shown = response.json()
    assert [row["name"] for row in shown["comments"]] == ["Bob B", "Former member", "Former member"]
    assert shown["comments"][2]["user_id"] is None
    assigned = next(line for line in shown["activity"] if line["kind"] == "person_added")
    assert (assigned["by"], assigned["person"]) == (None, "Former member")
    assert [line["by"] for line in shown["activity"][1:4]] == ["Former member"] * 2 + ["Bob B"]
    assert "@" not in response.text


async def test_a_board_keeps_its_newest_activity_and_a_card_shows_the_last_of_it(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    board, other = await make_board(ada, team), await make_board(ada, team)
    todo, there = (await lists_of(ada, board))[0], (await lists_of(ada, other))[0]
    elsewhere = await add_card(ada, there)
    card = await add_card(ada, todo)

    async def kinds(id: str) -> list[str]:
        return [line["kind"] for line in (await card_of(ada, id))["activity"]]

    monkeypatch.setattr(activity, "ACTIVITY_KEPT", 3)
    for text in "abcd":
        await ok(ada.post(f"/api/cards/{card}/comments", json={"text": text}))
    assert await kinds(card) == ["comment_added"] * 3
    assert await kinds(elsewhere) == ["card_created"]
    monkeypatch.setattr(cards, "ACTIVITY_SHOWN", 2)
    assert len(await kinds(card)) == 2
    monkeypatch.setattr(cards, "ACTIVITY_SHOWN", 50)
    # Lines that arrive with a card count towards the other board's.
    await ok(ada.post(f"/api/cards/{card}/move", json={"list_id": there, "before": None}))
    assert await kinds(card) == ["card_moved", "comment_added", "comment_added"]
    assert await kinds(elsewhere) == []


async def test_files_are_attached_downloaded_and_removed(app: FastAPI, join: Join) -> None:
    ada, bob = await join("ada"), await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "viewer")
    board = await make_board(ada, team)
    todo = (await lists_of(ada, board))[0]
    card, beside = await add_card(ada, todo), await add_card(ada, todo)
    url = f"/api/cards/{card}/files"
    file, theirs = await upload(app, ada), await upload(app, bob)
    pending = (
        await ok(ada.post("/api/files", json={"name": "a", "size": 1, "type": "text/plain"}))
    ).json()["file"]["id"]
    for bad in (theirs, pending, str(uuid4())):
        await refused(ada.post(url, json={"file_id": bad}), 422, NO_FILE)
    await ok(ada.post(url, json={"file_id": file}))

    owner = await user_id(app, "ada")
    link = (await ok(bob.get(f"{url}/{file}/download"))).json()
    assert link == {
        "url": f"https://storage.test/files/{owner}/{file}?name=notes.txt&signature=secret"
    }
    for wrong in (f"/api/cards/{beside}/files/{file}", f"{url}/{theirs}"):
        await refused(ada.get(f"{wrong}/download"), 404, NO_FILE)
        await refused(ada.delete(wrong), 404, NO_FILE)
    app.state.storage.failing = True
    assert (await ada.get(f"{url}/{file}/download")).status_code == 502
    app.state.storage.failing = False

    await ok(ada.delete(f"{url}/{file}"))
    assert (await card_of(ada, card))["files"] == []
    await refused(ada.get(f"{url}/{file}/download"), 404, NO_FILE)
    # Removing it from the card keeps the file itself.
    assert [row["id"] for row in (await ada.get("/api/files")).json()["files"]] == [file]
    assert (await card_of(ada, card))["activity"][0]["kind"] == "file_removed"


async def test_a_deleted_file_or_account_leaves_the_card(app: FastAPI, join: Join) -> None:
    ada, bob = await join("ada"), await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    board = await make_board(ada, team)
    card = await add_card(ada, (await lists_of(ada, board))[0])
    url = f"/api/cards/{card}/files"
    mine, theirs = await upload(app, ada), await upload(app, bob)
    await ok(ada.post(url, json={"file_id": mine}))
    await ok(bob.post(url, json={"file_id": theirs}))
    await ok(ada.delete(f"/api/files/{mine}"))
    assert [row["id"] for row in (await card_of(ada, card))["files"]] == [theirs]
    async with app.state.sessions.begin() as session:
        await session.execute(delete(User).where(User.email == "bob@example.com"))
    shown = await card_of(ada, card)
    assert (shown["files"], shown["file_count"]) == ([], 0)
    await refused(ada.get(f"{url}/{theirs}/download"), 404, NO_FILE)


async def test_a_file_deleted_while_being_attached_is_on_no_card(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    card = await add_card(ada, (await lists_of(ada, board))[0])
    file = await upload(app, ada)
    answers = await together(
        app,
        "card_files",
        ada.delete(f"/api/files/{file}"),
        ada.post(f"/api/cards/{card}/files", json={"file_id": file}),
    )
    assert codes_of(answers) == [204, 422]
    assert (await card_of(ada, card))["files"] == []


async def test_every_member_is_told_after_each_change(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    platform = use(app, Silent())
    members = {str(await user_id(app, name)) for name in ("ada", "bob")}

    def told(*boards: str) -> None:
        sent = {
            (channel, event, data["kind"], data["id"]) for channel, event, data in platform.sent
        }
        assert sent == {
            (platform.user_channel(user), "changed", "board", board)
            for user in members
            for board in boards
        }
        platform.sent.clear()

    board = await make_board(ada, team)
    told(board)
    other = await make_board(ada, team)
    platform.sent.clear()
    todo, there = (await lists_of(ada, board))[0], (await lists_of(ada, other))[0]
    card = await add_card(ada, todo)
    told(board)
    await board_of(ada, board)
    assert platform.sent == []
    me = await user_id(app, "bob")
    await ok(ada.post(f"/api/cards/{card}/people/{me}"))
    told(board)
    file = await upload(app, ada)
    await ok(ada.post(f"/api/cards/{card}/files", json={"file_id": file}))
    platform.sent.clear()
    await ok(ada.post(f"/api/cards/{card}/move", json={"list_id": there, "before": None}))
    told(board, other)
    await ok(ada.delete(f"/api/files/{file}"))
    assert [data for _, _, data in platform.sent if data["kind"] == "board"] == [
        {"kind": "board", "id": other}
    ] * 2
    platform.sent.clear()
    members.discard(str(me))
    await ok(ada.delete(f"/api/teams/{team}/people/{me}"))
    told(other)


async def test_a_card_shows_its_links_and_an_imported_comment_its_writer(
    app: FastAPI, join: Join
) -> None:
    ada, bob = await join("ada"), await join("bob")
    team = await make_team(ada)
    await add(app, team, "bob", "member")
    board = await make_board(ada, team)
    card = await add_card(ada, (await lists_of(ada, board))[0])
    link = uuid4()
    async with app.state.sessions.begin() as session:
        session.add(
            CardLink(id=link, card_id=UUID(card), name="Spec", url="https://example.com/spec")
        )
        session.add(CardComment(card_id=UUID(card), user_id=None, writer="Old Writer", text="Hi"))
    shown = await card_of(ada, card)
    assert shown["links"] == [{"id": str(link), "name": "Spec", "url": "https://example.com/spec"}]
    [comment] = shown["comments"]
    assert (comment["name"], comment["user_id"]) == ("Old Writer", None)
    # Nobody's account is behind it: a member cannot change or delete it, an owner can delete it.
    await refused(ada.post(f"/api/comments/{comment['id']}", json={"text": "x"}), 403, NOT_ALLOWED)
    await refused(bob.delete(f"/api/comments/{comment['id']}"), 403, NOT_ALLOWED)
    await ok(ada.delete(f"/api/comments/{comment['id']}"))
    await ok(ada.delete(f"/api/links/{link}"))
    shown = await card_of(ada, card)
    assert (shown["links"], shown["comments"]) == ([], [])


async def test_a_failed_update_is_logged_and_changes_nothing(
    app: FastAPI, join: Join, caplog: pytest.LogCaptureFixture
) -> None:
    ada = await join("ada")
    board = await make_board(ada, await make_team(ada))
    use(app, Silent())
    sessions = app.state.sessions

    class Broken:
        calls = 0

        def __call__(self) -> object:
            # The request's own session works; the one for the update does not.
            self.calls += 1
            if self.calls > 1:
                raise ConnectionError("secret address")
            return sessions()

    app.state.sessions = Broken()
    with caplog.at_level(logging.WARNING):
        await ok(ada.post(f"/api/boards/{board}", json={"title": "New"}))
    app.state.sessions = sessions
    assert "Live update not sent: ConnectionError" in caplog.text
    assert "secret address" not in caplog.text
    assert (await board_of(ada, board))["title"] == "New"
    await archive(ada, "boards", board)
