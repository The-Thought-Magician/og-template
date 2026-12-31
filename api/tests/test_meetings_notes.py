"""Notes from a meeting's text: the cut into pieces, the names and dates that are matched, the
joining of the pieces, and the AI call itself. The writer is a script of answers, so no model is
called."""

import json
from datetime import date
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException
from test_ai_requests import Scripted

from app.ai import Ai
from app.meetings.notes import (
    PIECE_CHARS,
    Notes,
    Piece,
    ProposedTask,
    clean,
    day_of,
    merge,
    parts_done,
    people_of,
    pieces,
    when_of,
    who_of,
    write_notes,
)
from app.models import Meeting, MeetingPart, Team, TeamMember, User


def answer(
    summary: str, decisions: list[str] | None = None, tasks: list[dict[str, object]] | None = None
) -> str:
    return json.dumps({"summary": summary, "decisions": decisions or [], "tasks": tasks or []})


def piece(summary: str, *tasks: ProposedTask, decisions: list[str] | None = None) -> Piece:
    return Piece(summary=summary, decisions=decisions or [], tasks=list(tasks))


def ai_with(app: FastAPI, writer: Scripted) -> Ai:
    return Ai(app.state.sessions(), writer, None, uuid4(), date(2026, 12, 31))


def test_a_short_transcript_is_one_piece() -> None:
    assert pieces("Hello there.") == ["Hello there."]


def test_an_empty_or_blank_transcript_has_no_pieces() -> None:
    assert pieces("") == []
    assert pieces(" \n  \n") == []


def test_a_long_transcript_is_cut_at_line_ends_and_keeps_every_word() -> None:
    text = "".join(f"line {number} with some words\n" for number in range(2000))
    found = pieces(text)
    assert len(found) > 1
    assert all(len(item) <= PIECE_CHARS for item in found)
    assert "\n".join(found).split() == text.split()


def test_a_line_longer_than_a_piece_is_cut_at_the_limit() -> None:
    found = pieces("a" * (PIECE_CHARS * 2 + 5))
    assert [len(item) for item in found] == [PIECE_CHARS, PIECE_CHARS, 5]


def test_a_newline_at_the_very_start_does_not_make_an_empty_piece() -> None:
    found = pieces("\n" + "b" * (PIECE_CHARS + 1))
    assert found[0] == "\n" + "b" * (PIECE_CHARS - 1)
    assert all(item.strip() for item in found)


def test_blank_text_after_a_cut_is_not_sent() -> None:
    found = pieces("a" * PIECE_CHARS + "\n" + "   ")
    assert found == ["a" * PIECE_CHARS]


def test_a_name_is_matched_only_when_exactly_one_member_has_it() -> None:
    dana = uuid4()
    people = {"dana": dana}
    assert who_of(None, people) is None
    assert who_of("   ", people) is None
    assert who_of(" Dana ", people) == who_of("Dana", people)
    matched = who_of(" Dana ", people)
    assert matched is not None
    assert matched.text == "Dana"
    assert matched.user == dana
    unknown = who_of("Sam", people)
    assert unknown is not None
    assert unknown.user is None


def test_a_real_date_is_kept_and_any_other_text_stays_text() -> None:
    assert day_of("2026-01-31") == date(2026, 1, 31)
    assert day_of("2026-02-31") is None
    assert day_of("Friday") is None
    assert when_of(None) is None
    assert when_of("  ") is None
    assert when_of(" 2026-01-31 ") is not None
    friday = when_of("Friday")
    assert friday is not None
    assert friday.text == "Friday"
    assert friday.day is None


def test_pieces_are_joined_in_order_and_blank_entries_are_left_out() -> None:
    dana = uuid4()
    people = {"dana": dana}
    notes = merge(
        [
            piece(
                "Plan the launch.",
                ProposedTask(text="Book the room", who="Dana", due="2026-01-31"),
                ProposedTask(text="   "),
                decisions=["Launch on Monday", "  "],
            ),
            piece("   ", ProposedTask(text="Call Ana", who="Ana", due="Friday")),
            piece("Close.", decisions=["Budget agreed"]),
        ],
        people,
    )
    assert notes.summary == "Plan the launch. Close."
    assert notes.decisions == ["Launch on Monday", "Budget agreed"]
    assert [task.text for task in notes.tasks] == ["Book the room", "Call Ana"]
    first, second = notes.tasks
    assert first.who is not None and first.who.user == dana
    assert first.when is not None and first.when.day == date(2026, 1, 31)
    assert second.who is not None and second.who.user is None
    assert second.when is not None and second.when.day is None
    assert len({task.id for task in notes.tasks}) == 2


