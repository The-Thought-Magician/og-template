"""Imports a board from the JSON file that Trello's own menu exports.

The file is hostile. Each field is read by hand: a value of the wrong type, an entry with no id,
an id that points nowhere or repeats is left out and counted, and a text longer than ours is cut.
Nothing from the file reaches the database before it has passed here. Reading runs off the
event loop, and the whole import is one transaction.
"""

import asyncio
import json
import math
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser
from app.boards.boards import (
    LABELS_PER_BOARD,
    LISTS_PER_BOARD,
    BoardSummary,
    check_board_room,
    summary,
)
from app.boards.cards import CARDS_PER_BOARD
from app.boards.fields import TEXT_LENGTH, TITLE_LENGTH, sensible
from app.boards.updates import Teller
from app.config import AppSettings
from app.db import Session
from app.models import (
    Board,
    BoardLabel,
    BoardList,
    Card,
    CardComment,
    CardLabel,
    CardLink,
    Checklist,
    ChecklistItem,
)
from app.teams import find_team

router = APIRouter(prefix="/api")

MAX_FILE_BYTES = 20 * 1024 * 1024
BATCH = 1000
LINKS_PER_CARD = 50
CHECKLISTS_PER_CARD = 20
ITEMS_PER_CHECKLIST = 100
URL_LENGTH = 2000
WRITER_DEFAULT = "Trello member"
# Trello's colours; the ones we lack are a near shade, and any other becomes grey.
LABEL_COLOURS = {
    "green": "green",
    "yellow": "yellow",
    "orange": "orange",
    "red": "red",
    "purple": "purple",
    "blue": "blue",
    "sky": "blue",
    "lime": "green",
    "pink": "pink",
    "black": "grey",
}
TOO_LARGE = "The file is larger than 20 MB."
NOT_JSON = "The file is not valid JSON."
NOT_TRELLO = "This file is not a board exported from Trello."

Row = dict[str, object]
Tally = Counter[str]


class Counts(BaseModel):
    lists: int
    cards: int
    comments: int
    links: int


class Imported(BaseModel):
    board: BoardSummary
    counts: Counts
    # What was left out or cut, by reason, for the reasons that happened.
    left_out: dict[str, int]


@dataclass
class Plan:
    board_id: UUID
    title: str
    lists: list[Row]
    labels: list[Row]
    cards: list[Row]
    card_labels: list[Row]
    links: list[Row]
    checklists: list[Row]
    items: list[Row]
    comments: list[Row]
    left_out: dict[str, int]


def cut(text: str, limit: int, tally: Tally) -> str:
    if len(text) <= limit:
        return text
    tally["cut"] += 1
    return text[:limit]


def line(value: object, limit: int, tally: Tally) -> str:
    """A name or a title: one line of ordinary characters."""
    if not isinstance(value, str):
        return ""
    kept = "".join(c for c in value if unicodedata.category(c) not in ("Cc", "Cs"))
    return cut(" ".join(kept.split()), limit, tally)


def block(value: object, limit: int, tally: Tally) -> str:
    """A description or a comment: any characters but NUL and lone surrogates."""
    if not isinstance(value, str):
        return ""
    kept = "".join(c for c in value if c != "\x00" and unicodedata.category(c) != "Cs")
    return cut(kept.strip(), limit, tally)


def when(value: object) -> datetime | None:
    """A Trello date we can store: with a time zone, and a year we keep."""
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        moment = datetime.fromisoformat(value)
        return sensible(moment) if moment.tzinfo else None
    except (ValueError, OverflowError):
        return None


def number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        found = float(value)
    except OverflowError:
        return None
    return found if math.isfinite(found) else None


