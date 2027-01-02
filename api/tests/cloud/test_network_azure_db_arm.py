"""Azure's shared calls over the HTTP door, against the database: the api-version, the scope of a
path, the body, the tags, the paging and the routes that are not ours. The zones are the list used
here, because a list is the simplest call that goes through all of these rules."""

from urllib.parse import urlsplit

import httpx
import pytest

from app.cloud.network import azure

from .network_azure_support import (  # noqa: F401 (the fixtures are used by name)
    BASE,
    DNS,
    SUB,
    call,
    creds,
    error_code,
    headers,
    http,
    reset_settings,
    switch,
    zone_path,
)

ZONES = f"{BASE}/Microsoft.Network/dnsZones"
LOCAL = {"location": "local"}
BAD_TAGS = [
    {"a": 1},
    ["a"],
    {str(number): "x" for number in range(51)},
    {"a": "x" * 257},
    {"": "x"},
]


@pytest.fixture
def dns(monkeypatch: pytest.MonkeyPatch) -> None:
    switch(monkeypatch, "NETWORK_DNS_ENABLED")


async def _zones(http: httpx.AsyncClient, headers: dict[str, str], *names: str) -> None:
    for name in names:
        made = await call(http, "PUT", zone_path(name), headers, DNS, body=LOCAL)
        assert made.status_code == 201, made.text


async def test_the_api_version_is_required_and_must_be_one_this_server_speaks(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    missing = await http.get(ZONES, headers=headers)
    assert missing.status_code == 400
    assert error_code(missing) == "MissingApiVersionParameter"
    unknown = await call(http, "GET", ZONES, headers, "2019-01-01")
    assert unknown.status_code == 400
    assert error_code(unknown) == "InvalidApiVersionParameter"


async def test_a_subscription_or_group_name_azure_would_not_take_is_refused(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    bad_sub = await call(
        http, "GET", "/subscriptions/not-a-guid/providers/Microsoft.Network/dnsZones", headers, DNS
    )
    assert bad_sub.status_code == 400
    assert error_code(bad_sub) == "InvalidSubscriptionId"
    bad_group = await call(
        http,
        "GET",
        f"/subscriptions/{SUB}/resourceGroups/rg%20x/providers/Microsoft.Network/dnsZones",
        headers,
        DNS,
    )
    assert bad_group.status_code == 400
    assert error_code(bad_group) == "InvalidResourceGroupName"


async def test_a_body_that_is_not_a_json_object_is_refused(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    for content in ("not json", "[1, 2]"):
        response = await http.request(
            "PUT",
            zone_path("example.com"),
            params={"api-version": DNS},
            headers=headers,
            content=content,
        )
        assert response.status_code == 400, content
        assert error_code(response) == "InvalidRequestContent"


async def test_a_member_the_resource_does_not_take_is_refused_and_a_null_is_dropped(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    refused = await call(
        http,
        "PUT",
        zone_path("example.com"),
        headers,
        DNS,
        body=LOCAL | {"identity": {"type": "SystemAssigned"}},
    )
    assert refused.status_code == 400
    assert error_code(refused) == "NotSupported"
    kept = await call(
        http, "PUT", zone_path("example.com"), headers, DNS, body=LOCAL | {"identity": None}
    )
    assert kept.status_code == 201


async def test_tags_are_text_pairs_up_to_fifty(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    for tags in BAD_TAGS:
        refused = await call(
            http, "PUT", zone_path("example.com"), headers, DNS, body=LOCAL | {"tags": tags}
        )
        assert refused.status_code == 400, tags
        assert error_code(refused) == "InvalidRequestContent"
    fifty = {str(number): "x" for number in range(50)}
    made = await call(
        http, "PUT", zone_path("example.com"), headers, DNS, body=LOCAL | {"tags": fifty}
    )
    assert made.status_code == 201
    assert len(made.json()["tags"]) == 50


async def test_paging_takes_only_plain_numbers_in_range(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zones(http, headers, "a.example.com", "b.example.com")
    cases = [
        {"$top": "0"},
        {"$top": "1001"},
        # Other digits pass str.isdigit but not int(), so they are refused here.
        {"$top": "\u00b2"},
        {"$top": "9" * 20},
        {"$skiptoken": "-1"},
        {"$skiptoken": "x"},
    ]
    for extra in cases:
        response = await call(http, "GET", ZONES, headers, DNS, extra=extra)
        assert response.status_code == 400, extra
        assert error_code(response) == "InvalidRequestContent"


async def test_paging_gives_a_next_link_that_reads_the_next_page(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    await _zones(http, headers, "a.example.com", "b.example.com", "c.example.com")
    first = await call(http, "GET", ZONES, headers, DNS, extra={"$top": "2"})
    assert first.status_code == 200
    assert [item["name"] for item in first.json()["value"]] == ["a.example.com", "b.example.com"]
    parts = urlsplit(first.json()["nextLink"])
    second = await http.get(f"{parts.path}?{parts.query}", headers=headers)
    assert second.status_code == 200
    assert [item["name"] for item in second.json()["value"]] == ["c.example.com"]
    assert "nextLink" not in second.json()


async def test_a_path_with_no_provider_is_not_found(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    no_scope = await http.get(
        "/providers/Microsoft.Network/dnsZones", params={"api-version": DNS}, headers=headers
    )
    assert no_scope.status_code == 404
    assert error_code(no_scope) == "NotFound"


def test_a_path_with_no_provider_or_another_provider_is_not_claimed() -> None:
    """Such a path is another part's call, so this part does not claim it."""
    assert not azure.matches(f"/subscriptions/{SUB}", f"api-version={DNS}", {})
    other = f"/subscriptions/{SUB}/providers/Microsoft.Foo/things"
    assert not azure.matches(other, f"api-version={DNS}", {})


async def test_a_network_type_this_server_does_not_build_is_refused(
    http: httpx.AsyncClient, headers: dict[str, str], dns: None
) -> None:
    refused = await call(
        http,
        "GET",
        f"/subscriptions/{SUB}/providers/Microsoft.Network/loadBalancers",
        headers,
        DNS,
    )
    assert refused.status_code == 400
    assert error_code(refused) == "NotSupported"
