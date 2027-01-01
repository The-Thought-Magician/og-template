"""The real driver, against a fake of the Playwright objects it uses, and a loopback server for
the probe. The real Chrome is in tests/live."""

import asyncio
import socket
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from typing import Any, cast

import pytest
from playwright.async_api import Error

from app.assistant.browser import driver as driver_module
from app.assistant.browser.driver import (
    NAME,
    NotFilled,
    NotLoaded,
    NotRunning,
    PlaywrightDriver,
    driver_for,
)
from app.config import Settings


class FakeLocator:
    def __init__(self, fail: set[str]) -> None:
        self.actions: list[tuple[Any, ...]] = []
        self.fail = fail

    def _act(self, name: str, *args: object) -> None:
        if name in self.fail:
            raise Error(f"{name} failed")
        self.actions.append((name, *args))

    async def fill(self, text: str) -> None:
        self._act("fill", text)

    async def select_option(self, label: str) -> None:
        self._act("select", label)

    async def click(self) -> None:
        self._act("click")


class FakeRequest:
    def __init__(self, url: str, navigation: bool) -> None:
        self.url = url
        self.navigation = navigation

    def is_navigation_request(self) -> bool:
        return self.navigation


class FakeRoute:
    def __init__(self, url: str, navigation: bool) -> None:
        self.request = FakeRequest(url, navigation)
        self.done: list[str] = []

    async def continue_(self) -> None:
        self.done.append("continue")

    async def abort(self, error_code: str = "failed") -> None:
        self.done.append("abort")


class FakeEvent:
    """A pop-up, download or dialog. `broken` is one that has gone before it is handled."""

    def __init__(self, broken: bool = False) -> None:
        self.done: list[str] = []
        self.broken = broken

    def _act(self, name: str) -> None:
        if self.broken:
            raise Error(f"{name} failed")
        self.done.append(name)

    async def close(self) -> None:
        self._act("close")

    async def cancel(self) -> None:
        self._act("cancel")

    async def dismiss(self) -> None:
        self._act("dismiss")


class FakeTab:
    def __init__(
        self,
        name: str = "",
        url: str = "https://example.com/",
        rows: list[dict[str, Any]] | None = None,
        values: dict[int, str] | None = None,
        broken: bool = False,
    ) -> None:
        self.name = name
        self.url = url
        self.rows = rows or []
        self.values = values or {}
        self.broken = broken
        self.text = "Parcel status: sent"
        self.handlers: dict[str, Any] = {}
        self.timeouts: list[int] = []
        self.visited: list[str] = []
        self.locators: list[FakeLocator] = []
        self.read_values: list[list[int]] = []
        self.routes: list[tuple[str, Callable[[FakeRoute], Awaitable[None]]]] = []
        # The actions that raise, by name: goto, title, wait, unroute, and the locator's own.
        self.fail: set[str] = set()
        self.waits: list[object] = []
        self.unrouted: list[str] = []

    async def route(self, pattern: str, handler: Callable[[FakeRoute], Awaitable[None]]) -> None:
        self.routes.append((pattern, handler))

    async def unroute_all(self, behavior: str = "default") -> None:
        if "unroute" in self.fail:
            raise Error("connection closed")
        self.unrouted.append(behavior)

    async def wait_for_load_state(self, state: str | None = None, **options: object) -> None:
        if "wait" in self.fail:
            raise Error("load timed out")
        self.waits.append(options["timeout"])

    def on(self, event: str, handler: Callable[[Any], Awaitable[object]]) -> None:
        self.handlers[event] = handler

    def set_default_timeout(self, milliseconds: int) -> None:
        self.timeouts.append(milliseconds)

    async def evaluate(self, script: str, arg: object = None) -> object:
        if script == driver_module.IS_OURS:
            if self.broken:
                raise Error("Cannot access this page")
            return self.name
        if script == driver_module.MARK:
            self.name = arg
            return None
        if script == driver_module.DESCRIBE:
            return self.rows
        if script == driver_module.VALUES:
            refs = cast("list[int]", arg)
            self.read_values.append(refs)
            return [[ref, self.values.get(ref, "")] for ref in refs]
        if script == driver_module.TEXT:
            return self.text
        raise AssertionError(script[:40])

    async def title(self) -> str:
        if "title" in self.fail:
            raise Error("page gone")
        return "Parcel"

    async def goto(self, url: str, **options: object) -> None:
        if "goto" in self.fail:
            raise Error("net::ERR_FAILED")
        self.visited.append(url)
        self.url = url

    def locator(self, selector: str) -> FakeLocator:
        found = FakeLocator(self.fail)
        self.locators.append(found)
        return found


