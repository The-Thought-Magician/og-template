"""Bigtable's access policies and hot tablets through the HTTP door, on Postgres: a policy whose
bindings are badly shaped is refused and the stored policy stays as it was, and a name that never
had a policy reads as an empty one."""

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_bigtable_more import BASE, CLUSTER, INSTANCE, TABLE, make_world

READER = {"role": "roles/bigtable.reader", "members": ["user:reader"]}


async def test_a_policy_with_more_than_200_bindings_is_refused_and_the_old_one_kept(
    google: Google,
) -> None:
    await make_world(google)
    await google.ok("POST", f"{BASE}/{INSTANCE}:setIamPolicy", {"policy": {"bindings": [READER]}})
    too_many = {"bindings": [READER] * 201}
    refused = await google.refused("POST", f"{BASE}/{INSTANCE}:setIamPolicy", {"policy": too_many})
    assert refused == "INVALID_ARGUMENT"
    kept = await google.ok("POST", f"{BASE}/{INSTANCE}:getIamPolicy", {})
    assert [b["role"] for b in kept["bindings"]] == ["roles/bigtable.reader"]


async def test_bindings_that_are_not_a_list_are_refused(google: Google) -> None:
    await make_world(google)
    body = {"policy": {"bindings": "roles/bigtable.reader"}}
    assert await google.refused("POST", f"{BASE}/{TABLE}:setIamPolicy", body) == "INVALID_ARGUMENT"


async def test_a_policy_that_is_not_an_object_is_refused(google: Google) -> None:
    await make_world(google)
    body = {"policy": "roles/bigtable.reader"}
    assert await google.refused("POST", f"{BASE}/{TABLE}:setIamPolicy", body) == "INVALID_ARGUMENT"


async def test_a_binding_whose_members_are_not_names_is_refused(google: Google) -> None:
    await make_world(google)
    numbers = {"role": "roles/bigtable.reader", "members": [1]}
    text = {"role": "roles/bigtable.reader", "members": "user:reader"}
    for binding in (numbers, text):
        body = {"policy": {"bindings": [binding]}}
        refused = await google.refused("POST", f"{BASE}/{TABLE}:setIamPolicy", body)
        assert refused == "INVALID_ARGUMENT"
    assert await google.ok("POST", f"{BASE}/{TABLE}:getIamPolicy", {}) == {
        "etag": "",
        "bindings": [],
    }


async def test_a_name_that_never_had_a_policy_reads_as_an_empty_policy(google: Google) -> None:
    await make_world(google)
    for name in (INSTANCE, TABLE):
        answer = await google.ok("POST", f"{BASE}/{name}:getIamPolicy", {})
        assert answer == {"etag": "", "bindings": []}


async def test_hot_tablets_of_a_cluster_are_an_empty_report(google: Google) -> None:
    await make_world(google)
    answer = await google.ok("GET", f"{BASE}/{CLUSTER}/hotTablets")
    assert answer == {"hotTablets": [], "nextPageToken": ""}
