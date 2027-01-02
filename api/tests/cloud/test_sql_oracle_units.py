"""Checks of Oracle's SQL part that need no database and no container: parsing, routing, JSON,
names."""

from datetime import UTC, datetime
from typing import Any, cast

import pytest

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.containers.spec import ContainerSpec
from app.cloud.sql import oracle, oracle_engine, oracle_render
from app.cloud.sql import oracle_shape as shape
from app.cloud.sql.settings_oracle import OracleSqlSettings
from app.cloud.sql.tables_oracle import (
    OracleSqlInstance,
    SqlCacheUser,
    SqlConfigSet,
    SqlWorkRequest,
)

WHEN = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
COMP = "ocid1.compartment.oc1..c"


def test_ocid_round_trip_and_foreign_text() -> None:
    value = shape.ocid("autonomous", 255)
    assert value == "ocid1.autonomousdatabase.oc1..ff"
    assert shape.row_number("autonomous", value) == 255
    with pytest.raises(Refused) as missing:
        shape.row_number("cluster", value)
    assert missing.value.code == "NotAuthorizedOrNotFound"
    with pytest.raises(Refused):
        shape.row_number("autonomous", "ocid1.autonomousdatabase.oc1..xyz")


def test_body_and_field_checks() -> None:
    assert shape.body_of(b"") == {}
    for raw in (b"[]", b"{not json"):
        with pytest.raises(Refused):
            shape.body_of(raw)
    with pytest.raises(Refused):
        shape.text({"a": " "}, "a")
    with pytest.raises(Refused):
        shape.text({}, "a", required=True)
    with pytest.raises(Refused):
        shape.text({"a": "x\x00y"}, "a")
    with pytest.raises(Refused):
        shape.integer({"a": True}, "a", 1, 5)
    assert shape.integer({"a": 3}, "a", 1, 5) == 3
    with pytest.raises(Refused):
        shape.flag({"a": "yes"}, "a")
    with pytest.raises(Refused):
        shape.pick("x", ("a", "b"), "k")
    with pytest.raises(Refused):
        shape.tags({"t": [1]}, "t")
    with pytest.raises(Refused):
        shape.hashes({"h": ["ABC"]}, "h")


def test_limit_and_page_digest() -> None:
    assert shape.limit_of({}) == shape.LIMIT_DEFAULT
    with pytest.raises(Refused):
        shape.limit_of({"limit": "0"})
    digest = shape.page_digest({"compartmentId": COMP, "page": "x", "limit": "5"})
    assert digest == shape.page_digest({"compartmentId": COMP})


def test_acl_and_password_rules() -> None:
    assert shape.acl_ok("on ~* &* +@all -@dangerous") == "on ~* &* +@all -@dangerous"
    for bad in ("on >secret", "+get #abc", "(on)"):
        with pytest.raises(Refused):
            shape.acl_ok(bad)
    assert shape.password_ok("Passw0rd-Long", "appdb") == "Passw0rd-Long"
    for bad in ("short1A", "alllowercase1", "NOUPPERCASE1", "Admin-Passw0rd", "Appdb-Passw0rd1"):
        with pytest.raises(Refused):
            shape.password_ok(bad, "appdb")


def test_parameters_and_config_items() -> None:
    assert shape.parameter_ok("timeout", "30") == "30"
    assert shape.parameter_ok("maxmemory-policy", "allkeys-lru") == "allkeys-lru"
    for key, value in (("timeout", 90000), ("maxmemory-policy", "bogus"), ("save", "1")):
        with pytest.raises(Refused):
            shape.parameter_ok(key, value)
    items = {"configurationDetails": {"items": [{"configKey": "maxclients", "configValue": 100}]}}
    assert shape.config_items(items) == {"maxclients": "100"}
    assert shape.config_items({}) == {}
    with pytest.raises(Refused):
        shape.config_items({"configurationDetails": {"items": [{"configValue": "1"}]}})


def test_engine_version_and_unbuilt_lists() -> None:
    assert shape.engine_version({"softwareVersion": "VALKEY_8_1"}, required=True) == "VALKEY_8_1"
    with pytest.raises(Refused) as redis:
        shape.engine_version({"softwareVersion": "REDIS_7_0"}, required=True)
    assert redis.value.status == 501
    with pytest.raises(Refused):
        shape.refuse_listed({"dbVersion": "19c"}, {"dbVersion": "Oracle only."})
    shape.refuse_listed({"other": 1}, {"dbVersion": "Oracle only."})


def test_timestamp_form() -> None:
    assert shape.timestamp(WHEN) == "2027-01-01T12:00:00.000Z"
    assert shape.timestamp(None) is None


def test_routing_splits_and_matches() -> None:
    assert oracle._split("/20160918/autonomousDatabases/x") == (
        "/20160918",
        "/autonomousDatabases/x",
    )
    assert oracle.matches("/20220315/redisClusters", "", {})
    assert not oracle.matches("/20180608/secrets", "", {})
    handler, args = oracle._match("/20220315", "GET", "/redisClusters/abc%2Fdef")
    assert args == ("abc/def",)
    with pytest.raises(Refused) as wrong:
        oracle._match("/20220315", "PATCH", "/redisClusters/x")
    assert wrong.value.status == 405
    with pytest.raises(Refused) as unknown:
        oracle._match("/20220315", "GET", "/nothing")
    assert unknown.value.status == 404


