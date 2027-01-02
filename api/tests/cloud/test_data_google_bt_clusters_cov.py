"""Bigtable's clusters through the HTTP door, for the checks the other tests do not reach:
autoscaling is not built, a cluster needs nodes, a known scaling factor and storage type, and a
location; an encryption config is kept and shown; a full update of a cluster changes its nodes
only; a partial update refuses a node count below one and a field it does not build; an app
profile update with no mask changes what the body names."""

import httpx

from .data_google_support import Google, google, google_on, limited_google  # noqa: F401
from .test_data_google_bigtable_more import BASE, CLUSTER, INSTANCE, make_instance

KMS = "projects/p/locations/us-central1/keyRings/r/cryptoKeys/k"


async def add_cluster(google: Google, spec: dict, cluster_id: str = "cluster-x") -> httpx.Response:
    return await google.send("POST", f"{BASE}/{INSTANCE}/clusters", spec, f"clusterId={cluster_id}")


async def test_an_autoscaling_cluster_is_not_built(google: Google) -> None:
    await make_instance(google)
    response = await add_cluster(
        google,
        {"location": "us-central1-b", "clusterConfig": {"clusterAutoscalingConfig": {}}},
    )
    assert response.status_code == 501, response.text


async def test_a_cluster_needs_at_least_one_serve_node(google: Google) -> None:
    await make_instance(google)
    response = await add_cluster(google, {"location": "us-central1-b", "serveNodes": 0})
    assert response.status_code == 400, response.text


async def test_a_cluster_scaling_factor_and_storage_are_known(google: Google) -> None:
    await make_instance(google)
    factor = {"location": "us-central1-b", "serveNodes": 1, "nodeScalingFactor": "3X"}
    assert (await add_cluster(google, factor)).status_code == 400
    storage = {"location": "us-central1-b", "serveNodes": 1, "defaultStorageType": "TAPE"}
    assert (await add_cluster(google, storage)).status_code == 400


async def test_a_cluster_needs_a_location(google: Google) -> None:
    await make_instance(google)
    response = await add_cluster(google, {"serveNodes": 1})
    assert response.status_code == 400, response.text


async def test_a_cluster_keeps_and_shows_its_encryption_config(google: Google) -> None:
    await make_instance(google)
    await add_cluster(
        google,
        {
            "location": "us-central1-b",
            "serveNodes": 1,
            "encryptionConfig": {"kmsKeyName": KMS},
        },
    )
    cluster = await google.ok("GET", f"{BASE}/{INSTANCE}/clusters/cluster-x")
    assert cluster["encryptionConfig"] == {"kmsKeyName": KMS}


async def test_a_full_update_changes_only_the_serve_nodes(google: Google) -> None:
    await make_instance(google)
    body = {"location": "us-central1-a", "serveNodes": 4}
    await google.ok("PUT", f"{BASE}/{CLUSTER}", body)
    assert (await google.ok("GET", f"{BASE}/{CLUSTER}"))["serveNodes"] == 4


async def test_a_full_update_cannot_move_a_cluster(google: Google) -> None:
    await make_instance(google)
    body = {"location": "europe-west1-b", "serveNodes": 1}
    assert await google.refused("PUT", f"{BASE}/{CLUSTER}", body) == "INVALID_ARGUMENT"


async def test_a_partial_update_refuses_fewer_than_one_serve_node(google: Google) -> None:
    await make_instance(google)
    refused = await google.refused(
        "PATCH", f"{BASE}/{CLUSTER}", {"serveNodes": 0}, "updateMask=serveNodes"
    )
    assert refused == "INVALID_ARGUMENT"


async def test_a_partial_update_of_an_unbuilt_field_is_refused(google: Google) -> None:
    await make_instance(google)
    refused = await google.refused(
        "PATCH",
        f"{BASE}/{CLUSTER}",
        {"nodeScalingFactor": "NODE_SCALING_FACTOR_2X"},
        "updateMask=nodeScalingFactor",
    )
    assert refused == "UNIMPLEMENTED"


async def test_an_app_profile_update_without_a_mask_takes_the_body(google: Google) -> None:
    await make_instance(google)
    await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/appProfiles",
        {"description": "d", "singleClusterRouting": {"clusterId": "cluster-1"}},
        "appProfileId=ap2",
    )
    profile = f"{INSTANCE}/appProfiles/ap2"
    await google.ok("PATCH", f"{BASE}/{profile}", {"description": "changed"})
    assert (await google.ok("GET", f"{BASE}/{profile}"))["description"] == "changed"


async def test_an_app_profile_update_with_a_mask_changes_only_the_named_fields(
    google: Google,
) -> None:
    await make_instance(google)
    await google.ok(
        "POST",
        f"{BASE}/{INSTANCE}/appProfiles",
        {"description": "first", "singleClusterRouting": {"clusterId": "cluster-1"}},
        "appProfileId=ap3",
    )
    profile = f"{INSTANCE}/appProfiles/ap3"
    body = {"description": "ignored", "priority": "PRIORITY_HIGH"}
    await google.ok("PATCH", f"{BASE}/{profile}", body, "updateMask=priority")
    shown = await google.ok("GET", f"{BASE}/{profile}")
    assert shown["description"] == "first"
    assert shown["priority"] == "PRIORITY_HIGH"
