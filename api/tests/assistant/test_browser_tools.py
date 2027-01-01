"""The browser tools through the real gate, with a fake browser that keeps its pages by address."""

import asyncio
import json
import socket
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from world import Outside, actions, new_conversation, rows

from app.assistant.browser.driver import Control, NotFilled, NotLoaded, NotRunning, Snapshot
from app.assistant.browser.policy import NOT_PUBLIC
from app.assistant.browser.tools import (
    CHANGE,
    CHANGED,
    CLICKED_AWAY,
    LEFT,
    MASKED,
    NOT_FILLABLE,
    NOT_FILLED,
    NOT_LINK,
    NOT_LOADED,
    ONE_LINE,
    REDIRECTED,
)
from app.assistant.gate import UNKNOWN, WAITING, Gate
from app.assistant.toolbox import toolbox
from app.config import Settings
from app.models import AssistantConversation, AssistantSite

TRACK = "https://example.com/track"
NEXT = "https://example.com/next"
CONFIRM = "https://example.com/pay"
BLOCKED = "It is not known whether this happened. Check before trying again."


class FakeBrowser:
    """One tab. `pages` holds what each address shows, `redirects` where an address goes, `clicks`
    the address a click of a control goes to, and `fail_on` the error a named action raises."""

    def __init__(self) -> None:
        self.pages: dict[str, Snapshot] = {}
        self.redirects: dict[str, str] = {}
        self.clicks: dict[int, str] = {}
        self.fail_on: dict[str, Exception] = {}
        self.url = "about:blank"
        self.calls: list[tuple[Any, ...]] = []

    def act(self, name: str, *args: object) -> None:
        self.calls.append((name, *args))
        if name in self.fail_on:
            raise self.fail_on[name]

    def current(self) -> Snapshot:
        return self.pages.get(self.url, Snapshot(self.url, "", "", ()))

    async def running(self) -> bool:
        return True

    async def open(self, url: str, sites: Sequence[str]) -> Snapshot:
        self.act("open", url)
        self.url = self.redirects.get(url, url)
        return self.current()

    async def read(self, sites: Sequence[str]) -> Snapshot:
        self.act("read")
        return self.current()

    async def fill(self, ref: int, text: str, kind: str, sites: Sequence[str]) -> None:
        self.act("fill", ref, text, kind)

    async def click(self, ref: int, sites: Sequence[str]) -> Snapshot:
        self.act("click", ref)
        self.url = self.clicks.get(ref, self.url)
        return self.current()

    async def blank(self) -> None:
        self.act("blank")
        self.url = "about:blank"

    def made(self, name: str) -> list[tuple[Any, ...]]:
        return [call for call in self.calls if call[0] == name]


def control(
    ref: int,
    kind: str,
    name: str,
    href: str = "",
    form: int = -1,
    masked: bool = False,
    value: str | None = None,
    checked: bool | None = None,
    near: str = "",
) -> Control:
    return Control(ref, kind, name, href, form, masked, value, checked, near)


def shop(name: str = "Pay", value: str = "a@example.com", url: str = CONFIRM) -> Snapshot:
    controls = (
        control(1, "link", "Track", href=NEXT),
        control(2, "button", name, form=0),
        control(3, "field", "Email", form=0, value=value),
        control(4, "field", "Password", form=0, masked=True),
    )
    return Snapshot(url, "Pay", "Pay the fee", controls)


@pytest.fixture
def browser() -> FakeBrowser:
    return FakeBrowser()