async def test_refused_route_answers_501() -> None:
    handler, args = oracle._match("/20160918", "GET", "/autonomousDatabases/x/wallet")
    assert args == ("x",)
    with pytest.raises(Refused) as refused:
        await handler(cast(Call, None), cast(Caller, None), *args)
    assert refused.value.code == "MethodNotImplemented"
    assert "Wallets" in refused.value.message


def test_render_error_shape() -> None:
    response = oracle.render(Refused("NotAuthorizedOrNotFound", "Gone.", 404), "rid")
    assert response.status_code == 404
    assert response.headers["opc-request-id"] == "rid"


def _database(**extra: Any) -> OracleSqlInstance:
    settings = {
        "db_name": "appdb",
        "workload": "OLTP",
        "cpus": 1,
        "compute_model": "ECPU",
        "storage_gb": 10,
        "freeform_tags": {},
        "defined_tags": {},
    }
    return OracleSqlInstance(
        id=3,
        kind="autonomous",
        scope=COMP,
        name="app-db",
        state="AVAILABLE",
        settings=settings | extra.pop("settings", {}),
        host_port=20001,
        created_at=WHEN,
        updated_at=WHEN,
        **extra,
    )


def test_database_json_and_connection_string() -> None:
    body = oracle_render.database(_database())
    assert body["id"] == shape.ocid("autonomous", 3)
    assert body["dataStorageSizeInTBs"] == pytest.approx(10 / 1024)
    assert body["connectionStrings"]["high"] == "postgresql://admin@127.0.0.1:20001/appdb"
    assert "adminPassword" not in body


def test_cluster_user_config_and_defaults_json() -> None:
    cluster = OracleSqlInstance(
        id=4,
        kind="cluster",
        scope=COMP,
        name="c",
        state="ACTIVE",
        host_port=20002,
        container="cid-4",
        settings={
            "software_version": "VALKEY_8_1",
            "cluster_mode": "NONSHARDED",
            "memory_gb": 1,
            "config_set": None,
            "attached": [],
        },
        created_at=WHEN,
        updated_at=WHEN,
    )
    assert oracle_render.cluster(cluster)["endpointPort"] == 20002
    assert oracle_render.nodes(cluster)["items"][0]["privateEndpointIpAddress"] == "127.0.0.1"
    user = SqlCacheUser(
        id=5,
        scope=COMP,
        name="u",
        state="ACTIVE",
        created_at=WHEN,
        updated_at=WHEN,
        settings={
            "description": None,
            "hashes": ["ab" * 32],
            "acl": "on ~*",
            "status": "ON",
            "freeform_tags": {},
            "defined_tags": {},
        },
    )
    rendered = oracle_render.user(user)
    assert rendered["authenticationMode"] == {"authenticationType": "PASSWORD"}
    assert "hashes" not in str(rendered)
    config = SqlConfigSet(
        id=6,
        scope=COMP,
        name="cfg",
        state="ACTIVE",
        created_at=WHEN,
        updated_at=WHEN,
        settings={
            "software_version": "VALKEY_9_2",
            "parameters": {"timeout": "5"},
            "description": None,
            "freeform_tags": {},
            "defined_tags": {},
        },
    )
    assert oracle_render.config_set(config)["defaultConfigSetId"].endswith(f"{3:x}")
    defaults = oracle_render.default_set(0)
    assert defaults["softwareVersion"] == "VALKEY_7_2"
    assert len(defaults["defaultConfigurationDetails"]["items"]) == len(shape.PARAMETER_DEFAULTS)


def test_work_request_json_action() -> None:
    row = SqlWorkRequest(
        id=7,
        scope=COMP,
        operation="DELETE_AUTONOMOUS_DATABASE",
        resource=shape.ocid("autonomous", 3),
        status="SUCCEEDED",
        created_at=WHEN,
    )
    body = oracle_render.work(row)
    assert body["resources"][0] == {
        "entityType": "autonomousDatabase",
        "identifier": shape.ocid("autonomous", 3),
        "actionType": "DELETED",
    }


def test_engine_names_and_specs() -> None:
    row = OracleSqlInstance(
        id=9,
        kind="autonomous",
        scope=COMP,
        name="x",
        state="ACTIVE",
        host_port=20005,
        settings={"cpus": 2, "storage_gb": 10, "db_name": "appdb"},
        created_at=WHEN,
        updated_at=WHEN,
    )
    assert oracle_engine.base_name(row) == "sql-adb-9"
    assert oracle_engine.volume_of(row) == "sql-adb-9-data"
    settings = OracleSqlSettings(
        oracle_sql_postgres_image="postgres:16-alpine", oracle_sql_memory_per_cpu_mb=2048
    )
    spec = oracle_engine.postgres_spec(settings, row, "pw", "appdb")
    assert isinstance(spec, ContainerSpec)
    assert spec.memory_mb == 4096
    assert spec.ports == {5432: 20005}
    assert spec.user == "999:999"
    assert spec.env["POSTGRES_DB"] == "appdb"


def test_admin_hash_is_sha256_hex() -> None:
    assert oracle_engine.admin_hash("abc") == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )


def test_the_containers_switch_is_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    assert oracle_engine.containers_on() is True
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "false")
    assert oracle_engine.containers_on() is False


async def test_the_container_driver_is_made_once_for_the_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(oracle_engine, "_driver", None)
    first = oracle_engine.driver()
    assert oracle_engine.driver() is first
    await first.aclose()
