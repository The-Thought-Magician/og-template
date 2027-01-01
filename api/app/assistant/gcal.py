"""Google Calendar for the assistant, through `google_api.py`.

Times are read and shown in the owner's zone. Creating and changing run alone on a chat with no
text from others, but an event with guests, or a change to one that has guests, always asks.
Every delete asks. Guests are invited only when the owner approves.
"""

import json
from datetime import datetime, timedelta
from typing import Annotated, Any

from pydantic import AfterValidator, EmailStr, Field, StringConstraints

from app.assistant.arguments import Arguments, Line
from app.assistant.gate import Context, Done, Failed, Level, Tool
from app.assistant.google_api import Google
from app.assistant.inbox import plain
from app.assistant.text import marked, visible
from app.assistant.when import When, aware, local
from app.config import Settings

# An event id, or one day of a repeating event: its id and the day, such as abc_20270101T090000Z.
Id = Annotated[str, StringConstraints(pattern=r"^[0-9a-v]{5,1024}(_[0-9]{8}(T[0-9]{6}Z)?)?$")]
Guest = Annotated[EmailStr, AfterValidator(plain)]
DETAILS = 2000
MAX_GUESTS = 20
NOT_CHANGED = "It changed since you were asked. Nothing was deleted."
NOT_CHANGED_EVENT = "It changed since you were asked. Nothing was changed."
ONE_DAY = "Only this one day of a repeating event changes."


class Range(Arguments):
    after: When | None = None
    before: When | None = None


class FreeRange(Arguments):
    after: When
    before: When


class NewEvent(Arguments):
    title: Line
    starts_at: When
    ends_at: When | None = None
    details: str = Field(default="", max_length=DETAILS)
    guests: list[Guest] = Field(default_factory=list, max_length=MAX_GUESTS)


class ChangeEvent(Arguments):
    id: Id
    title: Line | None = None
    starts_at: When | None = None
    ends_at: When | None = None
    details: str | None = Field(default=None, max_length=DETAILS)


class StoredChange(ChangeEvent):
    """The change the owner is asked about, with the event as it was then and its guests."""

    with_guests: bool
    what: str


class EventId(Arguments):
    id: Id


def _google(context: Context) -> Google:
    if context.google is None:
        raise Failed("Google is not set up for the assistant.")
    return context.google


def _time(value: datetime, settings: Settings) -> dict[str, str]:
    return {"dateTime": value.isoformat(), "timeZone": settings.assistant_timezone}


def _shown(part: dict[str, Any], settings: Settings) -> str:
    if "dateTime" in part:
        return local(datetime.fromisoformat(part["dateTime"]), settings)
    # A whole day has a date only, and its end date is the day after it.
    return f"all day, {part['date']}"


def describe(event: dict[str, Any], settings: Settings) -> str:
    lines = [event.get("summary", "(no title)"), f"Starts: {_shown(event['start'], settings)}"]
    if "end" in event:
        lines.append(f"Ends: {_shown(event['end'], settings)}")
    guests = [guest.get("email", "") for guest in event.get("attendees", [])]
    if guests:
        lines.append(f"Guests: {', '.join(guests)}")
    if event.get("description"):
        lines.append(event["description"])
    return "\n".join(lines)


async def _event(context: Context, event_id: str) -> dict[str, Any]:
    reply = await _google(context).call(
        context.session, context.owner, "calendar", "GET", f"calendars/primary/events/{event_id}"
    )
    return reply or {}


def _start_or_end(part: dict[str, Any], settings: Settings) -> datetime:
    if "dateTime" in part:
        return datetime.fromisoformat(part["dateTime"])
    return aware(datetime.fromisoformat(part["date"]), settings)


def _notify(guests: bool) -> dict[str, str]:
    """Google mails the invitations only when there are guests and the owner approved them."""
    return {"sendUpdates": "all" if guests else "none"}


