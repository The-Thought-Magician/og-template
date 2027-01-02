"""Recipes: bounded limits, literal tags, known placeholders, and a start order that holds."""

import dataclasses

import pytest

from app.store import recipes
from app.store.recipe_types import ConfigFile, Health, Recipe, Secret, Service
from app.store.recipes import RECIPES, check, check_service, recipe_for, start_order

DEMO = Recipe(
    slug="listmonk",
    front="app",
    secrets=(Secret("APP_SECRET"), Secret("DB_PASSWORD")),
    services=(
        Service(
            name="app",
            image="listmonk/listmonk:v5.0.0",
            port=9000,
            volumes=(("data", "/data"),),
            secrets=("APP_SECRET",),
            env=(("MODE", "prod"),),
        ),
        Service(name="db", image="postgres:16.4", volumes=(("db", "/var/lib/postgresql"),)),
    ),
)


def with_service(**changes: object) -> Recipe:
    first = dataclasses.replace(DEMO.services[0], **changes)
    return dataclasses.replace(DEMO, services=(first, DEMO.services[1]))


def with_env(value: str) -> Recipe:
    return with_service(env=(("MODE", value),))


def test_the_demo_recipe_is_allowed() -> None:
    check(DEMO)


def test_the_registered_recipes_are_all_the_groups_and_cloudreve_is_not_one() -> None:
    assert len(RECIPES) == 52
    assert {"twenty", "libredesk", "rustrak", "relaticle", "bugpin", "listmonk"} <= set(RECIPES)
    assert recipe_for("twenty") is not None
    assert recipe_for("listmonk") is not None
    assert recipe_for("cloudreve") is None


def test_every_registered_recipe_passes_the_check() -> None:
    for recipe in RECIPES.values():
        check(recipe)


@pytest.mark.parametrize(
    "image",
    ["listmonk/listmonk:latest", "listmonk/listmonk", "listmonk/${TAG}:1.0", "Listmonk:1.0"],
)
def test_an_image_needs_a_literal_tag_that_is_not_latest(image: str) -> None:
    with pytest.raises(ValueError, match="real tag"):
        check_service(with_service(image=image).services[0])


@pytest.mark.parametrize("port", [0, 65536])
def test_a_port_must_be_a_real_port(port: int) -> None:
    with pytest.raises(ValueError, match="not a port"):
        check_service(with_service(port=port).services[0])


@pytest.mark.parametrize("path", ["data", "/data/../etc", "/a/../../b"])
def test_a_volume_path_must_be_absolute_and_stay_inside(path: str) -> None:
    with pytest.raises(ValueError, match="not allowed"):
        check_service(with_service(volumes=(("data", path),)).services[0])


def test_a_volume_short_name_must_be_plain() -> None:
    with pytest.raises(ValueError, match="not allowed"):
        check_service(with_service(volumes=(("Data Dir", "/data"),)).services[0])


def test_a_volume_short_name_cannot_be_used_twice_in_one_service() -> None:
    with pytest.raises(ValueError, match="named twice"):
        check_service(with_service(volumes=(("data", "/a"), ("data", "/b"))).services[0])


def test_a_service_name_must_be_plain() -> None:
    with pytest.raises(ValueError, match="not plain"):
        check_service(with_service(name="My App").services[0])


def test_an_environment_name_may_be_lower_case() -> None:
    check_service(with_service(env=(("lower_case_1", "x"),)).services[0])


@pytest.mark.parametrize("env", [(("1BAD", "x"),), (("my.var", "x"),)])
def test_an_environment_name_is_letters_digits_and_underscores(
    env: tuple[tuple[str, str], ...],
) -> None:
    with pytest.raises(ValueError, match="not a name the store passes"):
        check_service(with_service(env=env).services[0])


