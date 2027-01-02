"""Google Cloud SQL and Memorystore calls that need no database: addresses, queries, forms,
settings, the sizes, the run specs, and the refusals of each."""

import json
from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.cloud.call import Call, Refused, Request
from app.cloud.sql import google as dispatch
from app.cloud.sql import google_engine as engine
from app.cloud.sql import google_mem_values as mem
from app.cloud.sql import google_path as paths
from app.cloud.sql import google_tiers as tiers
from app.cloud.sql import google_values as values
from app.cloud.sql import settings_google
from app.cloud.sql.tables_google import SqlInstance
from app.config import Settings

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
SQL = "/sql/v1beta4/"
MEM = "/v1/"


def request(method: str, raw: str, query: str = "", body: bytes = b"") -> Request:
    return Request(method, raw, query, {}, body, "req")


def refusal(action: Callable[..., object], *args: object) -> Refused:
    with pytest.raises(Refused) as caught:
        action(*args)
    return caught.value


def sample(**changes: object) -> SqlInstance:
    fields: dict[str, object] = {
        "id": "abc",
        "service": "cloud-sql",
        "project": "p",
        "region": "us-central1",
        "name": "db-1",
        "engine": "POSTGRES",
        "version": "POSTGRES_17",
        "phase": "running",
        "settings": dict(values.DEFAULT_SETTINGS),
        "secret": None,
        "container_id": "c1",
        "host_port": 15400,
        "pending": None,
        "error": None,
        "created_at": NOW,
        "updated_at": NOW,
    }
    fields.update(changes)
    return SqlInstance(**fields)  # type: ignore[arg-type]


def test_an_address_gives_its_shape_values_and_verb() -> None:
    route = paths.parse(request("POST", SQL + "projects/p/instances/i:start"), SQL)
    assert (route.shape, route.values) == ("projects/*/instances/*:start", ("p", "i"))
    route = paths.parse(request("GET", SQL + "projects/p/instances/a%2Fb/users"), SQL)
    assert (route.shape, route.values) == ("projects/*/instances/*/users", ("p", "a/b"))
    assert paths.parse(request("GET", SQL + "flags"), SQL).shape == "flags"


def test_an_address_outside_the_prefix_is_not_found() -> None:
    assert refusal(paths.parse, request("GET", "/v1/x"), SQL).code == "NOT_FOUND"


def test_the_body_must_be_a_json_object() -> None:
    assert paths.body_of(request("POST", "/", body=b"")) == {}
    assert refusal(paths.body_of, request("POST", "/", body=b"{not json")).code == (
        "INVALID_ARGUMENT"
    )
    assert refusal(paths.body_of, request("POST", "/", body=b"[1]")).code == "INVALID_ARGUMENT"


def test_a_query_name_that_is_not_built_is_refused() -> None:
    paths.check_query({"alt": "json", "maxResults": "5"}, frozenset({"maxResults"}))
    assert refusal(paths.check_query, {"filter": "x"}, frozenset()).code == "INVALID_ARGUMENT"


def test_the_dollar_alt_name_that_google_client_libraries_send_is_accepted() -> None:
    # The Memorystore REST client sends $alt=json;enum-encoding=int on every call.
    paths.check_query({"$alt": "json;enum-encoding=int"}, frozenset())


@pytest.mark.parametrize(
    ("path", "claimed"),
    [
        ("/sql/v1beta4/projects/p/instances", True),
        ("/v1/projects/p/locations/l/instances", True),
        ("/v1/projects/p/locations/l/instances/i:backup", True),
        ("/v1/projects/p/locations/l/operations/o", False),
        ("/v1/projects/p/locations/l/operations/operation-" + "0" * 32, True),
        ("/v1/projects/p/locations/l/operations/operation-" + "0" * 32 + ":cancel", True),
        ("/v1/projects/p/locations/l", True),
        ("/v1/projects/p/locations/l/operations", True),
        ("/v1/projects/p/locations/l/secrets/s", False),
        ("/v1/projects/p/secrets", False),
        ("/v2/projects/p/locations/l/instances", False),
    ],
)
def test_only_the_instance_paths_are_claimed(path: str, claimed: bool) -> None:
    assert dispatch.matches(path, "", {}) is claimed


