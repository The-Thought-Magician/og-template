"""Plans: names, ports, secrets, placeholders, files, the spec sent to the driver, and the room."""

import base64
import re
import uuid

import pytest
from pydantic import SecretStr

from app.store import plan
from app.store.recipe_types import ConfigFile, Health, Recipe, Secret, Service
from app.store.refusal import Refused
from app.store.settings_store import StoreSettings
from app.store.tables_store import StoreApp

RECIPE = Recipe(
    slug="listmonk",
    front="app",
    secrets=(Secret("APP_SECRET"), Secret("DB_PASSWORD")),
    services=(
        Service(
            name="app",
            image="listmonk/listmonk:v5.0.0",
            port=9000,
            volumes=(("data", "/data"),),
            secrets=("APP_SECRET", "DB_PASSWORD"),
            env=(("MODE", "prod"),),
            memory_mb=512,
        ),
        Service(
            name="db",
            image="postgres:16.4",
            volumes=(("db", "/var/lib/postgresql"),),
            secrets=("DB_PASSWORD",),
            memory_mb=256,
        ),
    ),
)
KEY = "k" * 32


def settings(*, store_max_installs: int = 3, store_memory_mb: int = 4096) -> StoreSettings:
    return StoreSettings(
        store_enabled=True,
        store_key=SecretStr(KEY),
        store_max_installs=store_max_installs,
        store_memory_mb=store_memory_mb,
    )


def live_row(memory_mb: int, status: str = "running") -> StoreApp:
    return StoreApp(
        id=uuid.uuid4(),
        slug=f"app-{uuid.uuid4().hex[:6]}",
        name="Demo",
        status=status,
        services=[],
        volumes=[],
        images=[],
        ports={},
        memory_mb=memory_mb,
    )


def test_names_start_with_store_and_carry_the_slug() -> None:
    assert plan.all_containers("listmonk", RECIPE) == ["store-listmonk-app", "store-listmonk-db"]
    assert plan.all_volumes("listmonk", RECIPE) == [
        "store-listmonk-data",
        "store-listmonk-db",
    ]
    assert plan.network_name("listmonk") == "store-listmonk"


def test_a_short_volume_name_used_by_two_services_is_one_volume() -> None:
    shared = Recipe(
        slug="listmonk",
        front="app",
        services=(
            Service(name="app", image="a/b:1", port=1, volumes=(("files", "/f"),)),
            Service(name="worker", image="a/c:1", volumes=(("files", "/g"),)),
        ),
    )
    assert plan.all_volumes("listmonk", shared) == ["store-listmonk-files"]


def test_the_containers_come_out_in_start_order() -> None:
    web = Service(name="web", image="a/b:1", port=1, depends_on=("db",))
    db = Service(name="db", image="a/c:1")
    recipe = Recipe(slug="listmonk", front="web", services=(web, db))
    assert plan.all_containers("listmonk", recipe) == ["store-listmonk-db", "store-listmonk-web"]


def test_the_secret_names_are_listed_once_and_made_per_kind() -> None:
    assert sorted(plan.make_secrets(RECIPE)) == ["APP_SECRET", "DB_PASSWORD"]


@pytest.mark.parametrize("kind", ["token", "key32", "base64-32", "hex-32"])
def test_each_secret_kind_has_its_shape(kind: str) -> None:
    value = plan.make_value(kind)
    if kind == "token":
        assert len(value) == 43
    elif kind == "key32":
        assert len(value) == 32 and value.isascii()
    elif kind == "base64-32":
        assert len(base64.b64decode(value)) == 32
    else:
        assert len(value) == 64 and int(value, 16) >= 0


def test_a_shared_secret_has_one_value_for_every_service_that_uses_it() -> None:
    values = plan.make_secrets(RECIPE)
    spec_app = plan.run_spec("listmonk", RECIPE, RECIPE.services[0], {"app": 1}, values)
    spec_db = plan.run_spec("listmonk", RECIPE, RECIPE.services[1], {}, values)
    assert spec_app.env["DB_PASSWORD"] == spec_db.env["DB_PASSWORD"]


