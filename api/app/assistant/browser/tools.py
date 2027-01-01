"""The assistant's browser tools. Each call holds the browser for its own transaction, checks the
tab's address against the owner's sites, and acts only through the Driver. Text from a page is
written by others, so every result is marked, like an email."""

import math
from collections.abc import Coroutine
from typing import Annotated, Any
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from pydantic import Field, StringConstraints
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant.arguments import Arguments
from app.assistant.browser.driver import (
    FIELDS,
    Control,
    Driver,
    NotFilled,
    NotLoaded,
    NotRunning,
    Snapshot,
)
from app.assistant.browser.policy import NOT_PUBLIC, allowed, changes, public_host
from app.assistant.gate import Context, Done, Failed, Level, Tool
from app.assistant.text import marked, visible
from app.models import AssistantSite

# One browser call at a time, across the API and the worker. Held until the transaction ends.
LOCK = 0x4F474252
PART = 8000
NAME_SHOWN = 80
# The most text a browser result keeps: a part of the page and up to 200 controls.
LIMIT = 60_000

NOT_RUNNING = "The browser is not running on this computer."
NOT_LOADED = "The page did not load."
NOT_FILLED = "The box could not be filled."
LEFT = (
    "The page is not on one of your sites, so the browser went to a blank page. "
    "Open it again with browser_open."
)
REDIRECTED = "The page went to an address that is not one of your sites, so the browser left it."
CLICKED_AWAY = "Clicked. The page then left your sites, so the browser went to a blank page."
CHANGE = "That link may change something. Use browser_click, which asks the owner."
MASKED = "Type that yourself in the browser."
ONE_LINE = "This box takes one line. Remove the line breaks."
CHANGED = "The page changed since you were asked. Nothing was clicked."
NOT_FILLABLE = "Only text boxes and lists take text."
NOT_LINK = "That control is not a link."
STATE = ("host", "address", "title", "kind", "name", "href", "near", "checked", "fields")

Address = Annotated[str, StringConstraints(min_length=1, max_length=2000, pattern=r"^[^\r\n]*$")]
Text = Annotated[str, StringConstraints(max_length=2000)]


class OpenPage(Arguments):
    url: Address


class ReadPart(Arguments):
    part: int = Field(default=0, ge=0, le=999)


class Number(Arguments):
    ref: int = Field(ge=1, le=200)


class FillBox(Arguments):
    ref: int = Field(ge=1, le=200)
    text: Text


def _host(url: str) -> str:
    return urlsplit(url).hostname or ""


def _address(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def _path(url: str) -> str:
    """The path and query of an address. The host is a name, not a change, so it is not read."""
    parts = urlsplit(url)
    return f"{parts.path} {parts.query}"


async def _sites(session: AsyncSession, owner: UUID) -> list[str]:
    return list(
        await session.scalars(select(AssistantSite.host).where(AssistantSite.user_id == owner))
    )


async def _one_call(session: AsyncSession) -> None:
    await session.execute(select(func.pg_advisory_xact_lock(LOCK)))


async def _call[T](call: Coroutine[Any, Any, T]) -> T:
    try:
        return await call
    except NotRunning:
        raise Failed(NOT_RUNNING) from None
    except NotLoaded:
        raise Failed(NOT_LOADED) from None
    except NotFilled:
        raise Failed(NOT_FILLED) from None


def _find(page: Snapshot, ref: int) -> Control | None:
    return next((control for control in page.controls if control.ref == ref), None)


def _control(page: Snapshot, ref: int) -> Control:
    found = _find(page, ref)
    if found is None:
        raise Failed(f"There is no control number {ref} on the page.")
    return found


def _boxed(each: Control) -> str:
    """What the owner sees of a box: ticked or not for a tick box, hidden for a secret field."""
    if each.checked is not None:
        return "Ticked" if each.checked else "Not ticked"
    if each.masked:
        return "hidden"
    return each.value or ""


def _state(page: Snapshot, control: Control) -> dict[str, Any]:
    """What a click is asked about: the address and the page's title, the control, where a link
    goes, the text around the control, and every box on the page. A script on the page can send
    any of the boxes with a click, not only those of the control's own form."""
    fields = [
        [each.name, _boxed(each)]
        for each in page.controls
        if each.kind in FIELDS or each.checked is not None
    ]
    return {
        "host": _host(page.url),
        "address": _address(page.url),
        "title": page.title,
        "kind": control.kind,
        "name": control.name,
        "href": control.href,
        "near": control.near,
        "checked": control.checked,
        "fields": fields,
    }


def _shown(control: Control) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "ref": control.ref,
        "kind": control.kind,
        "name": visible(control.name[:NAME_SHOWN]),
    }
    if control.masked:
        entry["masked"] = True
    elif control.value is not None:
        entry["value"] = visible(control.value[:NAME_SHOWN])
    if control.checked is not None:
        entry["checked"] = control.checked
    return entry


def _body(page: Snapshot, part: int) -> dict[str, Any]:
    parts = max(1, math.ceil(len(page.text) / PART))
    if part >= parts:
        raise Failed(f"There is no part {part}. The page has {parts} part(s).")
    return {
        "title": visible(page.title[: NAME_SHOWN * 2]),
        "address": _address(page.url),
        "part": part,
        "parts": parts,
        "text": visible(page.text[part * PART : (part + 1) * PART]),
        "controls": [_shown(control) for control in page.controls],
    }


