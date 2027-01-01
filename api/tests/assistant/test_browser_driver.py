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
    NotRunning,
    PlaywrightDriver,
    driver_for,
)
from app.config import Settings


class FakeLocator:
    def __init__(self) -> None:
        self.actions: list[tuple[Any, ...]] = []

    async def fill(self, text: str) -> None:
        self.actions.append(("fill", text))

    async def select_option(self, label: str) -> None:
        self.actions.append(("select", label))

    async def click(self) -> None:
        self.actions.append(("click",))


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
    def __init__(self) -> None:
        self.done: list[str] = []

    async def close(self) -> None:
        self.done.append("close")

    async def cancel(self) -> None:
        self.done.append("cancel")

    async def dismiss(self) -> None:
        self.done.append("dismiss")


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

    async def route(self, pattern: str, handler: Callable[[FakeRoute], Awaitable[None]]) -> None:
        self.routes.append((pattern, handler))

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
        return "Parcel"

    async def goto(self, url: str, **options: object) -> None:
        self.visited.append(url)
        self.url = url

    def locator(self, selector: str) -> FakeLocator:
        found = FakeLocator()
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
        "hints": ["", "", "", ""],
    },  # fmt: skip
    {
        "ref": 2,
        "kind": "field",
        "name": "Email",
        "type": "text",
        "href": "",
        "form": 0,
        "hints": ["email", "email", "Email", ""],
    },  # fmt: skip
    {
        "ref": 3,
        "kind": "field",
        "name": "Password",
        "type": "password",
        "href": "",
        "form": 0,
        "hints": ["current-password", "pw", "Password", ""],
    },  # fmt: skip
    {
        "ref": 4,
        "kind": "select",
        "name": "Country",
        "type": "",
        "href": "",
        "form": 0,
        "hints": ["", "", "Country", ""],
    },  # fmt: skip
    {
        "ref": 5,
        "kind": "other",
        "name": "Remember",
        "type": "",
        "href": "",
        "form": 0,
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
