"""The Google Calendar tools, run through the gate against a fake calendar that answers as
Google's examples do. Each approval is pressed by the owner, as in the app."""

import json
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from world import Outside, actions, new_conversation

from app.assistant import google_api
from app.assistant.gate import Gate
from app.assistant.google_api import Google
from app.assistant.toolbox import toolbox
from app.config import Settings
from app.models import AssistantGrant

WAITING = "This needs the owner's approval. It has NOT happened."


class Calendar:
    """A fake primary calendar. It keeps every request it gets."""

    def __init__(self) -> None:
        self.events: dict[str, dict[str, Any]] = {}
        self.log: list[tuple[str, str, dict[str, Any], dict[str, str]]] = []
        self.status: int | None = None
        self.more = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith(google_api.TOKEN):
            return httpx.Response(200, json={"access_token": "test-access", "expires_in": 3600})
        path = request.url.path.removeprefix("/calendar/v3/")
        body: dict[str, Any] = json.loads(request.content) if request.content else {}
        query = dict(request.url.params)
        self.log.append((request.method, path, body, query))
        if self.status is not None:
            return httpx.Response(self.status, json={})
        if path == "calendars/primary/events" and request.method == "GET":
            more = {"nextPageToken": "next"} if self.more else {}
            return httpx.Response(200, json={"items": list(self.events.values()), **more})
        if path == "calendars/primary/events" and request.method == "POST":
            event = {"id": f"evt{len(self.events) + 1:04d}", **body}
            self.events[event["id"]] = event
            return httpx.Response(200, json=event)
        event_id = path.rsplit("/", 1)[1]
        if event_id not in self.events:
            return httpx.Response(404, json={})
        if request.method == "PATCH":
            self.events[event_id].update(body)
            return httpx.Response(200, json=self.events[event_id])
        if request.method == "DELETE":
            del self.events[event_id]
            return httpx.Response(204)
        return httpx.Response(200, json=self.events[event_id])

    def sent(self, method: str, path: str) -> list[tuple[Any, dict[str, str]]]:
        return [
            (body, query)
            for verb, found, body, query in self.log
            if (verb, found) == (method, path)
        ]


@pytest.fixture
def calendar() -> Calendar:
    return Calendar()


@pytest.fixture
def google_settings(settings: Settings) -> Settings:
    settings.assistant_google_client_id = "test-client"
    settings.assistant_google_client_secret = SecretStr("test-secret")
    settings.assistant_key = SecretStr("a test key for the assistant")
    return settings


@pytest.fixture
async def desk(
    app: FastAPI, owner: UUID, google_settings: Settings, calendar: Calendar, outside: Outside
) -> Gate:
    http = httpx.AsyncClient(transport=httpx.MockTransport(calendar.handle))
    google = Google(http, app.state.sessions, google_settings)
    async with app.state.sessions.begin() as session:
        sealed = google.seal_token("test-refresh", "calendar")
        session.add(AssistantGrant(user_id=owner, service="calendar", sealed=sealed))
    return Gate(app.state.sessions, google_settings, toolbox(), outside, google=google)


async def last_action(app: FastAPI) -> UUID:
    return (await actions(app))[-1].id


def seed(calendar: Calendar) -> None:
    calendar.events["evt0001"] = {
        "id": "evt0001",
        "summary": "Dentist",
        "start": {"dateTime": "2027-01-02T10:00:00+05:30"},
        "end": {"dateTime": "2027-01-02T11:00:00+05:30"},
    }
    calendar.events["evt0002"] = {
        "id": "evt0002",
        "summary": "Offsite",
        "start": {"date": "2027-01-03"},
        "end": {"date": "2027-01-04"},
        "description": "Bring the plan",
        "attendees": [{"email": "ada@example.com"}],
    }


async def test_listing_shows_timed_and_whole_day_events_and_marks_the_chat(
    app: FastAPI, owner: UUID, desk: Gate, calendar: Calendar
) -> None:
    seed(calendar)
    chat = await new_conversation(app, owner)
    result = await desk.call(owner, chat, "list_google_events", {"before": "2027-02-01T00:00:00"})
    assert "Dentist" in result and "all day, 2027-01-03" in result
    assert "Guests: ada@example.com" in result and "Bring the plan" in result
    (body, query) = calendar.sent("GET", "calendars/primary/events")[0]
    assert query["singleEvents"] == "true" and query["timeMax"].startswith("2027-02-01")


async def test_an_empty_listing_does_not_mark_the_chat(
    app: FastAPI, owner: UUID, desk: Gate, calendar: Calendar
) -> None:
    chat = await new_conversation(app, owner)
    result = await desk.call(owner, chat, "list_google_events", {"after": "2027-01-01T00:00:00"})
    assert '"events": []' in result and '"more_pages": false' in result
    (_, query) = calendar.sent("GET", "calendars/primary/events")[0]
    assert "timeMax" not in query