class FakeContext:
    def __init__(self, pages: list[FakeTab]) -> None:
        self.pages = pages

    async def new_page(self) -> FakeTab:
        tab = FakeTab()
        self.pages.append(tab)
        return tab


class FakeBrowser:
    def __init__(self, pages: list[FakeTab]) -> None:
        self.contexts = [FakeContext(pages)]


class Chrome:
    """What a test sets up: the tabs Chrome has, or that it is not running."""

    def __init__(self) -> None:
        self.pages: list[FakeTab] = []
        self.refuse = False
        self.urls: list[str] = []

    async def connect_over_cdp(self, url: str, **options: object) -> FakeBrowser:
        self.urls.append(url)
        if self.refuse:
            raise Error("connect ECONNREFUSED")
        return FakeBrowser(self.pages)


class Launcher:
    def __init__(self, chrome: Chrome) -> None:
        self.chromium = chrome

    async def __aenter__(self) -> "Launcher":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


@pytest.fixture
def chrome(monkeypatch: pytest.MonkeyPatch) -> Iterator[Chrome]:
    found = Chrome()
    import playwright.async_api as api

    monkeypatch.setattr(api, "async_playwright", lambda: Launcher(found))
    yield found


SITES = ("example.com",)


def driver(chrome: Chrome) -> PlaywrightDriver:
    return PlaywrightDriver("http://127.0.0.1:9224")


ROWS: list[dict[str, Any]] = [
    {
        "ref": 1,
        "kind": "link",
        "name": "Track",
        "type": "",
        "href": "https://example.com/t",
        "form": -1,
        "checked": None,
        "near": "Track",
        "hints": ["", "", "", ""],
    },  # fmt: skip
    {
        "ref": 2,
        "kind": "field",
        "name": "Email",
        "type": "text",
        "href": "",
        "form": 0,
        "checked": None,
        "near": "Email",
        "hints": ["email", "email", "Email", ""],
    },  # fmt: skip
    {
        "ref": 3,
        "kind": "field",
        "name": "Password",
        "type": "password",
        "href": "",
        "form": 0,
        "checked": None,
        "near": "Password",
        "hints": ["current-password", "pw", "Password", ""],
    },  # fmt: skip
    {
        "ref": 4,
        "kind": "select",
        "name": "Country",
        "type": "",
        "href": "",
        "form": 0,
        "checked": None,
        "near": "z" * 700,
        "hints": ["", "", "Country", ""],
    },  # fmt: skip
    {
        "ref": 5,
        "kind": "other",
        "name": "Remember",
        "type": "checkbox",
        "href": "",
        "form": 0,
        "checked": True,
        "near": "Remember me",
        "hints": ["", "", "", ""],
    },  # fmt: skip
]


async def test_the_controls_are_read_and_secret_values_are_not(chrome: Chrome) -> None:
    tab = FakeTab(name=NAME, rows=ROWS, values={2: "a@example.com", 3: "hunter2", 4: "India"})
    chrome.pages.append(tab)
    page = await driver(chrome).read(SITES)
    assert page.url == "https://example.com/"
    assert page.title == "Parcel"
    assert page.text == "Parcel status: sent"
    assert tab.read_values == [[2, 4]]
    by_ref = {control.ref: control for control in page.controls}
    assert by_ref[1].href == "https://example.com/t"
    assert by_ref[2].value == "a@example.com"
    assert by_ref[3].masked and by_ref[3].value is None
    assert by_ref[4].value == "India"
    assert by_ref[5].value is None and not by_ref[5].masked
    assert by_ref[5].checked is True and by_ref[5].near == "Remember me"
    assert by_ref[1].checked is None
    assert len(by_ref[4].near) == driver_module.NEAR_CHARS
    assert len(chrome.urls) == 1


