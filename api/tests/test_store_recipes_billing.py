"""The recipes of the billing and accounts group.

Each recipe passes check() and renders with no placeholder left. Each app of the group has either
a recipe or one plain sentence of why it has none. Secret values are made in the test, and nothing
here starts a container.
"""

import pytest

from app.store import catalogue, plan
from app.store.catalogue import find
from app.store.recipe_types import Recipe, Service
from app.store.recipes import RECIPES, check, start_order
from app.store.recipes_billing_accounts import RECIPES as GROUP

# The apps of the group with no recipe. Each reason is shown in the catalogue.
REFUSED = {
    "odoo",
    "hyperswitch",
    "erpnext",
    "lago",
    "grocy",
    "frappe-hr",
    "solidtime",
    "ever-gauzy",
    "octobot",
}


def ids(recipe: Recipe) -> str:
    return recipe.slug


def service_of(slug: str, name: str) -> Service:
    return next(s for s in RECIPES[slug].services if s.name == name)


@pytest.mark.parametrize("recipe", GROUP, ids=ids)
def test_each_recipe_is_in_the_catalogue_and_passes_the_check(recipe: Recipe) -> None:
    assert find(recipe.slug) is not None
    check(recipe)


@pytest.mark.parametrize("recipe", GROUP, ids=ids)
def test_each_image_has_a_tag_that_is_not_latest(recipe: Recipe) -> None:
    for service in recipe.services:
        tag = service.image.split(":", 1)[1]
        assert tag and tag != "latest"


@pytest.mark.parametrize("recipe", GROUP, ids=ids)
def test_each_service_renders_with_no_placeholder_left(recipe: Recipe) -> None:
    ports = plan.ports_for(recipe, [], 20000)
    secrets = plan.make_secrets(recipe)
    for service in recipe.services:
        spec = plan.run_spec(recipe.slug, recipe, service, ports, secrets)
        assert spec.network == plan.network_name(recipe.slug)
        for value in spec.env.values():
            assert "{" not in value and "}" not in value
        for write in plan.file_writes(recipe.slug, recipe, service, ports, secrets):
            assert "{" not in write.content and "}" not in write.content


@pytest.mark.parametrize("recipe", GROUP, ids=ids)
def test_the_first_login_note_is_a_sentence_without_braces(recipe: Recipe) -> None:
    assert recipe.first_login is not None
    assert "{" not in recipe.first_login


@pytest.mark.parametrize("recipe", GROUP, ids=ids)
def test_every_service_has_a_memory_limit_inside_the_range(recipe: Recipe) -> None:
    for service in recipe.services:
        assert 64 <= service.memory_mb <= 2048


def test_the_group_has_five_recipes_and_nine_reasons() -> None:
    slugs = {recipe.slug for recipe in GROUP}
    assert slugs == {"ghostfolio", "sure", "actual", "wallos", "firefly-iii"}
    assert len(REFUSED) == 9


def test_each_app_of_the_group_has_a_recipe_or_one_reason() -> None:
    recipes = {recipe.slug for recipe in GROUP}
    listed = {app.slug for app in catalogue.apps() if app.group == "billing_accounts"}
    assert listed == recipes | REFUSED
    assert not recipes & REFUSED
    for slug in REFUSED:
        app = find(slug)
        assert app is not None and app.why
        assert app.why.endswith(".") and "\n" not in app.why
        assert "{" not in app.why and "}" not in app.why
    for slug in recipes:
        found = find(slug)
        assert found is not None and found.why == ""


def test_ghostfolio_starts_postgres_then_redis_then_the_app() -> None:
    names = [service.name for service in start_order(RECIPES["ghostfolio"].services)]
    assert names == ["postgres", "redis", "ghostfolio"]


def test_ghostfolio_database_url_carries_the_same_password_as_postgres() -> None:
    recipe = RECIPES["ghostfolio"]
    ports = plan.ports_for(recipe, [], 20000)
    secrets = {
        "POSTGRES_PASSWORD": "pw",
        "REDIS_PASSWORD": "rp",
        "ACCESS_TOKEN_SALT": "salt",
        "JWT_SECRET_KEY": "jwt",
    }
    app_service = service_of("ghostfolio", "ghostfolio")
    app = plan.run_spec("ghostfolio", recipe, app_service, ports, secrets)
    db = plan.run_spec("ghostfolio", recipe, service_of("ghostfolio", "postgres"), ports, secrets)
    assert app.env["DATABASE_URL"] == (
        "postgresql://user:pw@postgres:5432/ghostfolio-db?connect_timeout=300"
    )
    assert db.env["POSTGRES_PASSWORD"] == "pw"
    assert app.env["REDIS_PASSWORD"] == "rp"
    assert app.ports == {3333: ports["ghostfolio"]}