async def test_an_event_without_a_title_is_listed_plainly(
    app: FastAPI, owner: UUID, desk: Gate, calendar: Calendar
) -> None:
    calendar.events["evt0009"] = {
        "id": "evt0009",
        "start": {"dateTime": "2027-01-02T10:00:00+05:30"},
    }
    chat = await new_conversation(app, owner)
    result = await desk.call(owner, chat, "list_google_events", {})
    assert "(no title)" in result


async def test_busy_times_come_back_in_the_owners_zone_without_titles(
    app: FastAPI, owner: UUID, desk: Gate, calendar: Calendar
) -> None:
    calendar.events["evt0001"] = {
        "id": "evt0001",
        "summary": "Dentist",
        "start": {"dateTime": "2027-01-02T10:00:00+05:30"},
        "end": {"dateTime": "2027-01-02T11:00:00+05:30"},
    }
    calendar.events["evt0003"] = {
        "id": "evt0003",
        "summary": "Heads down",
        "transparency": "transparent",
        "start": {"dateTime": "2027-01-02T12:00:00+05:30"},
        "end": {"dateTime": "2027-01-02T13:00:00+05:30"},
    }
    calendar.events["evt0004"] = {
        "id": "evt0004",
        "status": "cancelled",
        "start": {"dateTime": "2027-01-02T14:00:00+05:30"},
        "end": {"dateTime": "2027-01-02T15:00:00+05:30"},
    }
    chat = await new_conversation(app, owner, tainted=True)
    result = await desk.call(
        owner,
        chat,
        "busy_google_calendar",
        {"after": "2027-01-02T00:00:00", "before": "2027-01-03T00:00:00"},
    )
    assert json.loads(result) == {
        "busy": [
            {
                "from": "Sat 02 Jan 2027 10:00 (Asia/Kolkata)",
                "to": "Sat 02 Jan 2027 11:00 (Asia/Kolkata)",
            }
        ],
        "more_pages": False,
    }
    assert "Dentist" not in result and "Heads down" not in result
    (_, query) = calendar.sent("GET", "calendars/primary/events")[-1]
    assert query["singleEvents"] == "true"


async def test_a_clean_chat_creates_an_event_without_asking(
    app: FastAPI, owner: UUID, desk: Gate, calendar: Calendar
) -> None:
    chat = await new_conversation(app, owner)
    result = await desk.call(
        owner,
        chat,
        "create_google_event",
        {"title": "Lunch", "starts_at": "2027-01-05T13:00:00", "details": "Ada's pick"},
    )
    assert result == "Created the event in Google Calendar."
    (body, query) = calendar.sent("POST", "calendars/primary/events")[0]
    assert body["summary"] == "Lunch"
    assert body["start"] == {"dateTime": "2027-01-05T13:00:00+05:30", "timeZone": "Asia/Kolkata"}
    assert body["end"]["dateTime"] == "2027-01-05T14:00:00+05:30"
    assert query == {"sendUpdates": "none"}


async def test_an_event_with_guests_asks_even_on_a_clean_chat(
    app: FastAPI, owner: UUID, desk: Gate, calendar: Calendar
) -> None:
    chat = await new_conversation(app, owner)
    arguments = {
        "title": "Review",
        "starts_at": "2027-01-05T13:00:00",
        "ends_at": "2027-01-05T13:30:00",
        "guests": ["ada@example.com"],
    }
    assert (await desk.call(owner, chat, "create_google_event", arguments)).startswith(WAITING)
    assert calendar.sent("POST", "calendars/primary/events") == []
    action = (await actions(app))[-1]
    assert "Guests, who get an invitation: ada@example.com" in action.preview
    assert await desk.decide(owner, action.id, True) == "done"
    (body, query) = calendar.sent("POST", "calendars/primary/events")[0]
    assert body["attendees"] == [{"email": "ada@example.com"}]
    assert query == {"sendUpdates": "all"}


async def test_a_new_event_asks_on_a_chat_with_others_text(
    app: FastAPI, owner: UUID, desk: Gate, calendar: Calendar
) -> None:
    chat = await new_conversation(app, owner, tainted=True)
    arguments = {"title": "Call", "starts_at": "2027-01-05T13:00:00"}
    assert (await desk.call(owner, chat, "create_google_event", arguments)).startswith(WAITING)
    assert calendar.sent("POST", "calendars/primary/events") == []


