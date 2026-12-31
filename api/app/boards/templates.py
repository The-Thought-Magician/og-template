"""Templates: six of ours, kept in code, and a copy of any board that makes a new one.

A copy is a fixed number of statements, whatever the size of the board. Each new id is the md5 of
the new board's id and the old id, so a reference finds its new row without a map of old to new.
"""

from collections import Counter
from typing import Any, TypedDict
from uuid import UUID

from sqlalchemy import ColumnElement, String, Uuid, cast, func, insert, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import QueryableAttribute

from app.models import (
    Board,
    BoardLabel,
    BoardList,
    BoardRule,
    Card,
    CardLabel,
    CardLink,
    Checklist,
    ChecklistItem,
)


class Note(TypedDict):
    list_name: str
    title: str
    description: str
    labels: tuple[str, ...]
    steps: tuple[str, ...]


class Sample(TypedDict):
    key: str
    title: str
    about: str
    colour: str
    lists: tuple[str, ...]
    labels: dict[str, str]
    cards: tuple[Note, ...]


OURS: tuple[Sample, ...] = (
    {
        "key": "weekly-plan",
        "title": "Weekly plan",
        "about": "Plan the week, with one card for each task.",
        "colour": "blue",
        "lists": ("Ideas", "This week", "Doing", "Done"),
        "labels": {"Urgent": "red", "Waiting": "yellow"},
        "cards": (
            {
                "list_name": "This week",
                "title": "Team meeting",
                "description": "Set the time and the agenda.",
                "labels": (),
                "steps": (),
            },
            {
                "list_name": "This week",
                "title": "Review last week",
                "description": "",
                "labels": ("Urgent",),
                "steps": ("Write down what was done", "Note what was missed", "Pick three goals"),
            },
            {
                "list_name": "Ideas",
                "title": "Try a shorter weekly report",
                "description": "",
                "labels": ("Waiting",),
                "steps": (),
            },
        ),
    },
    {
        "key": "product-launch",
        "title": "Product launch",
        "about": "Plan a launch, from the first draft to the announcement.",
        "colour": "purple",
        "lists": ("Backlog", "Doing", "Ready", "Launched"),
        "labels": {"Marketing": "pink", "Engineering": "blue", "Blocked": "red"},
        "cards": (
            {
                "list_name": "Backlog",
                "title": "Announcement post",
                "description": "Draft the post for the blog and the newsletter.",
                "labels": ("Marketing",),
                "steps": (),
            },
            {
                "list_name": "Doing",
                "title": "Build the demo",
                "description": "",
                "labels": ("Engineering",),
                "steps": ("Pick the features to show", "Record the screen", "Add captions"),
            },
            {
                "list_name": "Ready",
                "title": "Pricing page",
                "description": "",
                "labels": ("Engineering",),
                "steps": (),
            },
            {
                "list_name": "Doing",
                "title": "Waiting for legal review",
                "description": "",
                "labels": ("Blocked",),
                "steps": (),
            },
        ),
    },
    {
        "key": "hiring",
        "title": "Hiring",
        "about": "Follow each candidate from the application to the offer.",
        "colour": "green",
        "lists": ("Applied", "Interview", "Offer", "Hired"),
        "labels": {"Referral": "green", "Remote": "blue"},
        "cards": (
            {
                "list_name": "Applied",
                "title": "Review applications",
                "description": "Read each one and mark it yes or no.",
                "labels": ("Referral",),
                "steps": ("Check the role is still open", "Reply to every applicant"),
            },
            {
                "list_name": "Interview",
                "title": "Panel for candidate A",
                "description": "Book the room and share the question list.",
                "labels": ("Remote",),
                "steps": (),
            },
            {
                "list_name": "Offer",
                "title": "Offer for candidate B",
                "description": "Agree the pay with the hiring manager first.",
                "labels": (),
                "steps": (),
            },
        ),
    },
    {
        "key": "content-calendar",
        "title": "Content calendar",
        "about": "Plan posts and articles by the day they go out.",
        "colour": "orange",
        "lists": ("Ideas", "Writing", "Ready", "Published"),
        "labels": {"Blog": "blue", "Social": "pink"},
        "cards": (
            {
                "list_name": "Writing",
                "title": "How-to article",
                "description": "Show one task from start to finish.",
                "labels": ("Blog",),
                "steps": ("Outline the steps", "Add two screenshots", "Ask a colleague to read it"),
            },
            {
                "list_name": "Ideas",
                "title": "Short video",
                "description": "A thirty second clip for social media.",
                "labels": ("Social",),
                "steps": (),
            },
            {
                "list_name": "Ready",
                "title": "Newsletter",
                "description": "Three links and one short note.",
                "labels": ("Blog",),
                "steps": (),
            },
        ),
    },
    {
        "key": "bug-tracker",
        "title": "Bug tracker",
        "about": "Log each bug, see how urgent it is, and close it.",
        "colour": "red",
        "lists": ("New", "In progress", "Fixed", "Closed"),
        "labels": {"Crash": "red", "Small": "grey", "Customer": "orange"},
        "cards": (
            {
                "list_name": "New",
                "title": "Page does not load on phones",
                "description": "Seen on two phones in the last week.",
                "labels": ("Crash",),
                "steps": ("Reproduce it", "Find the cause", "Test on two phones"),
            },
            {
                "list_name": "New",
                "title": "Typo on the sign-up page",
                "description": "",
                "labels": ("Small",),
                "steps": (),
            },
            {
                "list_name": "In progress",
                "title": "Export file is empty",
                "description": "A customer reports it.",
                "labels": ("Customer",),
                "steps": (),
            },
        ),
    },
    {
        "key": "event",
        "title": "Event",
        "about": "Organise a meetup, a talk or a party, step by step.",
        "colour": "yellow",
        "lists": ("Planning", "Booked", "On the day", "Done"),
        "labels": {"Venue": "blue", "Food": "orange", "Budget": "green"},
        "cards": (
            {
                "list_name": "Planning",
                "title": "Pick a date",
                "description": "",
                "labels": (),
                "steps": ("Check the venue calendar", "Ask three people", "Set the date"),
            },
            {
                "list_name": "Planning",
                "title": "Book the room",
                "description": "",
                "labels": ("Venue",),
                "steps": (),
            },
            {
                "list_name": "Booked",
                "title": "Order food",
                "description": "For about thirty people.",
                "labels": ("Food",),
                "steps": (),
            },
            {
                "list_name": "Booked",
                "title": "Set the budget",
                "description": "",
                "labels": ("Budget",),
                "steps": (),
            },
        ),
    },
)