def test_cloud_sql_errors_have_its_own_shape() -> None:
    response = dispatch.render(Refused("NOT_FOUND", "gone", 404), "r", True)
    body = json.loads(bytes(response.body))
    assert response.status_code == 404
    errors = [{"message": "gone", "domain": "global", "reason": "notFound"}]
    assert body["error"]["errors"] == errors
    assert "status" not in body["error"]


def test_memorystore_errors_use_the_standard_shape() -> None:
    response = dispatch.render(Refused("ALREADY_EXISTS", "there", 409), "r", False)
    error = json.loads(bytes(response.body))["error"]
    assert error == {"code": 409, "message": "there", "status": "ALREADY_EXISTS"}


def test_an_unknown_code_becomes_a_backend_error() -> None:
    body = json.loads(bytes(dispatch.render(Refused("WHAT", "x", 500), "r", True).body))
    assert body["error"]["errors"][0]["reason"] == "backendError"


def test_names_regions_and_versions() -> None:
    assert values.instance_name("my-db-1") == "my-db-1"
    for bad in ["My", "1abc", "a_b", "", None]:
        assert refusal(values.instance_name, bad).code == "INVALID_ARGUMENT"
    assert values.region_of("us-central1") == "us-central1"
    assert refusal(values.region_of, "US").code == "INVALID_ARGUMENT"
    assert values.database_version("POSTGRES_17") == "POSTGRES_17"
    assert "not built" in refusal(values.database_version, "POSTGRES_20").message
    assert refusal(values.database_version, "MYSQL_8_0").code == "INVALID_ARGUMENT"


def test_user_and_database_names_and_passwords() -> None:
    assert values.name_of("app_user", "user") == "app_user"
    assert refusal(values.name_of, "pg_x", "user").code == "INVALID_ARGUMENT"
    assert refusal(values.name_of, "a b", "user").code == "INVALID_ARGUMENT"
    assert values.password_of("secret") == "secret"
    for bad in ["", "x" * 129, 5]:
        assert refusal(values.password_of, bad).code == "INVALID_ARGUMENT"


def test_settings_that_we_serve_are_kept() -> None:
    settings = values.parse_settings(
        {
            "tier": "db-custom-2-7680",
            "dataDiskSizeGb": "20",
            "databaseFlags": [{"name": "max_connections", "value": "200"}],
            "userLabels": {"env": "test"},
            "deletionProtectionEnabled": True,
        },
        values.DEFAULT_SETTINGS,
        100,
    )
    assert settings["tier"] == "db-custom-2-7680"
    assert settings["dataDiskSizeGb"] == 20
    assert settings["databaseFlags"] == [{"name": "max_connections", "value": "200"}]
    assert settings["userLabels"] == {"env": "test"}
    assert settings["deletionProtectionEnabled"] is True


@pytest.mark.parametrize(
    "data",
    [
        {"dataDiskType": "PD_HDD"},
        {"availabilityType": "REGIONAL"},
        {"storageAutoResize": True},
        {"backupConfiguration": {"enabled": True}},
        {"backupConfiguration": {"pointInTime": True}},
        {"ipConfiguration": {"ipv4Enabled": True}},
        {"ipConfiguration": {"authorizedNetworks": []}},
    ],
)
def test_settings_we_cannot_make_true_are_refused_as_not_built(data: dict[str, object]) -> None:
    code = refusal(values.parse_settings, data, values.DEFAULT_SETTINGS, 100).code
    assert code == "UNIMPLEMENTED"


@pytest.mark.parametrize(
    "data",
    [
        {"tier": "db-huge"},
        {"dataDiskSizeGb": 5},
        {"dataDiskSizeGb": 101},
        {"dataDiskSizeGb": "x"},
        {"databaseFlags": [{"name": "fsync", "value": "off"}]},
        {"databaseFlags": [{"name": "max_connections", "value": "5"}]},
        {"databaseFlags": [{"name": "log_statement", "value": "loud"}]},
        {"databaseFlags": [{"name": "max_connections", "value": "50"}] * 2},
        {"databaseFlags": "x"},
        {"databaseFlags": [{"name": "work_mem"}]},
        {"userLabels": {"Bad Key": "x"}},
        {"deletionProtectionEnabled": "yes"},
        {"unknown": 1},
    ],
)
def test_bad_settings_are_invalid(data: dict[str, object]) -> None:
    assert refusal(values.parse_settings, data, values.DEFAULT_SETTINGS, 100).code == (
        "INVALID_ARGUMENT"
    )