async def test_the_tab_of_this_app_is_used_not_another(chrome: Chrome) -> None:
    other = FakeTab(name="", url="https://mail.example/")
    own = FakeTab(name=NAME, url="https://example.com/x")
    chrome.pages.extend([other, own])
    assert (await driver(chrome).read(SITES)).url == "https://example.com/x"


async def test_a_tab_that_cannot_be_read_is_skipped(chrome: Chrome) -> None:
    broken = FakeTab(broken=True)
    chrome.pages.append(broken)
    await driver(chrome).read(SITES)
    assert broken.name == ""
    assert chrome.pages[-1].name == NAME


async def test_a_new_tab_is_made_and_named_when_there_is_none(chrome: Chrome) -> None:
    page = await driver(chrome).read(SITES)
    assert page.url == "https://example.com/"
    assert len(chrome.pages) == 1 and chrome.pages[0].name == NAME


async def test_the_tab_keeps_its_name_when_chrome_clears_it_on_a_move(
    chrome: Chrome, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab = FakeTab(name=NAME)
    chrome.pages.append(tab)

    async def clears(url: str, **options: object) -> None:
        tab.url, tab.name = url, ""

    monkeypatch.setattr(tab, "goto", clears)
    await driver(chrome).open("https://example.com/next", SITES)
    assert (await driver(chrome).read(SITES)).url == "https://example.com/next"
    assert chrome.pages == [tab]


async def test_the_pop_ups_downloads_and_dialogs_are_closed_cancelled_or_dismissed(
    chrome: Chrome,
) -> None:
    tab = FakeTab(name=NAME)
    chrome.pages.append(tab)
    await driver(chrome).read(SITES)
    popup, download, dialog = FakeEvent(), FakeEvent(), FakeEvent()
    await tab.handlers["popup"](popup)
    await tab.handlers["download"](download)
    await tab.handlers["dialog"](dialog)
    assert (popup.done, download.done, dialog.done) == (["close"], ["cancel"], ["dismiss"])
    assert tab.timeouts == [driver_module.TIMEOUT_MS]


async def test_chrome_that_is_not_running_is_reported(chrome: Chrome) -> None:
    chrome.refuse = True
    with pytest.raises(NotRunning):
        await driver(chrome).read(SITES)


async def test_a_box_is_filled_and_a_list_is_chosen(chrome: Chrome) -> None:
    tab = FakeTab(name=NAME)
    chrome.pages.append(tab)
    await driver(chrome).fill(2, "a@example.com", "field", SITES)
    await driver(chrome).fill(4, "India", "select", SITES)
    assert tab.locators[0].actions == [("fill", "a@example.com")]
    assert tab.locators[1].actions == [("select", "India")]


async def test_the_pop_ups_and_dialogs_that_are_already_gone_are_not_an_error(
    chrome: Chrome,
) -> None:
    tab = FakeTab(name=NAME)
    chrome.pages.append(tab)
    await driver(chrome).read(SITES)
    gone = FakeEvent(broken=True)
    await tab.handlers["popup"](gone)
    await tab.handlers["download"](gone)
    await tab.handlers["dialog"](gone)
    assert gone.done == []


async def test_the_routes_are_taken_off_when_a_call_ends_even_after_an_error(
    chrome: Chrome,
) -> None:
    tab = FakeTab(name=NAME)
    tab.fail.add("title")
    chrome.pages.append(tab)
    with pytest.raises(Error):
        await driver(chrome).read(SITES)
    assert tab.unrouted == ["ignoreErrors"]


async def test_an_error_while_taking_the_routes_off_is_not_raised(chrome: Chrome) -> None:
    tab = FakeTab(name=NAME)
    tab.fail.add("unroute")
    chrome.pages.append(tab)
    page = await driver(chrome).read(SITES)
    assert page.title == "Parcel"


async def test_a_page_that_does_not_load_is_reported_as_not_loaded(chrome: Chrome) -> None:
    tab = FakeTab(name=NAME)
    tab.fail.add("goto")
    chrome.pages.append(tab)
    with pytest.raises(NotLoaded):
        await driver(chrome).open("https://example.com/", SITES)


async def test_a_box_that_does_not_take_text_is_reported_as_not_filled(chrome: Chrome) -> None:
    tab = FakeTab(name=NAME)
    tab.fail.add("fill")
    chrome.pages.append(tab)
    with pytest.raises(NotFilled):
        await driver(chrome).fill(2, "a@example.com", "field", SITES)


async def test_an_error_in_a_click_is_left_as_it_is(chrome: Chrome) -> None:
    tab = FakeTab(name=NAME)
    tab.fail.add("click")
    chrome.pages.append(tab)
    with pytest.raises(Error, match="click failed"):
        await driver(chrome).click(1, SITES)


async def test_a_click_waits_for_the_load_and_returns_the_page(chrome: Chrome) -> None:
    tab = FakeTab(name=NAME, url="https://example.com/next")
    chrome.pages.append(tab)
    page = await driver(chrome).click(1, SITES)
    assert page.url == "https://example.com/next" and page.text == "Parcel status: sent"
    assert tab.waits == [driver_module.LOAD_MS]


async def test_a_load_that_is_slow_after_a_click_is_not_an_error(chrome: Chrome) -> None:
    tab = FakeTab(name=NAME)
    tab.fail.add("wait")
    chrome.pages.append(tab)
    page = await driver(chrome).click(1, SITES)
    assert page.title == "Parcel"
    assert tab.waits == []


@pytest.fixture
async def names(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[dict[str, list[str]]]:
    table = {
        "example.com": ["93.184.216.34"],
        "cdn.example.net": ["151.101.1.1"],
        "lan.example": ["192.168.1.10"],
        "192.168.1.1": ["192.168.1.1"],
        "localhost": ["127.0.0.1"],
    }

    async def lookup(host: str, port: int, **kwargs: object) -> list[tuple[object, ...]]:
        if host not in table:
            raise socket.gaierror("no such name")
        return [(socket.AF_INET, 1, 6, "", (each, 443)) for each in table[host]]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", lookup)
    yield table


@pytest.mark.parametrize(
    ("url", "navigation", "loads"),
    [
        ("https://example.com/parcel", True, True),
        ("https://example.com/parcel", False, True),
        ("https://cdn.example.net/app.js", False, True),
        ("data:text/plain,hello", False, True),
        ("https://evil.example/", True, False),
        ("https://cdn.example.net/", True, False),
        ("https://example.com\\.lan.example/", True, False),
        ("https://lan.example/", False, False),
        ("https://192.168.1.1/admin", False, False),
        ("https://localhost/", False, False),
        ("http://example.com/", True, False),
        ("http://cdn.example.net/app.js", False, False),
        ("https://[::1]/", False, False),
        ("https://[bad", False, False),
        ("data:text/html,<p>x", True, False),
    ],
)
async def test_a_page_loads_only_public_addresses_and_goes_only_to_the_sites(
    chrome: Chrome, names: dict[str, list[str]], url: str, navigation: bool, loads: bool
) -> None:
    tab = FakeTab(name=NAME)
    chrome.pages.append(tab)
    await driver(chrome).open("https://example.com/", SITES)
    [(pattern, handler)] = tab.routes
    assert pattern == "**/*"
    route = FakeRoute(url, navigation)
    await handler(route)
    assert route.done == (["continue"] if loads else ["abort"])


async def test_a_control_is_clicked_and_the_tab_goes_blank(chrome: Chrome) -> None:
    tab = FakeTab(name=NAME)
    chrome.pages.append(tab)
    await driver(chrome).click(1, SITES)
    await driver(chrome).blank()
    await driver(chrome).open("https://example.com/next", SITES)
    assert tab.locators[0].actions == [("click",)]
    assert tab.visited == ["about:blank", "https://example.com/next"]


@pytest.fixture
async def answering() -> AsyncIterator[str]:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    server.close()
    await server.wait_closed()


async def test_running_is_true_when_chrome_answers_at_its_address(answering: str) -> None:
    assert await PlaywrightDriver(answering).running()


async def test_running_is_false_when_nothing_answers() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    assert not await PlaywrightDriver(f"http://127.0.0.1:{port}").running()


def test_the_driver_is_made_only_when_the_browser_is_on(settings: Settings) -> None:
    assert driver_for(settings) is None
    on = settings.model_copy(update={"assistant_browser_url": "http://127.0.0.1:9224"})
    made = driver_for(on)
    assert isinstance(made, PlaywrightDriver) and made.url == "http://127.0.0.1:9224"