async def test_an_event_that_ends_before_it_starts_is_not_made(
    app: FastAPI, owner: UUID, desk: Gate, calendar: Calendar
) -> None:
    chat = await new_conversation(app, owner)
    arguments = {
        "title": "Backwards",
        "starts_at": "2027-01-05T13:00:00",
        "ends_at": "2027-01-05T12:00:00",
    }
    result = await desk.call(owner, chat, "create_google_event", arguments)
    assert result == "An event cannot end before it starts."
    assert calendar.sent("POST", "calendars/primary/events") == []


async def test_a_clean_chat_changes_an_event_without_guests(
    app: FastAPI, owner: UUID, desk: Gate, calendar: Calendar
) -> None:
    seed(calendar)
    chat = await new_conversation(app, owner)
    result = await desk.call(
        owner, chat, "change_google_event", {"id": "evt0001", "title": "Dentist, late"}
    )
    assert result == "Changed the event in Google Calendar."
    (body, query) = calendar.sent("PATCH", "calendars/primary/events/evt0001")[0]
    assert body == {"summary": "Dentist, late"} and query == {"sendUpdates": "none"}


async def test_changing_an_event_with_guests_asks_first(
    app: FastAPI, owner: UUID, desk: Gate, calendar: Calendar
) -> None:
    seed(calendar)
    chat = await new_conversation(app, owner)
    waiting = await desk.call(
        owner, chat, "change_google_event", {"id": "evt0002", "details": "Bring two plans"}
    )
    assert waiting.startswith(WAITING)
    assert calendar.sent("PATCH", "calendars/primary/events/evt0002") == []
    action_id = await last_action(app)
    assert await desk.decide(owner, action_id, True) == "done"
    (body, query) = calendar.sent("PATCH", "calendars/primary/events/evt0002")[0]
    assert body == {"description": "Bring two plans"} and query == {"sendUpdates": "all"}


async def test_a_change_with_times_sends_both_times_in_the_owners_zone(
    app: FastAPI, owner: UUID, desk: Gate, calendar: Calendar
) -> None:
    seed(calendar)
    chat = await new_conversation(app, owner)
    await desk.call(
        owner,
        chat,
        "change_google_event",
        {"id": "evt0001", "starts_at": "2027-01-02T15:00:00", "ends_at": "2027-01-02T16:00:00"},
    )
    (body, _) = calendar.sent("PATCH", "calendars/primary/events/evt0001")[0]
    assert body["start"]["dateTime"] == "2027-01-02T15:00:00+05:30"
    assert body["end"]["dateTime"] == "2027-01-02T16:00:00+05:30"


async def test_a_change_with_nothing_to_change_is_refused(
    app: FastAPI, owner: UUID, desk: Gate, calendar: Calendar
) -> None:
    seed(calendar)
    chat = await new_conversation(app, owner)
    result = await desk.call(owner, chat, "change_google_event", {"id": "evt0001"})
    assert result == "Nothing to change."


async def test_a_change_to_an_event_that_is_not_there_is_refused(
    app: FastAPI, owner: UUID, desk: Gate, calendar: Calendar
) -> None:
    chat = await new_conversation(app, owner)
    result = await desk.call(
        owner, chat, "change_google_event", {"id": "evtmissing", "title": "Nope"}
    )
    assert result == "Refused. Google refused it, status 404."


async def test_a_delete_is_shown_and_done_only_after_approval(
    app: FastAPI, owner: UUID, desk: Gate, calendar: Calendar
) -> None:
    seed(calendar)
    chat = await new_conversation(app, owner)
    assert (await desk.call(owner, chat, "delete_google_event", {"id": "evt0002"})).startswith(
        WAITING
    )
    action = (await actions(app))[-1]
    assert "Delete this Google Calendar event" in action.preview
    assert "Guests: ada@example.com" in action.preview
    assert await desk.decide(owner, action.id, True) == "done"
    (_, query) = calendar.sent("DELETE", "calendars/primary/events/evt0002")[0]
    assert query == {"sendUpdates": "all"}
    assert "evt0002" not in calendar.events


async def test_an_event_that_changed_before_the_delete_is_kept(
    app: FastAPI, owner: UUID, desk: Gate, calendar: Calendar
) -> None:
    seed(calendar)
    chat = await new_conversation(app, owner)
    await desk.call(owner, chat, "delete_google_event", {"id": "evt0001"})
    calendar.events["evt0001"]["summary"] = "Dentist, moved"
    action_id = await last_action(app)
    assert await desk.decide(owner, action_id, True) == "failed"
    assert "evt0001" in calendar.events
    assert calendar.sent("DELETE", "calendars/primary/events/evt0001") == []


async def test_the_calendar_is_refused_when_google_is_not_set_up(
    app: FastAPI, owner: UUID, outside: Outside, settings: Settings
) -> None:
    gate = Gate(app.state.sessions, settings, toolbox(), outside)
    chat = await new_conversation(app, owner)
    result = await gate.call(owner, chat, "list_google_events", {})
    assert "Google is not set up for the assistant." in result


