"""The driver against a real Chrome. It runs only when ASSISTANT_BROWSER_URL names the Chrome's
debugging address, such as http://127.0.0.1:9224. The page is a small one in this file, and the
driver is used directly, since the site policy does not allow a local address."""

import os

import pytest

from app.assistant.browser.driver import PlaywrightDriver

URL = os.environ.get("ASSISTANT_BROWSER_URL", "")
PAGE = (
    "data:text/html,<title>Parcel</title><p>Status: sent</p>"
    "<label>Query <input name=q></label><button>Search</button>"
)

pytestmark = pytest.mark.skipif(not URL, reason="ASSISTANT_BROWSER_URL is not set")


async def test_a_real_chrome_is_read_filled_and_left_blank() -> None:
    driver = PlaywrightDriver(URL)
    assert await driver.running()
    page = await driver.open(PAGE)
    assert page.title == "Parcel"
    assert "Status: sent" in page.text
    query = next(control for control in page.controls if control.name == "Query")
    assert query.kind == "field"
    await driver.fill(query.ref, "parcel 42", "field")
    again = await driver.read()
    filled = next(control for control in again.controls if control.ref == query.ref)
    assert filled.value == "parcel 42"
    await driver.blank()