def test_ports_skip_services_without_a_port_and_taken_ones() -> None:
    assert plan.ports_for(RECIPE, [20000], 20000) == {"app": 20001}
    assert plan.ports_for(RECIPE, [], 20000) == {"app": 20000}


def test_running_out_of_ports_is_refused() -> None:
    with pytest.raises(Refused, match="No free port") as caught:
        plan.ports_for(RECIPE, [65535], 65535)
    assert caught.value.status == 503


def test_the_secrets_seal_and_open_again() -> None:
    values = {"APP_SECRET": "a-secret-value", "DB_PASSWORD": "b-secret-value"}
    sealed = plan.seal_secrets(KEY, values)
    assert "a-secret-value" not in sealed
    assert plan.open_secrets(KEY, sealed) == values


def test_a_wrong_key_is_a_plain_refusal_not_a_crash() -> None:
    sealed = plan.seal_secrets(KEY, {"APP_SECRET": "a"})
    with pytest.raises(Refused, match="STORE_KEY") as caught:
        plan.open_secrets("j" * 32, sealed)
    assert caught.value.status == 409


def test_a_sealed_value_that_is_not_json_is_a_plain_refusal() -> None:
    with pytest.raises(Refused, match="STORE_KEY"):
        plan.open_secrets(KEY, plan.seal(KEY, plan.PURPOSE, "not json"))


def test_a_placeholder_is_filled_with_a_secret_a_host_or_the_address() -> None:
    secrets = {"DB_PASSWORD": "pw", "APP_SECRET": "s"}
    ports = {"app": 18007, "db": 5432}
    value = "postgres://u:{DB_PASSWORD}@{HOST:db}:5432/x?back={ADDRESS}"
    filled = plan.resolve(value, "listmonk", RECIPE, ports, secrets)
    assert filled == "postgres://u:pw@db:5432/x?back=http://127.0.0.1:18007"


def test_a_value_without_placeholders_is_left_as_it_is() -> None:
    assert plan.resolve("plain/value", "listmonk", RECIPE, {}, {}) == "plain/value"


def test_a_file_is_written_with_its_placeholders_filled_into_its_own_volume() -> None:
    recipe = Recipe(
        slug="listmonk",
        front="app",
        secrets=(Secret("DB_PASSWORD"),),
        services=(
            Service(
                name="app",
                image="a/b:1",
                port=1,
                volumes=(("conf", "/etc/app"),),
                files=(ConfigFile("conf", "conf/app.toml", 'pass = "{DB_PASSWORD}"'),),
            ),
        ),
    )
    writes = plan.file_writes(
        "listmonk", recipe, recipe.services[0], {"app": 1}, {"DB_PASSWORD": "pw"}
    )
    assert len(writes) == 1
    assert (writes[0].volume, writes[0].path, writes[0].content) == (
        "store-listmonk-conf",
        "conf/app.toml",
        'pass = "pw"',
    )


def test_a_row_matches_its_recipe_only_while_the_layout_is_the_same() -> None:
    row = live_row(512)
    row.slug = "listmonk"
    row.services = plan.all_containers("listmonk", RECIPE)
    row.volumes = plan.all_volumes("listmonk", RECIPE)
    row.ports = {"app": 20000}
    assert plan.layout_matches(row, RECIPE)
    row.ports = {"app": 20000, "db": 5432}
    assert not plan.layout_matches(row, RECIPE)


def test_the_run_spec_publishes_only_on_loopback_with_limits() -> None:
    secrets = {"APP_SECRET": "s", "DB_PASSWORD": "d"}
    spec = plan.run_spec("listmonk", RECIPE, RECIPE.services[0], {"app": 20001}, secrets)
    assert spec.name == "store-listmonk-app"
    assert spec.image == "listmonk/listmonk:v5.0.0"
    assert spec.ports == {9000: 20001}
    assert spec.mounts == {"store-listmonk-data": "/data"}
    assert spec.env == {"MODE": "prod", "APP_SECRET": "s", "DB_PASSWORD": "d"}
    assert spec.after == ()
    assert spec.user == "65532:65532"
    assert (spec.memory_mb, spec.cpus, spec.pids, spec.disk_mb) == (512, 1.0, 256, 2048)
    assert spec.network == "store-listmonk"
    assert spec.command == ()
    assert spec.health is None