def listed(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def dicts(entries: list[object], tally: Tally) -> list[dict[str, object]]:
    """The entries that are objects. Any other entry is counted and left out."""
    found: list[dict[str, object]] = []
    for entry in entries:
        if isinstance(entry, dict):
            found.append(entry)
        else:
            tally["unreadable"] += 1
    return found


def records(entries: list[object], tally: Tally) -> list[dict[str, object]]:
    """The objects with a text id, each id once."""
    seen: set[str] = set()
    found: list[dict[str, object]] = []
    for entry in dicts(entries, tally):
        key = entry.get("id")
        if not isinstance(key, str):
            tally["unreadable"] += 1
        elif key in seen:
            tally["repeated"] += 1
        else:
            seen.add(key)
            found.append(entry)
    return found


def in_order(entries: list[dict[str, object]]) -> list[dict[str, object]]:
    """Trello's positions. An entry without a usable one goes last, in file order."""
    return sorted(
        entries,
        key=lambda entry: (number(entry.get("pos")) is None, number(entry.get("pos")) or 0.0),
    )


def lookup(ids: dict[str, UUID], key: object) -> UUID | None:
    return ids.get(key) if isinstance(key, str) else None


def web_link(value: object) -> str | None:
    """The address, when it is an http or https address of a length we keep."""
    if not isinstance(value, str):
        return None
    address = value.strip()
    if not address or len(address) > URL_LENGTH:
        return None
    if any(unicodedata.category(c) in ("Cc", "Cs") for c in address):
        return None
    try:
        parts = urlsplit(address)
    except ValueError:
        return None
    return address if parts.scheme in ("http", "https") and parts.netloc else None


def check_room(count: int, most: int, noun: str) -> None:
    if count > most:
        raise HTTPException(422, f"A board holds {most} {noun}. This file has {count}.")


def lists_of(
    entries: list[object], board_id: UUID, now: datetime, tally: Tally
) -> tuple[list[Row], dict[str, UUID]]:
    rows: list[Row] = []
    ids: dict[str, UUID] = {}
    for position, entry in enumerate(in_order(records(entries, tally)), 1):
        row_id = uuid4()
        ids[str(entry["id"])] = row_id
        rows.append(
            {
                "id": row_id,
                "board_id": board_id,
                "title": line(entry.get("name"), TITLE_LENGTH, tally) or "Untitled list",
                "position": position,
                "archived_at": now if entry.get("closed") is True else None,
            }
        )
    return rows, ids


def labels_of(
    entries: list[object], board_id: UUID, now: datetime, tally: Tally
) -> tuple[list[Row], dict[str, UUID]]:
    rows: list[Row] = []
    ids: dict[str, UUID] = {}
    for entry in records(entries, tally):
        # A label without a name is called by its colour.
        name = line(entry.get("name"), TITLE_LENGTH, tally) or line(
            entry.get("color"), TITLE_LENGTH, tally
        )
        if not name:
            tally["unreadable"] += 1
            continue
        row_id = uuid4()
        ids[str(entry["id"])] = row_id
        rows.append(
            {
                "id": row_id,
                "board_id": board_id,
                "name": name,
                "colour": LABEL_COLOURS.get(str(entry.get("color")), "grey"),
                "created_at": now + timedelta(microseconds=len(rows)),
            }
        )
    return rows, ids


def cards_of(
    entries: list[object],
    board_id: UUID,
    list_ids: dict[str, UUID],
    label_ids: dict[str, UUID],
    now: datetime,
    tally: Tally,
) -> tuple[list[Row], list[Row], list[Row], dict[str, UUID]]:
    cards: list[Row] = []
    card_labels: list[Row] = []
    links: list[Row] = []
    ids: dict[str, UUID] = {}
    places: Counter[UUID] = Counter()
    for entry in in_order(records(entries, tally)):
        list_id = lookup(list_ids, entry.get("idList"))
        if list_id is None:
            tally["dangling"] += 1
            continue
        places[list_id] += 1
        card_id = uuid4()
        ids[str(entry["id"])] = card_id
        due = entry.get("due")
        moment = when(due)
        if moment is None and due is not None:
            tally["due"] += 1
        cards.append(
            {
                "id": card_id,
                "board_id": board_id,
                "list_id": list_id,
                "title": line(entry.get("name"), TITLE_LENGTH, tally) or "Untitled card",
                "description": block(entry.get("desc"), TEXT_LENGTH, tally),
                "due_at": moment,
                "due_done": entry.get("dueComplete") is True,
                "position": places[list_id],
                "archived_at": now if entry.get("closed") is True else None,
            }
        )
        held: set[UUID] = set()
        for key in listed(entry.get("idLabels")):
            label_id = lookup(label_ids, key)
            if label_id is not None and label_id not in held:
                held.add(label_id)
                card_labels.append({"card_id": card_id, "label_id": label_id})
        card_links = 0
        for attachment in dicts(listed(entry.get("attachments")), tally):
            if card_links == LINKS_PER_CARD:
                tally["extra_links"] += 1
                continue
            address = web_link(attachment.get("url"))
            if address is None:
                tally["not_web"] += 1
                continue
            card_links += 1
            links.append(
                {
                    "id": uuid4(),
                    "card_id": card_id,
                    "name": line(attachment.get("name"), TITLE_LENGTH, tally) or address,
                    "url": address,
                    "created_at": now + timedelta(microseconds=len(links)),
                }
            )
    return cards, card_labels, links, ids


def checklists_of(
    entries: list[object], card_ids: dict[str, UUID], tally: Tally
) -> tuple[list[Row], list[Row]]:
    checklists: list[Row] = []
    items: list[Row] = []
    held: Counter[UUID] = Counter()
    for entry in in_order(records(entries, tally)):
        card_id = lookup(card_ids, entry.get("idCard"))
        if card_id is None:
            tally["dangling"] += 1
            continue
        held[card_id] += 1
        if held[card_id] > CHECKLISTS_PER_CARD:
            tally["extra_checklists"] += 1
            continue
        checklist_id = uuid4()
        checklists.append(
            {
                "id": checklist_id,
                "card_id": card_id,
                "title": line(entry.get("name"), TITLE_LENGTH, tally) or "Checklist",
                "position": held[card_id],
            }
        )
        for position, item in enumerate(in_order(dicts(listed(entry.get("checkItems")), tally)), 1):
            if position > ITEMS_PER_CHECKLIST:
                tally["extra_items"] += 1
                continue
            items.append(
                {
                    "id": uuid4(),
                    "checklist_id": checklist_id,
                    "text": line(item.get("name"), TITLE_LENGTH, tally) or "Item",
                    "done": item.get("state") == "complete",
                    "position": position,
                }
            )
    return checklists, items


def comments_of(
    entries: list[object], card_ids: dict[str, UUID], now: datetime, tally: Tally
) -> list[Row]:
    rows: list[Row] = []
    for action in dicts(entries, tally):
        if action.get("type") != "commentCard":
            continue
        data = action.get("data")
        if not isinstance(data, dict):
            tally["unreadable"] += 1
            continue
        card = data.get("card")
        card_id = lookup(card_ids, card.get("id") if isinstance(card, dict) else None)
        if card_id is None:
            tally["dangling"] += 1
            continue
        text = block(data.get("text"), TEXT_LENGTH, tally)
        if not text:
            tally["unreadable"] += 1
            continue
        creator = action.get("memberCreator")
        who = creator if isinstance(creator, dict) else {}
        writer = (
            line(who.get("fullName"), TITLE_LENGTH, tally)
            or line(who.get("username"), TITLE_LENGTH, tally)
            or WRITER_DEFAULT
        )
        rows.append(
            {
                "id": uuid4(),
                "card_id": card_id,
                "user_id": None,
                "text": text,
                "writer": writer,
                "created_at": when(action.get("date")) or now,
            }
        )
    return rows


def read(raw: bytes) -> Plan:
    """Checks the file and turns it into rows. Runs off the event loop, and writes nothing."""
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise HTTPException(422, NOT_JSON) from None
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("lists"), list)
        or not isinstance(data.get("cards"), list)
    ):
        raise HTTPException(422, NOT_TRELLO)
    tally: Tally = Counter()
    now = datetime.now(UTC)
    board_id = uuid4()
    title = line(data.get("name"), TITLE_LENGTH, tally) or "Imported from Trello"
    lists, list_ids = lists_of(data["lists"], board_id, now, tally)
    labels, label_ids = labels_of(listed(data.get("labels")), board_id, now, tally)
    cards, card_labels, links, card_ids = cards_of(
        data["cards"], board_id, list_ids, label_ids, now, tally
    )
    checklists, items = checklists_of(listed(data.get("checklists")), card_ids, tally)
    comments = comments_of(listed(data.get("actions")), card_ids, now, tally)
    check_room(len(lists), LISTS_PER_BOARD, "lists")
    check_room(len(labels), LABELS_PER_BOARD, "labels")
    check_room(len(cards), CARDS_PER_BOARD, "cards")
    return Plan(
        board_id=board_id,
        title=title,
        lists=lists,
        labels=labels,
        cards=cards,
        card_labels=card_labels,
        links=links,
        checklists=checklists,
        items=items,
        comments=comments,
        left_out=dict(tally),
    )