async def list_events(context: Context, arguments: dict[str, Any]) -> Done:
    params = Range.model_validate(arguments)
    after = aware(params.after, context.settings) if params.after else context.now - timedelta(1)
    query = {
        "timeMin": after.isoformat(),
        "singleEvents": "true",
        "orderBy": "startTime",
        "maxResults": "50",
    }
    if params.before:
        query["timeMax"] = aware(params.before, context.settings).isoformat()
    reply = await _google(context).call(
        context.session,
        context.owner,
        "calendar",
        "GET",
        "calendars/primary/events",
        params=query,
    )
    found = [
        {"id": item["id"], "event": describe(item, context.settings)}
        for item in (reply or {}).get("items", [])
    ]
    more = "nextPageToken" in (reply or {})
    return Done(marked({"events": found, "more_pages": more}), tainted=bool(found))


async def busy(context: Context, arguments: dict[str, Any]) -> Done:
    """The busy times, without titles, from the events themselves. Google's free-busy query needs
    a scope this app does not ask for, and transparent or cancelled events are not busy."""
    params = FreeRange.model_validate(arguments)
    query = {
        "timeMin": aware(params.after, context.settings).isoformat(),
        "timeMax": aware(params.before, context.settings).isoformat(),
        "singleEvents": "true",
        "maxResults": "250",
    }
    reply = await _google(context).call(
        context.session,
        context.owner,
        "calendar",
        "GET",
        "calendars/primary/events",
        params=query,
    )
    shown = [
        {
            "from": _shown(item["start"], context.settings),
            "to": _shown(item["end"], context.settings),
        }
        for item in (reply or {}).get("items", [])
        if item.get("status") != "cancelled" and item.get("transparency") != "transparent"
    ]
    more = "nextPageToken" in (reply or {})
    return Done(json.dumps({"busy": shown, "more_pages": more}, ensure_ascii=False))


def preview_new(stored: dict[str, Any]) -> str:
    lines = [
        "Add an event to the owner's Google Calendar",
        f"Title: {visible(stored['title'])}",
        f"Starts: {visible(stored['starts_at'])}",
    ]
    if stored["ends_at"]:
        lines.append(f"Ends: {visible(stored['ends_at'])}")
    if stored["guests"]:
        lines.append(f"Guests, who get an invitation: {visible(', '.join(stored['guests']))}")
    return "\n".join([*lines, "", visible(stored["details"])])


async def create(context: Context, arguments: dict[str, Any]) -> Done:
    params = NewEvent.model_validate(arguments)
    starts = aware(params.starts_at, context.settings)
    ends = (
        aware(params.ends_at, context.settings) if params.ends_at else starts + timedelta(hours=1)
    )
    if ends < starts:
        raise Failed("An event cannot end before it starts.")
    body: dict[str, Any] = {
        "summary": params.title,
        "description": params.details,
        "start": _time(starts, context.settings),
        "end": _time(ends, context.settings),
    }
    if params.guests:
        body["attendees"] = [{"email": guest} for guest in params.guests]
    await _google(context).call(
        context.session,
        context.owner,
        "calendar",
        "POST",
        "calendars/primary/events",
        json=body,
        params=_notify(bool(params.guests)),
    )
    return Done("Created the event in Google Calendar.")


async def prepare_change(context: Context, params: ChangeEvent) -> dict[str, Any]:
    event = await _event(context, params.id)
    ends_at = params.ends_at
    if params.starts_at is not None and ends_at is None and "end" in event:
        # Moving only the start keeps the length of the event.
        settings = context.settings
        length = _start_or_end(event["end"], settings) - _start_or_end(event["start"], settings)
        ends_at = aware(params.starts_at, settings) + length
    stored = StoredChange(
        **{**params.model_dump(), "ends_at": ends_at},
        with_guests=bool(event.get("attendees")),
        what=describe(event, context.settings),
    )
    return stored.model_dump(mode="json")