async def test_an_instance_of_a_repeating_event_is_changed_and_only_that_day_says_so(
    app: FastAPI, owner: UUID, desk: Gate, calendar: Calendar
) -> None:
    calendar.events["abcde_20270101T090000Z"] = {
        "id": "abcde_20270101T090000Z",
        "summary": "Standup",
        "start": {"dateTime": "2027-01-01T14:30:00+05:30"},
        "end": {"dateTime": "2027-01-01T14:45:00+05:30"},
    }
    chat = await new_conversation(app, owner, tainted=True)
    waiting = await desk.call(
        owner,
        chat,
        "change_google_event",
        {"id": "abcde_20270101T090000Z", "title": "Standup, moved"},
    )
    assert waiting.startswith(WAITING)
    preview = (await actions(app))[-1].preview
    assert "Only this one day of a repeating event changes." in preview
    assert "It is now:\nStandup" in preview and "Title: Standup, moved" in preview


async def test_moving_only_the_start_keeps_the_length_of_the_event(
    app: FastAPI, owner: UUID, desk: Gate, calendar: Calendar
) -> None:
    seed(calendar)
    chat = await new_conversation(app, owner)
    await desk.call(
        owner, chat, "change_google_event", {"id": "evt0001", "starts_at": "2027-01-02T15:00:00"}
    )
    (body, _) = calendar.sent("PATCH", "calendars/primary/events/evt0001")[0]
    assert body["start"] == {
        "dateTime": "2027-01-02T15:00:00+05:30",
        "timeZone": "Asia/Kolkata",
        "date": None,
    }
    assert body["end"]["dateTime"] == "2027-01-02T16:00:00+05:30"


async def test_moving_a_whole_day_event_to_a_time_clears_its_date(
    app: FastAPI, owner: UUID, desk: Gate, calendar: Calendar
) -> None:
    seed(calendar)
    chat = await new_conversation(app, owner)
    await desk.call(
        owner, chat, "change_google_event", {"id": "evt0002", "starts_at": "2027-01-05T09:00:00"}
    )
    assert calendar.sent("PATCH", "calendars/primary/events/evt0002") == []
    await desk.decide(owner, await last_action(app), True)
    (body, query) = calendar.sent("PATCH", "calendars/primary/events/evt0002")[0]
    assert body["start"]["date"] is None and body["start"]["dateTime"].startswith("2027-01-05")
    assert body["end"] == {
        "dateTime": "2027-01-06T09:00:00+05:30",
        "timeZone": "Asia/Kolkata",
        "date": None,
    }
    assert query == {"sendUpdates": "all"}


async def test_guests_added_while_the_change_waits_are_refused(
    app: FastAPI, owner: UUID, desk: Gate, calendar: Calendar
) -> None:
    seed(calendar)
    chat = await new_conversation(app, owner, tainted=True)
    await desk.call(owner, chat, "change_google_event", {"id": "evt0001", "title": "Dentist 2"})
    calendar.events["evt0001"]["attendees"] = [{"email": "eve@example.com"}]
    action_id = await last_action(app)
    assert await desk.decide(owner, action_id, True) == "failed"
    assert calendar.sent("PATCH", "calendars/primary/events/evt0001") == []
    assert "changed since you were asked" in (await actions(app))[-1].result


async def test_a_list_with_more_pages_says_so(
    app: FastAPI, owner: UUID, desk: Gate, calendar: Calendar
) -> None:
    seed(calendar)
    calendar.more = True
    chat = await new_conversation(app, owner)
    result = await desk.call(owner, chat, "list_google_events", {})
    assert json.loads(result)["written_by_others"]["more_pages"] is True
    result = await desk.call(
        owner,
        chat,
        "busy_google_calendar",
        {"after": "2027-01-01T00:00:00", "before": "2027-01-03T00:00:00"},
    )
    assert json.loads(result)["more_pages"] is True


async def test_deleting_one_day_of_a_repeating_event_says_only_that_day_goes(
    app: FastAPI, owner: UUID, desk: Gate, calendar: Calendar
) -> None:
    calendar.events["abcde_20270101T090000Z"] = {
        "id": "abcde_20270101T090000Z",
        "summary": "Standup",
        "start": {"dateTime": "2027-01-01T14:30:00+05:30"},
        "end": {"dateTime": "2027-01-01T14:45:00+05:30"},
    }
    chat = await new_conversation(app, owner)
    await desk.call(owner, chat, "delete_google_event", {"id": "abcde_20270101T090000Z"})
    preview = (await actions(app))[-1].preview
    assert "Only this one day of a repeating event is deleted." in preview