def test_the_instance_form_has_the_cloud_fields_and_no_password() -> None:
    body = values.instance_json(sample())
    assert body["state"] == "RUNNABLE"
    assert body["connectionName"] == "p:us-central1:db-1"
    assert body["ipAddresses"] == [{"type": "PRIMARY", "ipAddress": "127.0.0.1"}]
    assert "rootPassword" not in body
    assert len(body["etag"]) == 64


@pytest.mark.parametrize(
    ("phase", "state"),
    [
        ("creating", "PENDING_CREATE"),
        ("starting", "MAINTENANCE"),
        ("running", "RUNNABLE"),
        ("stopped", "SUSPENDED"),
        ("failed", "FAILED"),
        ("deleting", "PENDING_DELETE"),
    ],
)
def test_our_phases_show_as_the_cloud_states(phase: str, state: str) -> None:
    assert values.instance_json(sample(phase=phase))["state"] == state


def test_tier_and_flag_forms() -> None:
    assert values.tier_json("db-f1-micro")["RAM"] == str(614 * 1024 * 1024)
    assert values.flag_json("max_connections")["minValue"] == "10"
    assert values.flag_json("log_statement")["allowedStringValues"] == [
        "none",
        "ddl",
        "mod",
        "all",
    ]


def test_postgres_spec_has_limits_our_folders_and_a_local_port() -> None:
    spec = engine.spec_for(sample(), "root-pw")
    assert spec.image == "postgres:17"
    assert spec.env == {"POSTGRES_PASSWORD": "root-pw"}
    assert spec.command == ("postgres",)
    assert spec.ports == {5432: 15400}
    assert spec.mounts == {
        "sqlg-abc-data": "/var/lib/postgresql/data",
        "sqlg-abc-bk": "/backups",
    }
    assert (spec.cpus, spec.memory_mb, spec.disk_mb) == (1.0, 614, 10 * 1024)
    assert spec.name == "sqlg-abc"


def test_postgres_18_and_flags_in_the_spec() -> None:
    flags = [{"name": "max_connections", "value": "200"}]
    settings = {**values.DEFAULT_SETTINGS, "databaseFlags": flags}
    spec = engine.spec_for(sample(version="POSTGRES_18", settings=settings), "pw")
    assert spec.mounts["sqlg-abc-data"] == "/var/lib/postgresql"
    assert spec.command == ("postgres", "-c", "max_connections=200")


def test_valkey_spec_has_its_config_and_port() -> None:
    row = sample(
        service="memorystore",
        version="VALKEY_8_0",
        settings={
            "nodeType": "CUSTOM_MINI",
            "engineConfigs": {"maxmemory-policy": "allkeys-lru"},
            "labels": {},
            "deletionProtectionEnabled": False,
        },
    )
    spec = engine.spec_for(row, None)
    assert spec.image == "valkey/valkey:8.0"
    assert spec.command[:3] == ("valkey-server", "--bind", "0.0.0.0")
    assert ("--maxmemory-policy", "allkeys-lru") == spec.command[-2:]
    assert spec.ports == {6379: 15400}
    assert spec.mounts == {"sqlg-abc-data": "/data"}
    assert (spec.cpus, spec.memory_mb, spec.env) == (2.0, 4096, {})


def test_containers_are_refused_when_they_are_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLOUD_RUN_CONTAINERS", raising=False)
    settings_google.load.cache_clear()
    engine.use(None)
    assert refusal(engine.containers).code == "NotSupported"


def test_the_root_password_is_sealed_and_opened(cloud_settings: Settings) -> None:
    row = sample(secret=engine.seal_root(cloud_settings, "pw-1"))
    assert row.secret is not None and b"pw-1" not in row.secret
    assert engine.root_of(cloud_settings, row) == "pw-1"


