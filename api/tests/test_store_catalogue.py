"""The catalogue: every row is an open licence, an https source and one of the eight groups."""

import pytest

from app.store import catalogue
from app.store.catalogue import GROUPS, OPEN_LICENCES, _app, apps, find, listing


def row(**changes: str) -> dict[str, str]:
    base = {
        "slug": "demo-app",
        "name": "Demo",
        "group": "chat_meetings",
        "licence": "MIT",
        "source": "https://github.com/example/demo",
        "what": "A demo app.",
    }
    return base | changes


def test_the_catalogue_lists_at_least_a_hundred_apps() -> None:
    assert len(apps()) >= 100


def test_every_group_has_apps() -> None:
    counts = {group: sum(1 for app in apps() if app.group == group) for group in GROUPS}
    assert len(GROUPS) == 8
    assert all(count > 0 for count in counts.values()), counts


def test_every_listed_licence_is_open_and_every_source_is_https() -> None:
    for app in apps():
        assert all(licence in OPEN_LICENCES for licence in app.licences), app.slug
        assert app.source.startswith("https://"), app.slug


def test_slugs_are_unique_and_sorted() -> None:
    slugs = [app.slug for app in apps()]
    assert slugs == sorted(slugs)
    assert len(set(slugs)) == len(slugs)


def test_find_returns_the_app_or_nothing() -> None:
    app = find("listmonk")
    assert app is not None and app.group == "marketing_analytics"
    assert find("no-such-app") is None


def test_a_row_with_every_licence_open_is_accepted() -> None:
    app = _app(row(licence="AGPL-3.0;MIT"))
    assert app.licences == ("AGPL-3.0", "MIT")
    assert app.licence == "AGPL-3.0, MIT"


@pytest.mark.parametrize("licence", ["Proprietary", "MIT;Commercial", "BUSL-1.1", ""])
def test_a_closed_licence_is_refused(licence: str) -> None:
    with pytest.raises(ValueError, match="open licence"):
        _app(row(licence=licence))


def test_a_group_outside_the_eight_is_refused() -> None:
    with pytest.raises(ValueError, match="no group"):
        _app(row(group="other"))


def test_a_row_with_extra_or_missing_keys_is_refused() -> None:
    with pytest.raises(ValueError, match="right keys"):
        _app(row() | {"extra": "x"})
    missing = row()
    del missing["what"]
    with pytest.raises(ValueError, match="right keys"):
        _app(missing)


@pytest.mark.parametrize("slug", ["Demo", "-demo", "a/b", "a b", ""])
def test_a_bad_slug_is_refused(slug: str) -> None:
    with pytest.raises(ValueError, match="slug"):
        _app(row(slug=slug))


def test_a_plain_http_source_is_refused() -> None:
    with pytest.raises(ValueError, match="https"):
        _app(row(source="http://example.com/demo"))


def test_an_empty_or_long_description_is_refused() -> None:
    with pytest.raises(ValueError, match="too long"):
        _app(row(what="x" * 121))
    with pytest.raises(ValueError, match="too long"):
        _app(row(name=""))


def test_a_listing_pages_through_every_app_in_slug_order() -> None:
    seen: list[str] = []
    after = None
    while True:
        page, after = listing(None, None, after, 7)
        assert len(page) <= 7
        seen.extend(app.slug for app in page)
        if after is None:
            break
    assert seen == [app.slug for app in apps()]


def test_a_listing_filters_by_group_and_by_words() -> None:
    page, _ = listing("customers_support", None, None, 100)
    assert page and all(app.group == "customers_support" for app in page)
    found, _ = listing(None, "ERROR tracking", None, 100)
    assert any(app.slug == "glitchtip" for app in found)


def test_a_listing_with_an_unknown_group_is_refused() -> None:
    with pytest.raises(ValueError, match="not in the store"):
        listing("other", None, None, 10)


def test_the_limit_is_kept_between_one_and_one_hundred() -> None:
    page, _ = listing(None, None, None, 0)
    assert len(page) == 1
    big, _ = listing(None, None, None, 10_000)
    assert len(big) == min(100, len(apps()))


def test_the_catalogue_file_is_the_one_beside_the_module() -> None:
    assert catalogue.FILE.name == "catalogue.json"
    assert catalogue.FILE.parent.name == "store"
