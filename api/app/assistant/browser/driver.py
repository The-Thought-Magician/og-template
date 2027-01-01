"""The browser itself. Chrome runs on the owner's computer with its debugging address on loopback.

Each call connects, works on one tab that this app keeps, and disconnects. Chrome is never started
or closed here, and the owner's other tabs are left alone. Playwright is imported only here, and
only when a call is made.
"""

from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol
from urllib.parse import urlsplit

import httpx

from app.assistant.browser.policy import allowed, masked, public_host
from app.config import Settings

if TYPE_CHECKING:
    from playwright.async_api import BrowserContext, Dialog, Download, Page, Route

# The name that marks this app's tab. It is set on the window, so it is found again on each call.
NAME = "og-assistant"
TIMEOUT_MS = 20_000
# A click may start a load. The wait is short, and it may time out without harm.
LOAD_MS = 5_000
PROBE_SECONDS = 2.0
FIELDS = ("field", "textarea", "select")
# The text kept from the part of the page around a control, for the owner to see an amount.
NEAR_CHARS = 600

# The visible controls, numbered from 1, with what is needed to describe them. A secret field is
# described without its value: the value is read later, only for the fields that are not secret.
DESCRIBE = """() => {
  document.querySelectorAll('[data-og-ref]').forEach(el => el.removeAttribute('data-og-ref'));
  const BUTTONS = ['button', 'submit', 'reset', 'image'];
  const OTHERS = ['checkbox', 'radio', 'file', 'range', 'color'];
  const shown = el => el.getClientRects().length > 0
    && getComputedStyle(el).visibility !== 'hidden';
  const text = el => (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
  // The text around a control: its closest form, dialog, section, article or table row, or the
  // page's main part when there is none.
  const main = document.querySelector('main, [role=main]') || document.body;
  const near = el => text(el.closest('form, dialog, section, article, tr') || main);
  const found = [...document.querySelectorAll(
    'a[href], button, input:not([type=hidden]), textarea, select, [role=tab]')]
    .filter(shown).slice(0, 200);
  return found.map((el, index) => {
    el.setAttribute('data-og-ref', String(index + 1));
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    let kind = 'other';
    if (el.getAttribute('role') === 'tab') kind = 'tab';
    else if (tag === 'a') kind = 'link';
    else if (tag === 'button' || BUTTONS.includes(type)) kind = 'button';
    else if (tag === 'select') kind = 'select';
    else if (tag === 'textarea') kind = 'textarea';
    else if (tag === 'input' && !OTHERS.includes(type)) kind = 'field';
    const named = el.labels && el.labels[0] ? text(el.labels[0]) : '';
    const label = named || el.getAttribute('aria-label') || '';
    const placeholder = el.getAttribute('placeholder') || '';
    const attribute = el.getAttribute('name') || '';
    const title = el.getAttribute('title') || '';
    const isField = ['field', 'textarea', 'select'].includes(kind);
    // A tick box is named by its label, as a text box is, not by its value.
    const isBox = ['checkbox', 'radio'].includes(type);
    // Every part that can show what a control does, so that a word in any of them is seen.
    const parts = [el.getAttribute('aria-label'), text(el), el.value, title,
      ...[...el.querySelectorAll('img[alt]')].map(img => img.alt), attribute];
    const name = isField || isBox
      ? (label || placeholder || attribute)
      : [...new Set(parts.filter(Boolean).map(part => String(part).trim()).filter(Boolean))]
        .join(' ');
    return {
      ref: index + 1, kind, name, type,
      href: tag === 'a' ? el.href : '',
      form: el.form ? [...document.forms].indexOf(el.form) : -1,
      checked: isBox ? el.checked : null,
      near: near(el),
      hints: [el.getAttribute('autocomplete') || '', attribute, label, placeholder,
        el.id || '', el.getAttribute('aria-label') || '', title],
    };
  });
}"""
VALUES = """refs => refs.map(ref => {
  // A page can put a second element under the same number. Its value is then not read.
  const found = document.querySelectorAll(`[data-og-ref='${ref}']`);
  if (found.length !== 1) return [ref, null];
  const el = found[0];
  const value = el.tagName === 'SELECT'
    ? ((el.options[el.selectedIndex] || {}).text || '') : (el.value || '');
  return [ref, value];
})"""
TEXT = "() => document.body ? document.body.innerText : ''"
IS_OURS = "() => window.name"
MARK = "name => { window.name = name; }"


class NotRunning(Exception):
    """Chrome does not answer at the debugging address."""


class NotLoaded(Exception):
    """The page did not load. Nothing is known about what it did, so it is only reported."""


class NotFilled(Exception):
    """The box did not take the text."""


@dataclass(frozen=True)
class Control:
    ref: int
    kind: str  # link, button, tab, field, textarea, select or other
    name: str
    href: str  # the address of a link, else ""
    form: int  # the number of the form on the page, -1 for none
    masked: bool
    value: str | None  # None for a masked field and for a control that holds no text
    checked: bool | None = None  # the state of a tick box or a radio button, else None
    near: str = ""  # the text around the control, at most NEAR_CHARS


@dataclass(frozen=True)
class Snapshot:
    url: str
    title: str
    text: str
    controls: tuple[Control, ...]


class Driver(Protocol):
    """The browser. `sites` are the owner's sites: the pages the browser goes to, and the requests
    a page makes while a call runs, are kept to them and to public addresses."""

    async def running(self) -> bool: ...

    async def open(self, url: str, sites: Sequence[str]) -> Snapshot: ...

    async def read(self, sites: Sequence[str]) -> Snapshot: ...

    async def fill(self, ref: int, text: str, kind: str, sites: Sequence[str]) -> None: ...

    async def click(self, ref: int, sites: Sequence[str]) -> Snapshot: ...

    async def blank(self) -> None: ...