def test_ghostfolio_redis_asks_for_its_password_in_the_shell() -> None:
    redis = service_of("ghostfolio", "redis")
    assert redis.command[0] == "sh"
    assert '--requirepass "$REDIS_PASSWORD"' in redis.command[-1]
    assert redis.health is not None and redis.health.command[-1].endswith("| grep PONG")


def test_sure_web_and_worker_share_one_storage_volume_and_one_secret_key() -> None:
    recipe = RECIPES["sure"]
    ports = plan.ports_for(recipe, [], 20000)
    secrets = {"SECRET_KEY_BASE": "k" * 64, "POSTGRES_PASSWORD": "pw"}
    web = plan.run_spec("sure", recipe, service_of("sure", "web"), ports, secrets)
    worker = plan.run_spec("sure", recipe, service_of("sure", "worker"), ports, secrets)
    assert web.mounts == worker.mounts == {"store-sure-app-storage": "/rails/storage"}
    assert web.env["SECRET_KEY_BASE"] == worker.env["SECRET_KEY_BASE"] == "k" * 64
    assert web.env["DB_HOST"] == "db"
    assert web.env["REDIS_URL"] == "redis://redis:6379/1"
    assert worker.command == ("bundle", "exec", "sidekiq")
    assert worker.ports == {}


def test_sure_secret_key_base_is_made_as_hex() -> None:
    secrets = plan.make_secrets(RECIPES["sure"])
    assert len(secrets["SECRET_KEY_BASE"]) == 64
    int(secrets["SECRET_KEY_BASE"], 16)


def test_sure_and_its_database_use_the_same_password() -> None:
    recipe = RECIPES["sure"]
    ports = plan.ports_for(recipe, [], 20000)
    secrets = {"SECRET_KEY_BASE": "k" * 64, "POSTGRES_PASSWORD": "pw"}
    db = plan.run_spec("sure", recipe, service_of("sure", "db"), ports, secrets)
    web = plan.run_spec("sure", recipe, service_of("sure", "web"), ports, secrets)
    assert db.env["POSTGRES_PASSWORD"] == web.env["POSTGRES_PASSWORD"] == "pw"
    assert db.mounts == {"store-sure-postgres-data": "/var/lib/postgresql"}


def test_actual_keeps_its_budget_files_in_data_and_publishes_port_5006() -> None:
    recipe = RECIPES["actual"]
    ports = plan.ports_for(recipe, [], 20000)
    spec = plan.run_spec("actual", recipe, service_of("actual", "actual"), ports, {})
    assert spec.image == "actualbudget/actual-server:26.12.0"
    assert spec.mounts == {"store-actual-data": "/data"}
    assert spec.ports == {5006: ports["actual"]}


def test_wallos_keeps_its_database_and_logos_in_two_volumes() -> None:
    recipe = RECIPES["wallos"]
    ports = plan.ports_for(recipe, [], 20000)
    spec = plan.run_spec("wallos", recipe, service_of("wallos", "wallos"), ports, {})
    assert spec.image == "bellamy/wallos:6.4.0"
    assert spec.mounts == {
        "store-wallos-db": "/var/www/html/db",
        "store-wallos-logos": "/var/www/html/images/uploads/logos",
    }
    assert spec.ports == {80: ports["wallos"]}


def test_firefly_app_and_database_share_one_password_and_the_cron_reads_its_token() -> None:
    recipe = RECIPES["firefly-iii"]
    ports = plan.ports_for(recipe, [], 20000)
    secrets = plan.make_secrets(recipe)
    app = plan.run_spec("firefly-iii", recipe, service_of("firefly-iii", "app"), ports, secrets)
    db = plan.run_spec("firefly-iii", recipe, service_of("firefly-iii", "db"), ports, secrets)
    cron = plan.run_spec("firefly-iii", recipe, service_of("firefly-iii", "cron"), ports, secrets)
    assert app.env["DB_PASSWORD"] == db.env["MARIADB_PASSWORD"] == secrets["MARIADB_PASSWORD"]
    assert app.env["DB_HOST"] == "db"
    assert app.env["APP_URL"] == f"http://127.0.0.1:{ports['app']}"
    assert cron.env["CRON_URL"] == "http://app:8080/api/v1/cron"
    assert cron.env["STATIC_CRON_TOKEN"] == secrets["STATIC_CRON_TOKEN"]
    assert secrets["STATIC_CRON_TOKEN"] not in " ".join(cron.command)