async def test_names_are_taken_from_one_team_and_a_name_held_twice_is_not_matched(
    app: FastAPI,
) -> None:
    async with app.state.sessions.begin() as session:
        team = Team(name="Crew")
        session.add(team)
        await session.flush()
        ana = User(email="ana@example.com", name="Ana")
        dana_one = User(email="dana1@example.com", name=" Dana ")
        dana_two = User(email="dana2@example.com", name="dana")
        blank = User(email="blank@example.com", name="   ")
        outside = User(email="out@example.com", name="Out")
        session.add_all([ana, dana_one, dana_two, blank, outside])
        await session.flush()
        for member in (ana, dana_one, dana_two, blank):
            session.add(TeamMember(team_id=team.id, user_id=member.id, role="member"))
        team_id = team.id
        ana_id = ana.id
    async with app.state.sessions() as session:
        found = await people_of(session, team_id)
        assert found == {"ana": ana_id}
        assert await people_of(session, None) == {}


async def test_the_notes_are_written_piece_by_piece_with_the_text_as_content(
    app: FastAPI,
) -> None:
    writer = Scripted(
        answer(
            "First.",
            ["Launch on Monday"],
            [{"text": "Book the room", "who": "Dana", "due": "2026-01-31"}],
        ),
    )
    notes = await write_notes(ai_with(app, writer), "Dana: book the room.", {"dana": UUID(int=1)})
    assert notes.summary == "First."
    assert notes.decisions == ["Launch on Monday"]
    [task] = notes.tasks
    assert task.who is not None and task.who.user == UUID(int=1)
    assert task.when is not None and task.when.day == date(2026, 1, 31)
    [sent] = writer.prompts
    assert '<content label="transcript">' in sent.messages[0].content
    assert "Dana: book the room." in sent.messages[0].content


async def test_a_meeting_too_long_for_notes_is_refused_before_any_call(app: FastAPI) -> None:
    writer = Scripted()
    with pytest.raises(HTTPException) as refused:
        await write_notes(ai_with(app, writer), "a" * (PIECE_CHARS * 41), {})
    assert refused.value.status_code == 422
    assert writer.prompts == []


async def test_parts_are_all_heard_only_when_there_is_one_and_every_one_is_done(
    app: FastAPI,
) -> None:
    async with app.state.sessions.begin() as session:
        owner = User(email="owner@example.com")
        session.add(owner)
        await session.flush()
        meeting = Meeting(owner_id=owner.id, title="Weekly")
        session.add(meeting)
        await session.flush()
        meeting_id = meeting.id
    async with app.state.sessions.begin() as session:
        assert await parts_done(session, meeting_id) is False
        session.add(
            MeetingPart(
                meeting_id=meeting_id,
                number=1,
                key=f"meetings/{meeting_id}/1",
                content_type="audio/webm",
                size=10,
                state="done",
            )
        )
    async with app.state.sessions.begin() as session:
        assert await parts_done(session, meeting_id) is True
        session.add(
            MeetingPart(
                meeting_id=meeting_id,
                number=2,
                key=f"meetings/{meeting_id}/2",
                content_type="audio/webm",
                size=10,
                state="transcribing",
            )
        )
    async with app.state.sessions() as session:
        assert await parts_done(session, meeting_id) is False


def test_the_notes_model_keeps_the_shape_the_page_reads() -> None:
    task_id = UUID(int=7)
    notes = Notes.model_validate(
        {
            "summary": "s",
            "decisions": [],
            "tasks": [{"id": str(task_id), "text": "t", "who": None, "when": None}],
        }
    )
    assert notes.tasks[0].id == task_id
    assert ProposedTask(text="t").due is None


def test_control_characters_are_dropped_from_the_notes() -> None:
    assert clean("a\x00b\tc\nd\x7f") == "ab\tc\nd"
    answers = [
        Piece(
            summary="Sum\x01",
            decisions=["Decide\x00", "\x00"],
            tasks=[ProposedTask(text="Task\x0c", who=None, due=None)],
        ),
        Piece(
            summary="\x00",
            decisions=[],
            tasks=[ProposedTask(text="\x00", who=None, due=None)],
        ),
    ]
    notes = merge(answers, {})
    assert notes.summary == "Sum"
    assert notes.decisions == ["Decide"]
    assert [task.text for task in notes.tasks] == ["Task"]