@pytest.fixture
async def dns(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[dict[str, list[str]]]:
    table: dict[str, list[str]] = {"shop.example": ["93.184.216.34"]}

    async def lookup(host: str, port: int, **kwargs: object) -> list[tuple[object, ...]]:
        addresses = table.get(host, ["93.184.216.34"])
        return [(socket.AF_INET, 1, 6, "", (each, 443)) for each in addresses]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", lookup)
    yield table


@pytest.fixture
async def sites(app: FastAPI, owner: UUID) -> None:
    async with app.state.sessions.begin() as session:
        session.add(AssistantSite(user_id=owner, host="example.com"))


@pytest.fixture
def gate(app: FastAPI, settings: Settings, outside: Outside, browser: FakeBrowser) -> Gate:
    return Gate(app.state.sessions, settings, toolbox(browser), outside)


async def call(gate: Gate, owner: UUID, chat: UUID, name: str, args: dict[str, Any]) -> str:
    return await gate.call(owner, chat, name, args)


def body(result: str) -> dict[str, Any]:
    return json.loads(result)["written_by_others"]


async def approve(app: FastAPI, gate: Gate, owner: UUID, approved: bool = True) -> str:
    action = (await actions(app))[-1]
    return await gate.decide(owner, action.id, approved)


async def open_track(gate: Gate, owner: UUID, chat: UUID) -> str:
    return await call(gate, owner, chat, "browser_open", {"url": TRACK})


def test_the_browser_tools_exist_only_when_the_browser_is_on(browser: FakeBrowser) -> None:
    off = {tool.name for tool in toolbox().tools()}
    on = {tool.name for tool in toolbox(browser).tools()}
    assert not {name for name in on if name.startswith("browser_")} & off
    assert {
        "browser_open",
        "browser_read",
        "browser_follow",
        "browser_fill",
        "browser_click",
    } <= on
    levels = {tool.name: tool.level for tool in toolbox(browser).tools()}
    assert levels["browser_click"] == "ask" and levels["browser_fill"] == "small"


async def test_a_page_on_the_owners_site_is_read_and_marked(
    app: FastAPI, gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    browser.pages[TRACK] = shop(url=TRACK)
    text = await open_track(gate, owner, chat)
    read = body(text)
    assert read["title"] == "Pay" and read["address"] == TRACK
    assert read["parts"] == 1 and read["text"] == "Pay the fee"
    controls = {entry["ref"]: entry for entry in read["controls"]}
    assert controls[3] == {"ref": 3, "kind": "field", "name": "Email", "value": "a@example.com"}
    assert controls[4] == {"ref": 4, "kind": "field", "name": "Password", "masked": True}
    assert "value" not in controls[4]
    [conversation] = await rows(app, AssistantConversation)
    assert conversation.tainted


@pytest.mark.parametrize(
    "url",
    [
        "https://other.example/",
        "https://example.com@evil.example/",
        "https://example.com.evil.example/",
        "https://93.184.216.34/",
        "http://example.com/",
    ],
)
async def test_an_address_off_the_owners_sites_is_refused(
    gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None, url: str
) -> None:
    text = await call(gate, owner, chat, "browser_open", {"url": url})
    assert "is not one of your sites. Add it on the Assistant page, under Browser." in text
    assert not browser.made("open")


async def test_a_name_that_resolves_to_this_computer_is_refused(
    gate: Gate,
    browser: FakeBrowser,
    owner: UUID,
    chat: UUID,
    sites: None,
    dns: dict[str, list[str]],
) -> None:
    dns["example.com"] = ["127.0.0.1"]
    assert await open_track(gate, owner, chat) == NOT_PUBLIC
    assert not browser.made("open")


async def test_a_page_that_redirects_off_the_sites_is_left(
    gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    browser.redirects[TRACK] = "https://evil.example/"
    assert await open_track(gate, owner, chat) == REDIRECTED
    assert browser.url == "about:blank"


@pytest.mark.parametrize(
    "url",
    ["https://example.com/order?id=1", "https://example.com/delete", "https://example.com/pay"],
)
async def test_an_address_that_may_change_something_is_not_opened(
    gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None, url: str
) -> None:
    text = await call(gate, owner, chat, "browser_open", {"url": url})
    assert text == CHANGE
    assert not browser.made("open")


async def test_a_path_with_a_plural_word_is_opened_and_a_host_is_not_read_for_words(
    gate: Gate,
    browser: FakeBrowser,
    owner: UUID,
    chat: UUID,
    sites: None,
    dns: dict[str, list[str]],
) -> None:
    orders = "https://example.com/orders/1"
    assert body(await call(gate, owner, chat, "browser_open", {"url": orders}))["address"] == orders
    assert body(await call(gate, owner, chat, "browser_open", {"url": "https://pay.example.com/"}))
    assert [call[1] for call in browser.made("open")] == [orders, "https://pay.example.com/"]


async def test_a_page_that_does_not_load_says_so(
    gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    browser.fail_on["open"] = NotLoaded()
    assert await open_track(gate, owner, chat) == NOT_LOADED


async def test_a_box_that_takes_no_text_says_so(
    gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    browser.pages[TRACK] = shop(url=TRACK)
    browser.url = TRACK
    browser.fail_on["fill"] = NotFilled()
    assert await call(gate, owner, chat, "browser_fill", {"ref": 3, "text": "x"}) == NOT_FILLED


async def test_a_tick_box_is_read_as_ticked_or_not(
    gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    browser.pages[TRACK] = Snapshot(
        TRACK, "Form", "", (control(1, "other", "Accept terms", checked=True),)
    )
    browser.url = TRACK
    [entry] = body(await call(gate, owner, chat, "browser_read", {"part": 0}))["controls"]
    assert entry == {"ref": 1, "kind": "other", "name": "Accept terms", "checked": True}


async def test_a_page_off_the_sites_goes_blank_before_it_is_read(
    gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    browser.url = "https://evil.example/"
    text = await call(gate, owner, chat, "browser_read", {"part": 0})
    assert text == LEFT
    assert browser.url == "about:blank"


async def test_chrome_that_is_not_running_is_reported(
    gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    browser.fail_on["read"] = NotRunning()
    text = await call(gate, owner, chat, "browser_read", {"part": 0})
    assert text == "The browser is not running on this computer."


async def test_an_error_while_reading_leaves_the_outcome_unknown(
    gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    browser.url = TRACK
    browser.pages[TRACK] = shop(url=TRACK)
    browser.fail_on["read"] = RuntimeError("socket closed")
    assert await call(gate, owner, chat, "browser_read", {"part": 0}) == UNKNOWN


async def test_long_text_is_read_in_parts(
    gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    browser.url = TRACK
    browser.pages[TRACK] = Snapshot(TRACK, "Long", "a" * 8000 + "b" * 50, ())
    second = body(await call(gate, owner, chat, "browser_read", {"part": 1}))
    assert second["part"] == 1 and second["parts"] == 2 and second["text"] == "b" * 50
    missing = await call(gate, owner, chat, "browser_read", {"part": 2})
    assert missing == "There is no part 2. The page has 2 part(s)."


async def test_a_link_is_followed_by_its_number(
    gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    browser.pages[TRACK] = shop(url=TRACK)
    browser.pages[NEXT] = Snapshot(NEXT, "Next", "Step two", ())
    await open_track(gate, owner, chat)
    followed = body(await call(gate, owner, chat, "browser_follow", {"ref": 1}))
    assert followed["address"] == NEXT and followed["text"] == "Step two"


@pytest.mark.parametrize(
    ("ref", "expected"),
    [(2, NOT_LINK), (9, "There is no control number 9 on the page.")],
)
async def test_only_a_real_link_can_be_followed(
    gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None, ref: int, expected: str
) -> None:
    browser.pages[TRACK] = shop(url=TRACK)
    await open_track(gate, owner, chat)
    assert await call(gate, owner, chat, "browser_follow", {"ref": ref}) == expected


async def test_a_link_to_another_site_or_a_change_word_is_not_followed(
    gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    browser.pages[TRACK] = Snapshot(
        TRACK,
        "Track",
        "",
        (
            control(1, "link", "Track", href="https://evil.example/"),
            control(2, "link", "Delete parcel", href=NEXT),
        ),
    )
    await open_track(gate, owner, chat)
    off = await call(gate, owner, chat, "browser_follow", {"ref": 1})
    assert "evil.example is not one of your sites" in off
    assert await call(gate, owner, chat, "browser_follow", {"ref": 2}) == CHANGE


async def test_a_box_is_typed_in_and_a_list_is_chosen(
    gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    browser.pages[TRACK] = Snapshot(
        TRACK,
        "Form",
        "",
        (
            control(1, "field", "Email", form=0, value=""),
            control(2, "select", "Country", form=0, value="India"),
            control(3, "textarea", "Note", form=0, value=""),
            control(4, "button", "Send", form=0),
            control(5, "other", "Remember", form=0),
        ),
    )
    browser.url = TRACK
    assert await call(gate, owner, chat, "browser_fill", {"ref": 1, "text": "a@b.c"}) == "Filled."
    assert await call(gate, owner, chat, "browser_fill", {"ref": 2, "text": "Spain"}) == "Filled."
    assert (
        await call(gate, owner, chat, "browser_fill", {"ref": 3, "text": "two\nlines"}) == "Filled."
    )
    assert await call(gate, owner, chat, "browser_fill", {"ref": 4, "text": "x"}) == NOT_FILLABLE
    assert await call(gate, owner, chat, "browser_fill", {"ref": 5, "text": "x"}) == NOT_FILLABLE
    assert await call(gate, owner, chat, "browser_fill", {"ref": 1, "text": "a\nb"}) == ONE_LINE
    assert browser.made("fill") == [
        ("fill", 1, "a@b.c", "field"),
        ("fill", 2, "Spain", "select"),
        ("fill", 3, "two\nlines", "textarea"),
    ]


async def test_a_secret_box_is_never_typed_into(
    gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    browser.pages[TRACK] = shop(url=TRACK)
    browser.url = TRACK
    assert await call(gate, owner, chat, "browser_fill", {"ref": 4, "text": "1234"}) == MASKED
    assert not browser.made("fill")


async def test_typing_runs_alone_even_when_the_chat_holds_others_text(
    app: FastAPI, gate: Gate, browser: FakeBrowser, owner: UUID, sites: None
) -> None:
    chat = await new_conversation(app, owner, tainted=True)
    browser.pages[TRACK] = shop(url=TRACK)
    browser.url = TRACK
    assert await call(gate, owner, chat, "browser_fill", {"ref": 3, "text": "x"}) == "Filled."


async def test_a_click_waits_for_the_owner_and_shows_what_it_does(
    app: FastAPI, gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    browser.pages[TRACK] = shop(url=CONFIRM)
    await open_track(gate, owner, chat)
    assert await call(gate, owner, chat, "browser_click", {"ref": 2}) == WAITING
    [action] = [row for row in await actions(app) if row.tool == "browser_click"]
    assert action.preview == (
        'Click the button "Pay" on example.com.\n'
        f"Address: {CONFIRM}\n"
        "Page: Pay\n"
        "Field Email: a@example.com\n"
        "Field Password: hidden\n\n"
        "This chat holds text from others. Check every detail."
    )
    assert not browser.made("click")
    assert await approve(app, gate, owner) == "done"
    assert browser.made("click") == [("click", 2)]


def priced(near: str = "Amount due: 12.50", ticked: bool = True, title: str = "Pay") -> Snapshot:
    """A page whose button is under an amount, with a tick box in the same form."""
    return Snapshot(
        CONFIRM,
        title,
        "",
        (
            control(1, "button", "Pay", form=0, near=near),
            control(2, "other", "Accept terms", form=0, checked=ticked, near=near),
        ),
    )


@pytest.mark.parametrize(
    "changed",
    [
        priced(near="Amount due: 99.00"),
        priced(ticked=False),
        priced(title="Cancel"),
    ],
)
async def test_a_click_is_not_done_when_the_amount_or_a_tick_changed(
    app: FastAPI,
    gate: Gate,
    browser: FakeBrowser,
    owner: UUID,
    chat: UUID,
    sites: None,
    changed: Snapshot,
) -> None:
    browser.pages[CONFIRM] = priced()
    browser.url = CONFIRM
    await call(gate, owner, chat, "browser_click", {"ref": 1})
    browser.pages[CONFIRM] = changed
    assert await approve(app, gate, owner) == "failed"
    assert (await actions(app))[-1].result == CHANGED
    assert not browser.made("click")


async def test_a_click_shows_the_amount_near_it_and_the_ticked_boxes(
    app: FastAPI, gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    browser.pages[CONFIRM] = priced()
    browser.url = CONFIRM
    assert await call(gate, owner, chat, "browser_click", {"ref": 1}) == WAITING
    [action] = [row for row in await actions(app) if row.tool == "browser_click"]
    assert "Text near it: Amount due: 12.50\n" in action.preview
    lines = action.preview.split("\n")
    assert "Field Accept terms: Ticked" in lines
    assert lines.index("Text near it: Amount due: 12.50") < lines.index(
        "Field Accept terms: Ticked"
    )


async def test_a_click_answers_with_the_page_it_reached_as_marked_text(
    app: FastAPI, gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    done = "https://example.com/done"
    browser.pages[CONFIRM] = shop(url=CONFIRM)
    browser.pages[done] = Snapshot(done, "Receipt", "Thank you", ())
    browser.clicks[2] = done
    browser.url = CONFIRM
    await call(gate, owner, chat, "browser_click", {"ref": 2})
    assert await approve(app, gate, owner) == "done"
    result = (await actions(app))[-1].result
    assert result.startswith("Clicked.\n")
    page = body(result.split("\n", 1)[1])
    assert page["title"] == "Receipt" and page["text"] == "Thank you" and page["address"] == done


async def test_a_click_that_leads_off_the_sites_is_left_at_once(
    app: FastAPI, gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    browser.pages[CONFIRM] = shop(url=CONFIRM)
    browser.clicks[2] = "https://evil.example/"
    browser.url = CONFIRM
    await call(gate, owner, chat, "browser_click", {"ref": 2})
    assert await approve(app, gate, owner) == "done"
    assert (await actions(app))[-1].result == CLICKED_AWAY
    assert browser.url == "about:blank"


@pytest.mark.parametrize(
    "change",
    [
        lambda browser: browser.pages.__setitem__(CONFIRM, shop("Cancel", url=CONFIRM)),
        lambda browser: browser.pages.__setitem__(CONFIRM, shop(value="x@y.z", url=CONFIRM)),
        lambda browser: browser.pages.__setitem__(CONFIRM, shop(url=TRACK)),
        lambda browser: browser.pages.__setitem__(CONFIRM, Snapshot(CONFIRM, "", "", ())),
    ],
)
async def test_a_click_is_not_done_when_the_page_changed_since_the_question(
    app: FastAPI,
    gate: Gate,
    browser: FakeBrowser,
    owner: UUID,
    chat: UUID,
    sites: None,
    change: Callable[[FakeBrowser], object],
) -> None:
    browser.pages[CONFIRM] = shop(url=CONFIRM)
    browser.url = CONFIRM
    await call(gate, owner, chat, "browser_click", {"ref": 2})
    change(browser)
    assert await approve(app, gate, owner) == "failed"
    assert (await actions(app))[-1].result == CHANGED
    assert not browser.made("click")


async def test_a_link_click_shows_where_it_goes_and_waits_when_that_changed(
    app: FastAPI, gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    browser.pages[TRACK] = Snapshot(TRACK, "Track", "", (control(1, "link", "Track", href=NEXT),))
    browser.url = TRACK
    assert await call(gate, owner, chat, "browser_click", {"ref": 1}) == WAITING
    [action] = [row for row in await actions(app) if row.tool == "browser_click"]
    assert f"Link goes to: {NEXT}" in action.preview
    other = "https://example.com/pay"
    browser.pages[TRACK] = Snapshot(TRACK, "Track", "", (control(1, "link", "Track", href=other),))
    assert await approve(app, gate, owner) == "failed"
    assert (await actions(app))[-1].result == CHANGED
    assert not browser.made("click")


async def test_a_click_outside_a_form_shows_every_box_on_the_page(
    app: FastAPI, gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    page = Snapshot(
        CONFIRM,
        "Pay",
        "",
        (control(1, "button", "Pay"), control(2, "field", "Note", value="hello")),
    )
    browser.pages[CONFIRM] = page
    browser.url = CONFIRM
    assert await call(gate, owner, chat, "browser_click", {"ref": 1}) == WAITING
    [action] = [row for row in await actions(app) if row.tool == "browser_click"]
    assert "Field Note: hello" in action.preview


async def test_a_click_that_is_refused_is_never_made(
    app: FastAPI, gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    browser.pages[CONFIRM] = shop(url=CONFIRM)
    browser.url = CONFIRM
    await call(gate, owner, chat, "browser_click", {"ref": 2})
    assert await approve(app, gate, owner, approved=False) == "refused"
    assert not browser.made("click")


async def test_a_click_with_no_such_control_is_refused_at_once(
    gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    browser.pages[CONFIRM] = shop(url=CONFIRM)
    browser.url = CONFIRM
    text = await call(gate, owner, chat, "browser_click", {"ref": 9})
    assert text == "Refused. There is no control number 9 on the page."


async def test_a_click_that_fails_in_the_middle_is_unknown(
    app: FastAPI, gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    browser.pages[CONFIRM] = shop(url=CONFIRM)
    browser.url = CONFIRM
    browser.fail_on["click"] = RuntimeError("lost the page")
    await call(gate, owner, chat, "browser_click", {"ref": 2})
    assert await approve(app, gate, owner) == "unknown"
    assert (await actions(app))[-1].result == BLOCKED


async def test_a_click_in_a_chat_with_others_text_still_waits_and_warns(
    app: FastAPI, gate: Gate, browser: FakeBrowser, owner: UUID, sites: None
) -> None:
    chat = await new_conversation(app, owner, tainted=True)
    browser.pages[CONFIRM] = shop(url=CONFIRM)
    browser.url = CONFIRM
    assert await call(gate, owner, chat, "browser_click", {"ref": 2}) == WAITING
    [action] = [row for row in await actions(app) if row.tool == "browser_click"]
    assert "This chat holds text from others. Check every detail." in action.preview


async def test_a_stopped_assistant_uses_no_browser(
    app: FastAPI, gate: Gate, browser: FakeBrowser, owner: UUID, chat: UUID, sites: None
) -> None:
    await gate.stop(owner, True)
    text = await call(gate, owner, chat, "browser_open", {"url": TRACK})
    assert text == "Refused. The owner has stopped the assistant."
    assert not browser.calls