async def make_ours(
    session: AsyncSession, team_id: UUID, title: str, colour: str, sample: Sample
) -> Board:
    """Makes a board from one of ours. Call with the team locked."""
    board = Board(team_id=team_id, title=title, colour=colour)
    session.add(board)
    await session.flush()
    lists = {
        name: BoardList(board_id=board.id, title=name, position=position)
        for position, name in enumerate(sample["lists"], 1)
    }
    labels = {
        name: BoardLabel(board_id=board.id, name=name, colour=shade)
        for name, shade in sample["labels"].items()
    }
    session.add_all([*lists.values(), *labels.values()])
    await session.flush()
    places: Counter[str] = Counter()
    cards: list[Card] = []
    for note in sample["cards"]:
        places[note["list_name"]] += 1
        cards.append(
            Card(
                board_id=board.id,
                list_id=lists[note["list_name"]].id,
                title=note["title"],
                description=note["description"],
                position=places[note["list_name"]],
            )
        )
    session.add_all(cards)
    await session.flush()
    for card, note in zip(cards, sample["cards"], strict=True):
        session.add_all(
            CardLabel(card_id=card.id, label_id=labels[name].id) for name in note["labels"]
        )
        if note["steps"]:
            checklist = Checklist(card_id=card.id, title="Steps", position=1)
            session.add(checklist)
            await session.flush()
            session.add_all(
                ChecklistItem(checklist_id=checklist.id, text=text, position=position)
                for position, text in enumerate(note["steps"], 1)
            )
    await session.flush()
    return board