def _view(page: Snapshot, part: int, prefix: str = "") -> Done:
    """The page as the owner's text is marked: the prefix is ours, the page is not."""
    return Done(prefix + marked(_body(page, part)), tainted=True, limit=LIMIT)


def _click_preview(stored: dict[str, Any]) -> str:
    lines = [
        f'Click the {stored["kind"]} "{visible(stored["name"])}" on {visible(stored["host"])}.',
        f"Address: {visible(stored['address'])}",
        f"Page: {visible(stored['title'])}",
    ]
    if stored["href"]:
        lines.append(f"Link goes to: {visible(stored['href'])}")
    if stored["near"]:
        lines.append(f"Text near it: {visible(stored['near'])}")
    lines += [
        f"Field {visible(name)}: {visible(value)}" for name, value in stored["fields"] if value
    ]
    return "\n".join(lines)


class Browser:
    """The tools, bound to one driver. Every method runs inside the gate's transaction."""

    def __init__(self, driver: Driver) -> None:
        self.driver = driver

    async def _page(self, context: Context, sites: list[str]) -> Snapshot:
        """The tab as it is now. Off the owner's sites, it goes blank and the call fails."""
        await _one_call(context.session)
        page = await _call(self.driver.read(sites))
        if not allowed(page.url, sites):
            await _call(self.driver.blank())
            raise Failed(LEFT)
        return page

    async def _visit(self, context: Context, url: str, label: str = "") -> Done:
        """Opens an address for the owner's sites, and checks the page it lands on."""
        sites = await _sites(context.session, context.owner)
        if not allowed(url, sites):
            name = _host(url) or "That address"
            raise Failed(
                f"{name} is not one of your sites. Add it on the Assistant page, under Browser."
            )
        if changes(label, _path(url)):
            raise Failed(CHANGE)
        if not await public_host(_host(url)):
            raise Failed(NOT_PUBLIC)
        await _one_call(context.session)
        page = await _call(self.driver.open(url, sites))
        if not allowed(page.url, sites) or not await public_host(_host(page.url)):
            await _call(self.driver.blank())
            raise Failed(REDIRECTED)
        return _view(page, 0)

    async def open(self, context: Context, arguments: dict[str, Any]) -> Done:
        return await self._visit(context, arguments["url"])

    async def read(self, context: Context, arguments: dict[str, Any]) -> Done:
        sites = await _sites(context.session, context.owner)
        return _view(await self._page(context, sites), arguments["part"])

    async def follow(self, context: Context, arguments: dict[str, Any]) -> Done:
        sites = await _sites(context.session, context.owner)
        control = _control(await self._page(context, sites), arguments["ref"])
        if control.kind != "link" or not control.href:
            raise Failed(NOT_LINK)
        return await self._visit(context, control.href, control.name)

    async def fill(self, context: Context, arguments: dict[str, Any]) -> Done:
        sites = await _sites(context.session, context.owner)
        control = _control(await self._page(context, sites), arguments["ref"])
        if control.kind not in FIELDS:
            raise Failed(NOT_FILLABLE)
        if control.masked:
            raise Failed(MASKED)
        if control.kind == "field" and any(char in arguments["text"] for char in "\r\n"):
            raise Failed(ONE_LINE)
        await _call(self.driver.fill(control.ref, arguments["text"], control.kind, sites))
        return Done("Filled.")

    async def click_prepare(self, context: Context, params: Number) -> dict[str, Any]:
        page = await self._page(context, await _sites(context.session, context.owner))
        control = _control(page, params.ref)
        return {"ref": params.ref, **_state(page, control)}

    async def click_run(self, context: Context, arguments: dict[str, Any]) -> Done:
        sites = await _sites(context.session, context.owner)
        page = await self._page(context, sites)
        control = _find(page, arguments["ref"])
        asked = {key: arguments[key] for key in STATE}
        if control is None or _state(page, control) != asked:
            raise Failed(CHANGED)
        after = await _call(self.driver.click(control.ref, sites))
        if not allowed(after.url, sites):
            await _call(self.driver.blank())
            # Not a failure: the click did happen, and whatever it did is done.
            return Done(CLICKED_AWAY, tainted=True)
        return _view(after, 0, prefix="Clicked.\n")


def tools(driver: Driver) -> list[Tool]:
    browser = Browser(driver)
    return [
        Tool(
            "browser_open",
            "Open a page",
            "Open an address of one of the owner's sites in the assistant's browser.",
            OpenPage,
            Level.READ,
            browser.open,
            outside=True,
        ),
        Tool(
            "browser_read",
            "Read the page",
            "Read the page in the browser: its title, address, text in parts, and its controls "
            "with numbers.",
            ReadPart,
            Level.READ,
            browser.read,
            outside=True,
        ),
        Tool(
            "browser_follow",
            "Follow a link",
            "Open a link of the page by its number. It never clicks.",
            Number,
            Level.READ,
            browser.follow,
            outside=True,
        ),
        Tool(
            "browser_fill",
            "Fill a box",
            "Type text into a box, or choose in a list, by its number. Nothing is pressed.",
            FillBox,
            Level.SMALL,
            browser.fill,
            asks_when_tainted=False,
            outside=True,
        ),
        Tool(
            "browser_click",
            "Click",
            "Click a control by its number. The owner is asked first.",
            Number,
            Level.ASK,
            browser.click_run,
            prepare=browser.click_prepare,
            preview=_click_preview,
            outside=True,
        ),
    ]
