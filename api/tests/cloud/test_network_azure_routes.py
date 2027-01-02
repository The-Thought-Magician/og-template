"""What the Azure part gives the proxy, the claim of the Azure calls, and the refusal shapes. The
backend addresses follow push's rule, checked without a lookup. No Azure account is called."""

import pytest

from app.cloud.call import Refused
from app.cloud.network import authority, azure, azure_routes, proxy
from app.cloud.network.settings_amazon import network_settings

from .conftest import SECRET
from .network_azure_support import reset_settings  # noqa: F401 (the fixture is used by name)


@pytest.fixture(autouse=True)
def local_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Push's local rule is off here, so the address rule is the public one."""
    monkeypatch.setenv("CLOUD_PUSH_LOCAL", "false")


def test_a_public_https_backend_passes() -> None:
    azure_routes.check_backend("https://backend.example.com/pets", False)


@pytest.mark.parametrize(
    "url",
    [
        "http://backend.example.com",
        "https://user:pass@backend.example.com",
        "https://10.0.0.5/x",
        "https://127.0.0.1:8080/x",
        "https:///nohost",
        "https://backend.example.com:99999",
    ],
)
def test_a_backend_that_push_would_refuse_is_refused(url: str) -> None:
    with pytest.raises(Refused) as refused:
        azure_routes.check_backend(url, False)
    assert refused.value.code == "InvalidRequestContent"


def test_a_private_backend_passes_only_with_the_local_rule() -> None:
    azure_routes.check_backend("http://10.0.0.5:8080", True)
    with pytest.raises(Refused):
        azure_routes.check_backend("http://10.0.0.5:8080", False)


def test_the_listener_key_is_the_host_and_the_proxy_port() -> None:
    port = network_settings().network_proxy_port
    assert azure_routes.listener_key("Web.Example.COM") == f"web.example.com:{port}"


def test_a_routing_rule_becomes_a_listener_rule_with_its_pool() -> None:
    props = {
        "httpListeners": [
            {"name": "Listen", "properties": {"hostName": "Web.example.com"}},
        ],
        "backendAddressPools": [
            {
                "name": "pool",
                "properties": {
                    "backendAddresses": [
                        {"fqdn": "a.example.com"},
                        {"ipAddress": "10.0.0.2"},
                        {},
                    ]
                },
            }
        ],
        "backendHttpSettingsCollection": [{"name": "http", "properties": {"port": 9000}}],
        "requestRoutingRules": [
            {
                "name": "rule",
                "properties": {
                    "httpListener": {"id": "/x/httpListeners/listen"},
                    "backendAddressPool": {"id": "/x/backendAddressPools/POOL"},
                    "backendHttpSettings": {"id": "/x/backendHttpSettingsCollection/http"},
                },
            }
        ],
    }
    ((host, rule),) = azure_routes._gateway_rules(props)
    assert host == "Web.example.com"
    assert isinstance(rule.action, proxy.Forward)
    assert rule.action.targets == ("http://a.example.com:9000", "http://10.0.0.2:9000")


def test_a_rule_with_a_missing_part_is_skipped() -> None:
    props = {
        "requestRoutingRules": [
            {"name": "rule", "properties": {"httpListener": {"id": "/x/httpListeners/none"}}}
        ],
        "httpListeners": [],
        "backendAddressPools": [],
        "backendHttpSettingsCollection": [],
    }
    assert azure_routes._gateway_rules(props) == []
    assert azure_routes._gateway_rules({"requestRoutingRules": "not a list"}) == []


def test_the_reference_and_the_items_are_read_loosely() -> None:
    assert azure_routes._ref({"id": "/a/b/Name/"}) == "name"
    assert azure_routes._ref("plain") == "plain"
    assert azure_routes._ref(None) == ""
    assert azure_routes._items("x") == []
    assert azure_routes._body({"name": "x"}) == {"name": "x"}
    assert azure_routes._targets({"properties": {}}, {"port": 81}) == ()


def test_the_claim_takes_the_arm_roots_only() -> None:
    assert azure.matches("/subscriptions/x/providers/Microsoft.Network/dnszones", "", {})
    assert azure.matches("/providers/Microsoft.CertificateRegistration/operations", "", {})
    assert not azure.matches("/secrets/x", "", {})
    assert not azure.matches("/v1/projects/p", "", {})


def test_the_refusal_shapes_are_the_same_as_the_arm_error() -> None:
    response = azure.render(azure.INTERNAL, "rid")
    assert response.status_code == 500
    assert b"InternalServerError" in response.body
    assert azure.STORE.status == 400


def test_a_use_of_the_authority_secret_is_kept() -> None:
    authority.use_secret(SECRET)
    assert authority._secret == SECRET


class _Session:
    """A session that has no root yet, so the authority would make one if it got that far."""

    async def get(self, *args: object) -> None:
        return None


async def test_the_authority_refuses_no_names_or_a_bad_lifetime() -> None:
    session = _Session()
    with pytest.raises(ValueError):
        await authority.issue(session, [], 1)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        await authority.issue(session, ["a.example.com"], 0)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        await authority.issue(session, ["a.example.com"], 398)  # type: ignore[arg-type]


def test_the_azure_part_never_calls_the_proxy_apply() -> None:
    assert not hasattr(azure_routes, "apply")