async def body_of(request: Request) -> bytes:
    """The whole file, refused as soon as it is larger than the limit: nothing is parsed first."""
    size = 0
    chunks: list[bytes] = []
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_FILE_BYTES:
            raise HTTPException(413, TOO_LARGE)
        chunks.append(chunk)
    return b"".join(chunks)


async def store(session: AsyncSession, team_id: UUID, plan: Plan) -> Board:
    board = Board(id=plan.board_id, team_id=team_id, title=plan.title, colour="blue")
    session.add(board)
    await session.flush()
    tables = (
        (BoardList, plan.lists),
        (BoardLabel, plan.labels),
        (Card, plan.cards),
        (CardLabel, plan.card_labels),
        (CardLink, plan.links),
        (Checklist, plan.checklists),
        (ChecklistItem, plan.items),
        (CardComment, plan.comments),
    )
    for model, rows in tables:
        for start in range(0, len(rows), BATCH):
            await session.execute(insert(model), rows[start : start + BATCH])
    return board


@router.post("/teams/{team_id}/import/trello", status_code=201)
async def import_trello(
    team_id: UUID,
    request: Request,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
    tell: Teller,
) -> Imported:
    # Read before the rollback below, which expires the loaded user.
    user_id = user.id
    await find_team(session, team_id, user_id, "member")
    # The file can take a while to arrive, so no transaction is held meanwhile.
    await session.rollback()
    raw = await body_of(request)
    plan = await asyncio.to_thread(read, raw)
    await find_team(session, team_id, user_id, "member", lock=True)
    await check_board_room(session, team_id, settings)
    board = await store(session, team_id, plan)
    await session.commit()
    tell(team_id, board.id)
    return Imported(
        board=summary(board),
        counts=Counts(
            lists=len(plan.lists),
            cards=len(plan.cards),
            comments=len(plan.comments),
            links=len(plan.links),
        ),
        left_out=plan.left_out,
    )