def test_a_page_token_goes_to_its_own_list_only(cloud_settings: Settings) -> None:
    call = Call(request("GET", SQL), None, cloud_settings, NOW)  # type: ignore[arg-type]
    token = paths.next_page(call, "digest-a", "db-2")
    query = {"maxResults": "2", "pageToken": token}
    assert paths.page_window(call, query, "maxResults", "digest-a") == (2, "db-2")
    assert refusal(paths.page_window, call, query, "maxResults", "digest-b").code == (
        "INVALID_ARGUMENT"
    )


def test_settings_have_safe_defaults_and_ordered_ports(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GOOGLE_SQL_PORTS_FROM", "GOOGLE_SQL_PORTS_TO"):
        monkeypatch.delenv(name, raising=False)
    loaded = settings_google.GoogleSqlSettings(_env_file=None)  # type: ignore[call-arg]
    assert (loaded.google_sql_ports_from, loaded.google_sql_ports_to) == (26100, 26199)
    with pytest.raises(ValidationError):
        settings_google.GoogleSqlSettings(
            _env_file=None,  # type: ignore[call-arg]
            google_sql_ports_from=26200,
            google_sql_ports_to=26100,
        )


def test_memorystore_refuses_redis_fields_by_name() -> None:
    message = refusal(mem.check_fields, {"redisVersion": "REDIS_7_2"}, mem.BODY_FIELDS).message
    assert "Valkey only" in message
    assert refusal(mem.check_fields, {"whatever": 1}, mem.BODY_FIELDS).code == "INVALID_ARGUMENT"


def test_memorystore_settings_defaults_and_refusals() -> None:
    settings = mem.settings_of({"nodeType": "CUSTOM_MICRO", "labels": {"a": "b"}})
    assert settings == {
        "nodeType": "CUSTOM_MICRO",
        "engineConfigs": {},
        "labels": {"a": "b"},
        "deletionProtectionEnabled": False,
    }
    for body in [
        {"shardCount": 3},
        {"replicaCount": 1},
        {"mode": "CLUSTER"},
        {"authorizationMode": "IAM_AUTH"},
        {"transitEncryptionMode": "SERVER_AUTHENTICATION"},
    ]:
        assert refusal(mem.settings_of, body).code == "UNIMPLEMENTED"


def test_memorystore_bad_values_are_invalid() -> None:
    assert refusal(mem.engine_of, "VALKEY_9").code == "INVALID_ARGUMENT"
    assert refusal(mem.node_of, "STANDARD_XL").code == "INVALID_ARGUMENT"
    assert refusal(mem.config_of, {"maxmemory-policy": "nope"}).code == "INVALID_ARGUMENT"
    assert refusal(mem.config_of, {"unknown": "1"}).code == "INVALID_ARGUMENT"
    assert refusal(mem.config_of, {"maxclients": "0"}).code == "INVALID_ARGUMENT"
    assert refusal(mem.labels_of, "x").code == "INVALID_ARGUMENT"
    assert refusal(mem.instance_id, "Bad_ID").code == "INVALID_ARGUMENT"
    assert refusal(mem.instance_id, "a").code == "INVALID_ARGUMENT"
    assert mem.engine_of(None) == "VALKEY_8_0"


OP_ID = "0" * 32


def test_memorystore_form_and_done_operations() -> None:
    row = sample(
        service="memorystore",
        name="cache-1",
        version="VALKEY_8_0",
        phase="creating",
        settings={"nodeType": "CUSTOM_MICRO", "engineConfigs": {}, "labels": {}},
    )
    body = mem.instance_json(row)
    assert body["name"] == "projects/p/locations/us-central1/instances/cache-1"
    assert body["state"] == "CREATING"
    assert body["discoveryEndpoints"][0]["address"] == "127.0.0.1"
    created = mem.operation_json(row, "create", body, OP_ID)
    assert created["done"] is True
    assert created["response"]["@type"].endswith(".Instance")
    deleted = mem.operation_json(row, "delete", None, OP_ID)
    assert deleted["response"] == {"@type": "type.googleapis.com/google.protobuf.Empty"}
    assert tiers.NODE_TYPES["CUSTOM_MICRO"].memory_mb == 2048