def test_a_name_used_twice_is_refused() -> None:
    with pytest.raises(ValueError, match="twice"):
        check_service(with_service(env=(("MODE", "a"),), secrets=("MODE",)).services[0])


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"memory_mb": 4096}, "Memory or CPU"),
        ({"cpus": 3.0}, "Memory or CPU"),
        ({"pids": 4096}, "Processes or disk"),
        ({"disk_mb": 100}, "Processes or disk"),
    ],
)
def test_limits_outside_the_range_are_refused(changes: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        check_service(with_service(**changes).services[0])


def test_a_recipe_for_an_unknown_app_is_refused() -> None:
    with pytest.raises(ValueError, match="not in the catalogue"):
        check(dataclasses.replace(DEMO, slug="no-such-app"))


def test_a_recipe_needs_one_to_eight_services() -> None:
    with pytest.raises(ValueError, match="one to 8"):
        check(dataclasses.replace(DEMO, services=()))
    five = DEMO.services[0]
    nine = dataclasses.replace(
        DEMO, services=tuple(dataclasses.replace(five, name=f"svc{n}") for n in range(9))
    )
    with pytest.raises(ValueError, match="one to 8"):
        check(nine)


def test_eight_services_are_allowed() -> None:
    five = DEMO.services[0]
    eight = dataclasses.replace(
        DEMO,
        front="svc0",
        services=tuple(dataclasses.replace(five, name=f"svc{n}") for n in range(8)),
    )
    check(eight)


def test_two_services_with_one_name_are_refused() -> None:
    twin = dataclasses.replace(DEMO, services=(DEMO.services[0], DEMO.services[0]))
    with pytest.raises(ValueError, match="same"):
        check(twin)


def test_two_recipes_with_one_slug_are_refused() -> None:
    with pytest.raises(ValueError, match="same slug"):
        recipes._recipes_of((DEMO,), (DEMO,))


@pytest.mark.parametrize("value", ["${DB_HOST}", "{", "}", "{{X}}", "{lower}"])
def test_a_brace_that_is_not_a_known_placeholder_is_refused(value: str) -> None:
    with pytest.raises(ValueError, match="brace"):
        check_service(with_env(value).services[0])


def test_a_placeholder_for_an_unknown_secret_is_refused() -> None:
    with pytest.raises(ValueError, match="not a secret"):
        check(with_env("{NOPE}"))


def test_a_placeholder_for_a_known_secret_and_the_address_are_allowed() -> None:
    check(with_env("postgres://x:{DB_PASSWORD}@{HOST:db}:5432/x {ADDRESS}"))


def test_a_host_placeholder_needs_a_service_the_app_has() -> None:
    with pytest.raises(ValueError, match="names a service"):
        check(with_env("{HOST:cache}"))


def test_a_value_longer_than_the_limit_is_refused() -> None:
    with pytest.raises(ValueError, match="too long"):
        check_service(with_env("x" * 2049).services[0])


def test_one_secret_can_be_shared_by_two_services() -> None:
    shared = dataclasses.replace(
        DEMO,
        services=(
            dataclasses.replace(DEMO.services[0], secrets=("DB_PASSWORD",)),
            dataclasses.replace(DEMO.services[1], env=(("PASS", "{DB_PASSWORD}"),)),
        ),
    )
    check(shared)


def test_a_service_can_only_use_a_secret_the_recipe_makes() -> None:
    with pytest.raises(ValueError, match="does not make"):
        check(with_service(secrets=("NOT_MADE",)))


def test_a_secret_kind_that_is_not_known_is_refused() -> None:
    bad = dataclasses.replace(DEMO, secrets=(Secret("APP_SECRET", "rot13"), Secret("DB_PASSWORD")))
    with pytest.raises(ValueError, match="kind"):
        check(bad)


def test_a_secret_made_twice_is_refused() -> None:
    twice = dataclasses.replace(DEMO, secrets=(Secret("APP_SECRET"), Secret("APP_SECRET")))
    with pytest.raises(ValueError, match="twice or not in upper case"):
        check(twice)


def test_a_secret_name_must_be_upper_case() -> None:
    lower = dataclasses.replace(DEMO, secrets=(Secret("app_secret"),))
    with pytest.raises(ValueError, match="upper case"):
        check(lower)


def test_the_front_service_must_have_a_port() -> None:
    with pytest.raises(ValueError, match="front service"):
        check(dataclasses.replace(DEMO, front="db"))
    with pytest.raises(ValueError, match="front service"):
        check(dataclasses.replace(DEMO, front="nope"))


def test_a_service_cannot_wait_for_a_service_the_app_does_not_have() -> None:
    with pytest.raises(ValueError, match="does not have"):
        check(with_service(depends_on=("cache",)))


def test_a_service_cannot_wait_for_itself() -> None:
    with pytest.raises(ValueError, match="cannot wait"):
        check_service(with_service(depends_on=("app",)).services[0])


def test_services_that_wait_for_each_other_cannot_start_in_order() -> None:
    a = dataclasses.replace(DEMO.services[0], depends_on=("db",))
    b = dataclasses.replace(DEMO.services[1], depends_on=("app",))
    with pytest.raises(ValueError, match="cannot be started in order"):
        check(dataclasses.replace(DEMO, services=(a, b)))


def test_the_start_order_puts_what_a_service_waits_for_first() -> None:
    web = dataclasses.replace(DEMO.services[0], depends_on=("cache", "db"))
    cache = Service(name="cache", image="valkey/valkey:8.0.2")
    db = DEMO.services[1]
    order = start_order((web, db, cache))
    assert [service.name for service in order] == ["db", "cache", "app"]


def test_a_command_must_be_a_short_list_of_plain_words() -> None:
    with pytest.raises(ValueError, match="command"):
        check_service(with_service(command=("x",) * 33).services[0])
    with pytest.raises(ValueError, match="command"):
        check_service(with_service(command=("",)).services[0])


def test_a_command_is_kept_as_given_with_no_placeholders() -> None:
    check(with_service(command=("php", "/var/www/html/artisan", "{NOT_A_PLACEHOLDER}")))


@pytest.mark.parametrize(
    "health",
    [
        Health(command=()),
        Health(command=("x",), interval_s=1),
        Health(command=("x",), timeout_s=0),
        Health(command=("x",), retries=21),
    ],
)
def test_a_health_check_must_be_within_its_bounds(health: Health) -> None:
    with pytest.raises(ValueError, match="health check"):
        check_service(with_service(health=health).services[0])


def test_a_health_check_inside_its_bounds_is_allowed() -> None:
    check(with_service(health=Health(command=("curl", "-f", "http://localhost:9000"))))


@pytest.mark.parametrize("path", ["/etc/x.conf", "../x.conf", "a/../../x.conf", "", "a b.conf"])
def test_a_file_path_must_be_relative_and_stay_inside_its_volume(path: str) -> None:
    files = (ConfigFile("data", path, "x"),)
    with pytest.raises(ValueError, match="not allowed"):
        check_service(with_service(files=files).services[0])


def test_a_file_must_go_to_a_volume_of_its_own_service() -> None:
    with pytest.raises(ValueError, match="no volume"):
        check_service(with_service(files=(ConfigFile("nope", "c.toml", "x"),)).services[0])


def test_a_file_has_a_size_limit() -> None:
    files = (ConfigFile("data", "c.toml", "x" * 16385),)
    with pytest.raises(ValueError, match="too big"):
        check_service(with_service(files=files).services[0])


def test_a_file_with_an_unknown_placeholder_is_refused() -> None:
    files = (ConfigFile("data", "c.toml", 'password = "{NOPE}"'),)
    with pytest.raises(ValueError, match="not a secret"):
        check(with_service(files=files))


def test_a_file_can_hold_the_secrets_and_the_address() -> None:
    files = (ConfigFile("data", "conf/app.toml", 'url = "{ADDRESS}"\npass = "{DB_PASSWORD}"'),)
    check(with_service(files=files))


@pytest.mark.parametrize("note", ["", "Open {ADDRESS}", "x" * 401])
def test_a_first_login_note_is_short_plain_and_has_no_braces(note: str) -> None:
    with pytest.raises(ValueError, match="first-login"):
        check(dataclasses.replace(DEMO, first_login=note))


def test_a_first_login_note_is_optional_and_plain_when_given() -> None:
    check(dataclasses.replace(DEMO, first_login="Open the address and register."))
    check(DEMO)


def with_files(content: str, path: str = "app.json") -> Recipe:
    """The demo with one config file in the app's volume. The file's text is the test's input."""
    first = dataclasses.replace(
        DEMO.services[0],
        files=(ConfigFile(volume="data", path=path, content=content),),
    )
    return dataclasses.replace(DEMO, services=(first, DEMO.services[1]))


def test_a_json_config_file_with_braces_and_placeholders_is_allowed() -> None:
    check(
        with_files('{"db": {"host": "{HOST:db}", "password": "{DB_PASSWORD}"}, "url": "{ADDRESS}"}')
    )


def test_a_brace_style_config_file_is_allowed() -> None:
    check(with_files("server {\n  listen 80;\n}\n", path="site.conf"))


@pytest.mark.parametrize("content", ["{NOT_A_SECRET}", "${DB_PASSWORD}"])
def test_a_config_file_with_an_unknown_placeholder_or_a_shell_variable_is_refused(
    content: str,
) -> None:
    with pytest.raises(ValueError):
        check(with_files(content))


def test_a_config_file_path_that_climbs_out_of_the_volume_is_refused() -> None:
    with pytest.raises(ValueError, match="not allowed"):
        check(with_files("{}", path="../app.json"))


def test_a_second_address_is_another_service_with_a_port_and_a_label() -> None:
    two = dataclasses.replace(DEMO, second="db", second_label="Database console")
    two = dataclasses.replace(
        two,
        services=(DEMO.services[0], dataclasses.replace(DEMO.services[1], port=8080)),
    )
    check(two)


@pytest.mark.parametrize(
    "changes",
    [
        {"second": "app", "second_label": "Front again"},
        {"second": "nope", "second_label": "Missing"},
        {"second": "db", "second_label": ""},
        {"second": None, "second_label": "Stray"},
    ],
)
def test_a_second_address_needs_a_real_service_with_a_port_and_a_label(changes: dict) -> None:
    services = (DEMO.services[0], dataclasses.replace(DEMO.services[1], port=8080))
    with pytest.raises(ValueError):
        check(dataclasses.replace(DEMO, services=services, **changes))


def test_a_name_the_driver_would_refuse_for_its_length_is_refused() -> None:
    # "store-" plus a 28 character app and a 14 character service is longer than 40.
    long = dataclasses.replace(DEMO, slug="hoppscotch-community-edition")
    long = dataclasses.replace(
        long,
        services=(
            dataclasses.replace(DEMO.services[0], volumes=()),
            dataclasses.replace(DEMO.services[1], name="backend-worker"),
        ),
    )
    with pytest.raises(ValueError, match="longer than the driver allows"):
        check(long)


@pytest.mark.parametrize(
    "health",
    [
        Health(("true",), interval_s=10, timeout_s=10, retries=5),
        Health(("true",), interval_s=10, timeout_s=5, retries=11),
    ],
)
def test_a_health_check_must_fit_the_driver_limits(health: Health) -> None:
    with pytest.raises(ValueError, match="health check"):
        check_service(dataclasses.replace(DEMO.services[0], health=health))


def test_a_service_mounts_at_most_four_volumes_at_paths_the_driver_accepts() -> None:
    five = tuple((f"v{i}", f"/data/v{i}") for i in range(5))
    with pytest.raises(ValueError, match="more than 4"):
        check_service(dataclasses.replace(DEMO.services[0], volumes=five))
    with pytest.raises(ValueError, match="not allowed"):
        check_service(dataclasses.replace(DEMO.services[0], volumes=(("data", "/data dir"),)))
    with pytest.raises(ValueError, match="system folder"):
        check_service(dataclasses.replace(DEMO.services[0], volumes=(("data", "/proc"),)))