def preview_change(stored: dict[str, Any]) -> str:
    lines = ["Change this Google Calendar event", "It is now:", visible(stored["what"]), ""]
    lines.append("It will be:")
    for label, key in (("Title", "title"), ("Starts", "starts_at"), ("Ends", "ends_at")):
        if stored[key] is not None:
            lines.append(f"{label}: {visible(stored[key])}")
    if stored["details"] is not None:
        lines.append(f"Details: {visible(stored['details'])}")
    if _is_one_day(stored["id"]):
        lines.append(ONE_DAY)
    return "\n".join(lines)


def _is_one_day(event_id: str) -> bool:
    return "_" in event_id


async def change(context: Context, arguments: dict[str, Any]) -> Done:
    params = StoredChange.model_validate(arguments)
    body: dict[str, Any] = {}
    if params.title is not None:
        body["summary"] = params.title
    if params.details is not None:
        body["description"] = params.details
    # A time sets `date` to null, which clears the day of a whole-day event.
    if params.starts_at is not None:
        body["start"] = {
            **_time(aware(params.starts_at, context.settings), context.settings),
            "date": None,
        }
    if params.ends_at is not None:
        body["end"] = {
            **_time(aware(params.ends_at, context.settings), context.settings),
            "date": None,
        }
    if not body:
        raise Failed("Nothing to change.")
    if describe(await _event(context, params.id), context.settings) != params.what:
        raise Failed(NOT_CHANGED_EVENT)
    await _google(context).call(
        context.session,
        context.owner,
        "calendar",
        "PATCH",
        f"calendars/primary/events/{params.id}",
        json=body,
        params=_notify(params.with_guests),
    )
    return Done("Changed the event in Google Calendar.")


async def prepare_delete(context: Context, params: EventId) -> dict[str, Any]:
    event = await _event(context, params.id)
    return {"id": params.id, "what": describe(event, context.settings)}


def preview_delete(stored: dict[str, Any]) -> str:
    lines = ["Delete this Google Calendar event", visible(stored["what"])]
    if _is_one_day(stored["id"]):
        lines.append("Only this one day of a repeating event is deleted.")
    return "\n".join(lines)


async def delete(context: Context, arguments: dict[str, Any]) -> Done:
    event = await _event(context, arguments["id"])
    if describe(event, context.settings) != arguments["what"]:
        raise Failed(NOT_CHANGED)
    await _google(context).call(
        context.session,
        context.owner,
        "calendar",
        "DELETE",
        f"calendars/primary/events/{arguments['id']}",
        params=_notify(bool(event.get("attendees"))),
    )
    return Done("Deleted the event from Google Calendar.")


TOOLS = [
    Tool(
        "list_google_events",
        "List Google Calendar events",
        "List the owner's Google Calendar events, from yesterday unless `after` is given.",
        Range,
        Level.READ,
        list_events,
    ),
    Tool(
        "busy_google_calendar",
        "Busy times in Google Calendar",
        "The busy times of the owner's Google Calendar between two times, without titles.",
        FreeRange,
        Level.READ,
        busy,
    ),
    Tool(
        "create_google_event",
        "Create a Google Calendar event",
        "Add an event to the owner's Google Calendar. An event with guests asks first.",
        NewEvent,
        Level.SMALL,
        create,
        preview=preview_new,
        asks_when_tainted=True,
        asks_if=lambda stored: bool(stored["guests"]),
        outside=True,
    ),
    Tool(
        "change_google_event",
        "Change a Google Calendar event",
        "Change the given fields of a Google Calendar event. One with guests asks first. "
        "An id with a day after an underscore changes only that day of a repeating event. "
        "Moving only the start keeps the length; a time clears the date of a whole-day event.",
        ChangeEvent,
        Level.SMALL,
        change,
        prepare=prepare_change,
        preview=preview_change,
        asks_when_tainted=True,
        asks_if=lambda stored: bool(stored["with_guests"]),
        outside=True,
    ),
    Tool(
        "delete_google_event",
        "Delete a Google Calendar event",
        "Delete a Google Calendar event. The owner is asked first.",
        EventId,
        Level.ASK,
        delete,
        prepare=prepare_delete,
        preview=preview_delete,
        outside=True,
    ),
]
