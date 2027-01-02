"""The routes of the container and machine calls: which path is which resource, and the gates in
front of them."""

import pytest

from app.cloud.call import Refused
from app.cloud.compute import azure_containers_route as route
from app.cloud.compute.settings_azure_containers import AzureContainersSettings

SUB = "0f6c1b2a-3d4e-4f50-8a6b-7c8d9e0f1a2b"
BASE = f"/subscriptions/{SUB}/resourceGroups/rg"


def test_parse_a_container_app() -> None:
    found = route.parse(f"{BASE}/providers/Microsoft.App/containerApps/web")
    assert found is not None
    assert (found.provider, found.group, found.kind, found.name, found.action) == (
        "Microsoft.App",
        "rg",
        "containerApps",
        "web",
        None,
    )


def test_parse_an_action_and_its_extra_segments() -> None:
    found = route.parse(
        f"{BASE}/providers/Microsoft.ContainerInstance/containerGroups/g1/containers/app/logs"
    )
    assert found is not None
    assert found.action == "containers"
    assert found.extra == ("app", "logs")


def test_parse_machines_by_location() -> None:
    found = route.parse(
        f"/subscriptions/{SUB}/providers/Microsoft.Compute/locations/westeurope/virtualMachines"
    )
    assert found is not None
    assert found.location == "westeurope"
    assert found.kind == "virtualMachines"


def test_parse_refuses_other_shapes() -> None:
    assert route.parse(f"/subscriptions/{SUB}") is None
    assert route.parse("/other/thing/here/now") is None
    assert route.parse(f"{BASE}/providers/Microsoft.Network/virtualNetworks/x") is None
    assert route.parse(f"{BASE}/providers/Microsoft.App") is None


def test_matches_claims_only_the_kinds_of_this_part() -> None:
    assert route.matches(f"{BASE}/providers/Microsoft.App/containerApps/web", "", {})
    assert route.matches(f"{BASE}/providers/Microsoft.ContainerInstance/containerGroups/g", "", {})
    assert route.matches(f"{BASE}/providers/Microsoft.Compute/virtualMachines/v", "", {})
    assert not route.matches(f"{BASE}/providers/Microsoft.Compute/disks/d", "", {})
    assert not route.matches(f"{BASE}/providers/Microsoft.Web/sites/s", "", {})


def test_api_version_must_be_the_one_checked() -> None:
    route.api_version_ok("Microsoft.App", "2026-07-01")
    with pytest.raises(Refused) as caught:
        route.api_version_ok("Microsoft.App", "2024-01-01")
    assert caught.value.code == "InvalidApiVersionParameter"
    with pytest.raises(Refused):
        route.api_version_ok("Microsoft.Compute", None)


def test_the_container_groups_take_the_version_the_current_client_sends() -> None:
    """The current official management client sends 2026-07-01 for container groups, so that
    version is answered too, with the same shapes."""
    route.api_version_ok("Microsoft.ContainerInstance", "2026-07-01")
    with pytest.raises(Refused) as caught:
        route.api_version_ok("Microsoft.ContainerInstance", "2024-01-01")
    assert caught.value.code == "InvalidApiVersionParameter"


def test_the_virtual_machines_take_the_version_the_official_compute_client_sends() -> None:
    """The official compute client 39.1.0 sends 2026-04-01 for virtual machines."""
    route.api_version_ok("Microsoft.Compute", "2024-07-01")
    route.api_version_ok("Microsoft.Compute", "2026-04-01")
    with pytest.raises(Refused) as caught:
        route.api_version_ok("Microsoft.Compute", "2025-04-01")
    assert caught.value.code == "InvalidApiVersionParameter"


def test_tail_is_a_whole_number() -> None:
    assert route._tail({}) == 200
    assert route._tail({"tail": ["15"]}) == 15
    with pytest.raises(Refused):
        route._tail({"tail": ["many"]})


def test_the_switch_refuses_when_off(monkeypatch: pytest.MonkeyPatch) -> None:
    off = AzureContainersSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    monkeypatch.setattr(route, "azure_containers_settings", lambda: off)
    apps = route.Route("Microsoft.App", SUB, "rg", "containerApps", None, None, None, ())
    with pytest.raises(Refused) as caught:
        route._switch(apps)
    assert caught.value.code == "ServiceUnavailable"
    machines = route.Route("Microsoft.Compute", SUB, "rg", "virtualMachines", None, None, None, ())
    with pytest.raises(Refused) as caught_vm:
        route._switch(machines)
    assert "CLOUD_AZURE_VMS" in caught_vm.value.message


def test_the_switch_lets_through_when_on(monkeypatch: pytest.MonkeyPatch) -> None:
    on = AzureContainersSettings(_env_file=None, cloud_azure_containers=True, cloud_azure_vms=True)  # pyright: ignore[reportCallIssue]
    monkeypatch.setattr(route, "azure_containers_settings", lambda: on)
    route._switch(route.Route("Microsoft.App", SUB, "rg", "containerApps", None, None, None, ()))
    route._switch(
        route.Route("Microsoft.Compute", SUB, "rg", "virtualMachines", None, None, None, ())
    )


def test_unbuilt_calls_are_refused_with_the_cloud_code_and_a_sentence() -> None:
    refusal = route._refuse_not_built("The getAuthtoken call of an app")
    assert refusal.code == "NotSupported"
    assert refusal.message.startswith(
        "The getAuthtoken call of an app is not built on this machine"
    )


def test_replies_without_a_body_are_empty_and_others_are_json() -> None:
    empty = route._response(route.Reply(204, None), "req-1")
    assert empty.status_code == 204
    body = route._response(route.Reply(200, {"value": []}), "req-2")
    assert body.status_code == 200
    assert body.headers["x-ms-request-id"] == "req-2"
