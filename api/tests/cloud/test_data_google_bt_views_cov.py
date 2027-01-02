"""Bigtable's authorized views and schema bundles through the HTTP door, on Postgres: a view's
subset is checked before it is kept, a family with no qualifiers shows all of its qualifiers, an
update with a stale etag is refused, deletion protection holds a view, and a bundle needs valid
descriptors and a valid ID. The update mask is read in its three forms."""

from app.cloud.data import google_bt_views as views

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_bigtable_more import BASE, TABLE, b64, make_world, values_of

VIEWS = f"{BASE}/{TABLE}/authorizedViews"
BUNDLES = f"{BASE}/{TABLE}/schemaBundles"


async def add_second_qualifier(google: Google) -> None:
    await google.ok(
        "POST",
        f"{BASE}/{TABLE}:mutateRow",
        {
            "rowKey": b64("r1"),
            "mutations": [
                {
                    "setCell": {
                        "familyName": "cf",
                        "columnQualifier": b64("other"),
                        "timestampMicros": "1000",
                        "value": b64("v2"),
                    }
                }
            ],
        },
    )


async def test_a_view_whose_family_subsets_are_not_a_map_is_refused(google: Google) -> None:
    await make_world(google)
    as_list = {"subsetView": {"familySubsets": ["cf"]}}
    assert (
        await google.refused("POST", VIEWS, as_list, "authorizedViewId=av1") == "INVALID_ARGUMENT"
    )
    as_text = {"subsetView": {"familySubsets": {"cf": "q"}}}
    assert (
        await google.refused("POST", VIEWS, as_text, "authorizedViewId=av1") == "INVALID_ARGUMENT"
    )
    assert await google.refused("GET", f"{VIEWS}/av1") == "NOT_FOUND"


async def test_a_family_with_no_qualifiers_shows_every_qualifier_of_it(google: Google) -> None:
    await make_world(google)
    await add_second_qualifier(google)
    await google.ok(
        "POST", VIEWS, {"subsetView": {"familySubsets": {"cf": {}}}}, "authorizedViewId=all"
    )
    rows = await google.ok("POST", f"{VIEWS}/all:readRows", {"rows": {"rowKeys": [b64("r1")]}})
    assert sorted(values_of(rows)) == sorted([b64("v1"), b64("v2")])


async def test_a_view_ID_must_be_a_valid_name(google: Google) -> None:
    await make_world(google)
    body = {"subsetView": {}}
    assert await google.refused("POST", VIEWS, body, "authorizedViewId=-bad") == "INVALID_ARGUMENT"


async def test_a_view_update_with_a_stale_etag_is_refused(google: Google) -> None:
    await make_world(google)
    await google.ok("POST", VIEWS, {"subsetView": {}}, "authorizedViewId=av2")
    stale = {"etag": "not-the-etag", "subsetView": {"rowPrefixes": [b64("z")]}}
    refused = await google.refused("PATCH", f"{VIEWS}/av2", stale, "updateMask=subsetView")
    assert refused == "ABORTED"


async def test_deletion_protection_holds_a_view_until_it_is_lifted(google: Google) -> None:
    await make_world(google)
    await google.ok("POST", VIEWS, {"subsetView": {}}, "authorizedViewId=av3")
    await google.ok(
        "PATCH", f"{VIEWS}/av3", {"deletionProtection": True}, "updateMask=deletionProtection"
    )
    refused = await google.refused("DELETE", f"{VIEWS}/av3")
    assert refused == "FAILED_PRECONDITION"
    await google.ok(
        "PATCH", f"{VIEWS}/av3", {"deletionProtection": False}, "updateMask=deletionProtection"
    )
    await google.ok("DELETE", f"{VIEWS}/av3")
    assert await google.refused("GET", f"{VIEWS}/av3") == "NOT_FOUND"


async def test_a_bundle_needs_descriptors_that_are_text(google: Google) -> None:
    await make_world(google)
    body = {"protoSchema": {"protoDescriptors": 5}}
    assert await google.refused("POST", BUNDLES, body, "schemaBundleId=sb9") == "INVALID_ARGUMENT"


async def test_a_bundle_ID_must_be_a_valid_name(google: Google) -> None:
    await make_world(google)
    body = {"protoSchema": {"protoDescriptors": b64("x")}}
    assert await google.refused("POST", BUNDLES, body, "schemaBundleId=-bad") == "INVALID_ARGUMENT"


async def test_a_bundle_update_with_a_stale_etag_is_refused(google: Google) -> None:
    await make_world(google)
    body = {"protoSchema": {"protoDescriptors": b64("x")}}
    await google.ok("POST", BUNDLES, body, "schemaBundleId=sb4")
    stale = {"etag": "not-the-etag", "protoSchema": {"protoDescriptors": b64("y")}}
    refused = await google.refused("PATCH", f"{BUNDLES}/sb4", stale, "updateMask=protoSchema")
    assert refused == "ABORTED"
    got = await google.ok("GET", f"{BUNDLES}/sb4")
    assert got["protoSchema"]["protoDescriptors"] == b64("x")


def test_an_update_mask_is_read_as_text_or_as_a_field_mask_or_as_a_list() -> None:
    assert views._paths({"updateMask": "a,b,"}) == ["a", "b"]
    assert views._paths({"updateMask": {"paths": ["c"]}}) == ["c"]
    assert views._paths({"updateMask": {"fieldPaths": ["d"]}}) == ["d"]
    assert views._paths({"updateMask": ["e"]}) == ["e"]