def test_the_run_spec_carries_the_command_and_the_health_check() -> None:
    service = Service(
        name="worker",
        image="a/b:1",
        command=("yarn", "worker:prod"),
        health=Health(("curl", "-f", "http://localhost:1"), interval_s=7, timeout_s=3, retries=4),
    )
    recipe = Recipe(slug="listmonk", front="app", services=(service,))
    spec = plan.run_spec("listmonk", recipe, service, {}, {})
    assert spec.command == ("yarn", "worker:prod")
    assert spec.health is not None
    assert (spec.health.interval_s, spec.health.timeout_s, spec.health.retries) == (7, 3, 4)
    assert spec.health.command == ("curl", "-f", "http://localhost:1")


def test_a_service_without_a_port_publishes_nothing() -> None:
    spec = plan.run_spec("listmonk", RECIPE, RECIPE.services[1], {}, {"DB_PASSWORD": "p"})
    assert spec.ports == {}


def test_the_memory_of_a_recipe_is_the_sum_of_its_services() -> None:
    assert plan.memory_of(RECIPE) == 768


def test_an_install_fits_when_the_store_has_room() -> None:
    plan.check_room([live_row(512)], 768, settings())


def test_a_full_store_is_refused() -> None:
    rows = [live_row(0, "stopped") for _ in range(3)]
    with pytest.raises(Refused, match="store is full"):
        plan.check_room(rows, 10, settings(store_max_installs=3))


def test_memory_in_use_counts_but_stopped_apps_do_not() -> None:
    with pytest.raises(Refused, match="Not enough memory"):
        plan.check_room([live_row(4000)], 768, settings(store_memory_mb=4096))
    plan.check_room([live_row(4000, "stopped")], 768, settings(store_memory_mb=4096))


def test_a_placeholder_is_never_left_in_a_filled_value() -> None:
    filled = plan.resolve("{DB_PASSWORD}{ADDRESS}", "x", RECIPE, {"app": 1}, {"DB_PASSWORD": "p"})
    assert not re.search(r"[{}]", filled)


def test_the_driver_prefix_is_added_only_to_the_names_that_act_on_containers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(plan, "prefix", lambda: "ourcloud-")
    assert plan.ref("store-listmonk-app") == "ourcloud-store-listmonk-app"
    # Other services reach a container by its service name, which the driver gives as a network
    # alias.
    assert plan.host_name("listmonk", "db") == "db"
    spec = plan.run_spec(
        "listmonk",
        RECIPE,
        RECIPE.services[0],
        {"app": 20001},
        {"APP_SECRET": "s", "DB_PASSWORD": "d"},
    )
    assert spec.name == "store-listmonk-app"
    assert spec.network == "store-listmonk"
    assert spec.aliases == (RECIPE.services[0].name,)


def test_a_dot_in_a_slug_becomes_a_dash_in_every_driver_name() -> None:
    # The driver takes only lower-case letters, digits and dashes, so "hi.events" must not reach it
    # as is.
    assert plan.network_name("hi.events") == "store-hi-events"
    assert plan.container_name("hi.events", "all-in-one") == "store-hi-events-all-in-one"
    assert plan.volume_name("hi.events", "data") == "store-hi-events-data"


def test_a_volume_is_as_big_as_the_largest_service_that_mounts_it() -> None:
    shared = Recipe(
        slug="listmonk",
        front="app",
        services=(
            Service(name="app", image="a/b:1", port=1, volumes=(("files", "/f"),), disk_mb=1024),
            Service(name="worker", image="a/c:1", volumes=(("files", "/g"),), disk_mb=4096),
        ),
    )
    assert plan.volume_sizes("listmonk", shared) == {"store-listmonk-files": 4096}


def test_a_service_waits_for_its_dependencies_by_short_name() -> None:
    waiting = Service(name="app", image="a/b:1", port=1, depends_on=("db",))
    db = Service(name="db", image="a/c:1")
    recipe = Recipe(slug="listmonk", front="app", services=(waiting, db))
    spec = plan.run_spec("listmonk", recipe, waiting, {"app": 20000}, {})
    assert spec.after == ("store-listmonk-db",)
