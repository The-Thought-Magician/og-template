"""The app store's catalogue: open source apps, read from catalogue.json beside this file.

Each row's licence and source address were read from the project's own data file for that app
(data/software/<slug>.yml in the awesome-selfhosted-data project). A row with any other licence
is refused when the file is read, so that a closed app can never be listed.
"""

import json
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

FILE = Path(__file__).with_name("catalogue.json")
ROW_KEYS = {"slug", "name", "group", "licence", "source", "what"}
# "why" is one plain sentence, given only for an app with no recipe. See recipes.py.
OPTIONAL_KEYS = {"why"}
SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]{0,60}$")
LIMIT_MAX = 100

# The eight groups. Each holds the open source apps that replace one group of the picks.
GROUPS = (
    "customers_support",
    "billing_accounts",
    "shops_websites",
    "marketing_analytics",
    "automation_ai",
    "files_forms_signing",
    "chat_meetings",
    "projects_docs_tables",
)

# Licences approved by the Open Source Initiative, in the names the project's data uses.
OPEN_LICENCES = frozenset(
    {
        "0BSD",
        "AGPL-3.0",
        "Apache-2.0",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "EPL-2.0",
        "EUPL-1.2",
        "GPL-2.0",
        "GPL-3.0",
        "ISC",
        "LGPL-2.1",
        "LGPL-3.0",
        "MIT",
        "MPL-2.0",
        "Unlicense",
    }
)


@dataclass(frozen=True)
class App:
    slug: str
    name: str
    group: str
    licences: tuple[str, ...]
    source: str
    what: str
    why: str = ""

    @property
    def licence(self) -> str:
        return ", ".join(self.licences)


def _app(row: dict[str, str]) -> App:
    extra = set(row) - ROW_KEYS - OPTIONAL_KEYS
    if extra or not ROW_KEYS <= set(row):
        raise ValueError(f"Catalogue row {row.get('slug')!r} does not have the right keys.")
    slug, group = row["slug"], row["group"]
    if not SLUG.match(slug):
        raise ValueError(f"Catalogue slug {slug!r} is not allowed.")
    if group not in GROUPS:
        raise ValueError(f"{slug} is in no group of the store.")
    licences = tuple(part.strip() for part in row["licence"].split(";"))
    if not all(licence in OPEN_LICENCES for licence in licences):
        raise ValueError(f"{slug} does not have an open licence, so it cannot be listed.")
    if not row["source"].startswith("https://"):
        raise ValueError(f"The source address of {slug} must be https.")
    if not (0 < len(row["name"]) <= 80 and 0 < len(row["what"]) <= 120):
        raise ValueError(f"The name or description of {slug} is empty or too long.")
    why = row.get("why", "")
    if why and not (len(why) <= 200 and why.endswith(".") and not set(why) & set("{}\n")):
        raise ValueError(f"The reason for {slug} is not one plain sentence.")
    return App(slug, row["name"], group, licences, row["source"], row["what"], why)


@cache
def apps() -> tuple[App, ...]:
    rows = json.loads(FILE.read_text(encoding="utf-8"))
    listed = tuple(sorted((_app(row) for row in rows), key=lambda app: app.slug))
    if len({app.slug for app in listed}) != len(listed):
        raise ValueError("Two catalogue rows have the same slug.")
    return listed


@cache
def _by_slug() -> dict[str, App]:
    return {app.slug: app for app in apps()}


def find(slug: str) -> App | None:
    return _by_slug().get(slug)


def listing(
    group: str | None, query: str | None, after: str | None, limit: int
) -> tuple[list[App], str | None]:
    """One page in slug order. `after` is the slug the last page ended on."""
    if group is not None and group not in GROUPS:
        raise ValueError("That group is not in the store.")
    limit = min(max(limit, 1), LIMIT_MAX)
    needle = (query or "").strip().casefold()
    found: list[App] = []
    for app in apps():
        if after is not None and app.slug <= after:
            continue
        if group is not None and app.group != group:
            continue
        if needle and needle not in f"{app.name} {app.what}".casefold():
            continue
        found.append(app)
        if len(found) > limit:
            break
    page = found[:limit]
    more = len(found) > limit
    return page, (page[-1].slug if more and page else None)