def _ref(ref: int) -> str:
    return f"[data-og-ref='{ref}']"


async def _may_load(url: str, sites: Sequence[str], navigation: bool) -> bool:
    """A page goes only to the owner's sites. Any request it makes goes only to https on a name
    that resolves to public addresses: never to this computer or the home network."""
    parts = urlsplit(url)
    if parts.scheme == "data" and not navigation:
        return True
    if parts.scheme != "https":
        return False
    if navigation and not allowed(url, sites):
        return False
    return await public_host(parts.hostname or "")


def _router(sites: Sequence[str]) -> Callable[["Route"], Awaitable[None]]:
    async def route(call: "Route") -> None:
        try:
            loads = await _may_load(call.request.url, sites, call.request.is_navigation_request())
        except ValueError:
            loads = False
        if loads:
            await call.continue_()
        else:
            await call.abort()

    return route


async def _guard(tab: "Page", sites: Sequence[str]) -> None:
    """Pop-ups are closed, downloads cancelled and dialogs dismissed, so no page can hold the
    call or change something by itself. Each request the page makes is checked by _may_load.
    A tab that has closed under the handler is not an error here, so the handlers swallow it."""
    from playwright.async_api import Error

    async def close_popup(popup: "Page") -> None:
        with suppress(Error):
            await popup.close()

    async def cancel_download(download: "Download") -> None:
        with suppress(Error):
            await download.cancel()

    async def dismiss_dialog(dialog: "Dialog") -> None:
        with suppress(Error):
            await dialog.dismiss()

    tab.set_default_timeout(TIMEOUT_MS)
    tab.on("popup", close_popup)
    tab.on("download", cancel_download)
    tab.on("dialog", dismiss_dialog)
    await tab.route("**/*", _router(sites))


async def _own_tab(context: "BrowserContext") -> "Page":
    from playwright.async_api import Error

    for tab in context.pages:
        try:
            if await tab.evaluate(IS_OURS) == NAME:
                return tab
        except Error:
            continue
    tab = await context.new_page()
    await tab.evaluate(MARK, NAME)
    return tab


async def _snapshot(tab: "Page") -> Snapshot:
    rows = await tab.evaluate(DESCRIBE)
    secret = {
        row["ref"]: row["kind"] in FIELDS and masked(row["type"], *row["hints"]) for row in rows
    }
    readable = [row["ref"] for row in rows if row["kind"] in FIELDS and not secret[row["ref"]]]
    values = dict(await tab.evaluate(VALUES, readable))
    controls = tuple(
        Control(
            ref=row["ref"],
            kind=row["kind"],
            name=row["name"],
            href=row["href"],
            form=row["form"],
            masked=secret[row["ref"]],
            value=values.get(row["ref"]),
            checked=row["checked"],
            near=row["near"][:NEAR_CHARS],
        )
        for row in rows
    )
    return Snapshot(
        url=tab.url,
        title=await tab.title(),
        text=await tab.evaluate(TEXT),
        controls=controls,
    )


class PlaywrightDriver:
    """The real driver, over Chrome's debugging address."""

    def __init__(self, url: str) -> None:
        self.url = url

    @asynccontextmanager
    async def _tab(self, sites: Sequence[str]) -> AsyncIterator["Page"]:
        from playwright.async_api import Error, async_playwright

        async with async_playwright() as playwright:
            try:
                browser = await playwright.chromium.connect_over_cdp(self.url, timeout=TIMEOUT_MS)
            except Error:
                raise NotRunning from None
            tab = await _own_tab(browser.contexts[0])
            try:
                await _guard(tab, sites)
                yield tab
            finally:
                # A request still in flight raises in its route callback once the connection
                # closes, so the routes are taken off here, also after an error.
                with suppress(Error):
                    await tab.unroute_all(behavior="ignoreErrors")
                # Chrome clears a window's name on some moves to another site. Without the name the
                # next call would not find this tab, and would open a blank one.
                with suppress(Error):
                    await tab.evaluate(MARK, NAME)

    async def running(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=PROBE_SECONDS, trust_env=False) as client:
                reply = await client.get(f"{self.url}/json/version")
        except httpx.HTTPError:
            return False
        return reply.status_code == 200

    async def open(self, url: str, sites: Sequence[str]) -> Snapshot:
        from playwright.async_api import Error

        async with self._tab(sites) as tab:
            try:
                await tab.goto(url, timeout=TIMEOUT_MS)
            except Error:
                raise NotLoaded from None
            return await _snapshot(tab)

    async def read(self, sites: Sequence[str]) -> Snapshot:
        async with self._tab(sites) as tab:
            return await _snapshot(tab)

    async def fill(self, ref: int, text: str, kind: str, sites: Sequence[str]) -> None:
        from playwright.async_api import Error

        async with self._tab(sites) as tab:
            target = tab.locator(_ref(ref))
            try:
                if kind == "select":
                    await target.select_option(label=text)
                else:
                    await target.fill(text)
            except Error:
                raise NotFilled from None

    async def click(self, ref: int, sites: Sequence[str]) -> Snapshot:
        from playwright.async_api import Error

        # An error here is left as it is: the click may have happened, so the outcome is not known.
        async with self._tab(sites) as tab:
            await tab.locator(_ref(ref)).click()
            with suppress(Error):
                await tab.wait_for_load_state(timeout=LOAD_MS)
            return await _snapshot(tab)

    async def blank(self) -> None:
        async with self._tab(()) as tab:
            await tab.goto("about:blank")


def driver_for(settings: Settings) -> Driver | None:
    """The driver for the owner's Chrome, or None when the browser is off."""
    url = settings.assistant_browser_url
    return PlaywrightDriver(url) if url else None
