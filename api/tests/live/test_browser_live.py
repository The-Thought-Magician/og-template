"""The driver against a real Chrome. It runs only when ASSISTANT_BROWSER_URL names the Chrome's
debugging address, such as http://127.0.0.1:9224. The page is a small one in this file, and the
driver is used directly, since the site policy does not allow a local address: the page's own
address is let through by replacing the check for this test only."""

import os

import pytest

from app.assistant.browser import driver as driver_module
from app.assistant.browser.driver import PlaywrightDriver

URL = os.environ.get("ASSISTANT_BROWSER_URL", "")
SITES = ("example.com",)
# No "#" or "%" in the page, since they would change the data address.
PAGE = (
    "data:text/html,<title>Parcel</title><p>Status: sent</p>"
    "<label>Query <input name=q></label>"
    "<label>Password <input type=password name=pw value=secret></label>"
    "<form><p>Amount due: 12.50</p>"
    "<label>Amount <input name=amount value=12.50></label>"
    "<label><input type=checkbox name=terms checked> Accept terms</label>"
    "<button type=button onclick=\"document.querySelector('p').textContent='Status: paid'\">"
    "Pay</button></form>"
)

pytestmark = pytest.mark.skipif(not URL, reason="ASSISTANT_BROWSER_URL is not set")


@pytest.fixture
def local_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """Lets this test's own data page through, since the owner's sites do not include it."""

    async def allow(url: str, sites: object, navigation: bool) -> bool:
        return True

    monkeypatch.setattr(driver_module, "_may_load", allow)


async def test_a_real_chrome_is_read_filled_clicked_and_left_blank(local_pages: None) -> None:
    driver = PlaywrightDriver(URL)
    assert await driver.running()
    page = await driver.open(PAGE, SITES)
    assert page.title == "Parcel"
    assert "Status: sent" in page.text
    query = next(control for control in page.controls if control.name == "Query")
    assert query.kind == "field"
    password = next(
        control for control in page.controls if control.kind == "field" and control.masked
    )
    assert password.value is None
    amount = next(control for control in page.controls if control.name == "Amount")
    assert amount.value == "12.50"
    box = next(control for control in page.controls if control.checked is not None)
    assert box.checked is True
    pay = next(control for control in page.controls if control.kind == "button")
    assert "Amount due: 12.50" in pay.near
    await driver.fill(query.ref, "parcel 42", "field", SITES)
    again = await driver.read(SITES)
    filled = next(control for control in again.controls if control.ref == query.ref)
    assert filled.value == "parcel 42"
    after = await driver.click(pay.ref, SITES)
    assert "Status: paid" in after.text
    await driver.blank()