def fresh(target: UUID, old: QueryableAttribute[Any] | ColumnElement[Any]) -> ColumnElement[UUID]:
    """The id a row gets in the copy: the same for the same old id, and null for null."""
    return cast(func.md5(literal(str(target)) + cast(old, String)), Uuid)


async def copy_board(session: AsyncSession, source: UUID, target: UUID) -> None:
    """Copies a board into an empty one of the same team, template or not.

    Copied: lists, labels, cards with their labels, links, checklists with nothing ticked, and
    rules, except rules that assign a person. Not copied: people, due dates, comments, files,
    activity, archived things and the share link. Call with the source locked, so the copy sees
    no change half made.
    """
    lists = select(BoardList.id).where(
        BoardList.board_id == source, BoardList.archived_at.is_(None)
    )
    cards = (
        select(Card.id)
        .join(BoardList, BoardList.id == Card.list_id)
        .where(Card.board_id == source, Card.archived_at.is_(None), BoardList.archived_at.is_(None))
    )
    here = cast(literal(str(target)), Uuid)
    await session.execute(
        insert(BoardList).from_select(
            ["id", "board_id", "title", "position"],
            select(fresh(target, BoardList.id), here, BoardList.title, BoardList.position).where(
                BoardList.id.in_(lists)
            ),
        )
    )
    await session.execute(
        insert(BoardLabel).from_select(
            ["id", "board_id", "name", "colour", "created_at"],
            select(
                fresh(target, BoardLabel.id),
                here,
                BoardLabel.name,
                BoardLabel.colour,
                BoardLabel.created_at,
            ).where(BoardLabel.board_id == source),
        )
    )
    await session.execute(
        insert(Card).from_select(
            ["id", "board_id", "list_id", "title", "description", "position"],
            select(
                fresh(target, Card.id),
                here,
                fresh(target, Card.list_id),
                Card.title,
                Card.description,
                Card.position,
            ).where(Card.id.in_(cards)),
        )
    )
    await session.execute(
        insert(CardLabel).from_select(
            ["card_id", "label_id"],
            select(fresh(target, CardLabel.card_id), fresh(target, CardLabel.label_id)).where(
                CardLabel.card_id.in_(cards)
            ),
        )
    )
    await session.execute(
        insert(CardLink).from_select(
            ["id", "card_id", "name", "url", "created_at"],
            select(
                fresh(target, CardLink.id),
                fresh(target, CardLink.card_id),
                CardLink.name,
                CardLink.url,
                CardLink.created_at,
            ).where(CardLink.card_id.in_(cards)),
        )
    )
    await session.execute(
        insert(Checklist).from_select(
            ["id", "card_id", "title", "position"],
            select(
                fresh(target, Checklist.id),
                fresh(target, Checklist.card_id),
                Checklist.title,
                Checklist.position,
            ).where(Checklist.card_id.in_(cards)),
        )
    )
    await session.execute(
        insert(ChecklistItem).from_select(
            ["id", "checklist_id", "text", "position"],
            select(
                fresh(target, ChecklistItem.id),
                fresh(target, ChecklistItem.checklist_id),
                ChecklistItem.text,
                ChecklistItem.position,
            )
            .join(Checklist, Checklist.id == ChecklistItem.checklist_id)
            .where(Checklist.card_id.in_(cards)),
        )
    )
    await session.execute(
        insert(BoardRule).from_select(
            [
                "id",
                "board_id",
                "trigger",
                "list_id",
                "label_id",
                "action",
                "to_list_id",
                "with_label_id",
                "days",
                "created_at",
            ],
            select(
                fresh(target, BoardRule.id),
                here,
                BoardRule.trigger,
                fresh(target, BoardRule.list_id),
                fresh(target, BoardRule.label_id),
                BoardRule.action,
                fresh(target, BoardRule.to_list_id),
                fresh(target, BoardRule.with_label_id),
                BoardRule.days,
                BoardRule.created_at,
            ).where(
                BoardRule.board_id == source,
                BoardRule.action != "assign",
                or_(BoardRule.list_id.is_(None), BoardRule.list_id.in_(lists)),
                or_(BoardRule.to_list_id.is_(None), BoardRule.to_list_id.in_(lists)),
            ),
        )
    )
