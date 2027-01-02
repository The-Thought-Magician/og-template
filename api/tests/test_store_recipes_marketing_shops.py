"""The recipes of the marketing analytics group and of the shops and websites group.

Each recipe passes check() and renders with no placeholder left. Each app of the two groups has
either a recipe or one plain sentence of why it has none. Secret values are made in the test,
and nothing here starts a container.
"""

import pytest

from app.store import catalogue, plan
from app.store.catalogue import find
from app.store.recipe_types import Recipe
from app.store.recipes import RECIPES, check, start_order
from app.store.recipes_marketing_analytics import RECIPES as MARKETING_ANALYTICS
from app.store.recipes_shops_websites import RECIPES as SHOPS_WEBSITES

GROUPS = {
    "marketing_analytics": MARKETING_ANALYTICS,
    "shops_websites": SHOPS_WEBSITES,
}
GROUP_RECIPES = MARKETING_ANALYTICS + SHOPS_WEBSITES

# The apps of the two groups with no recipe, and the reason each one is shown.
REFUSED = {
    "marketing_analytics": {
        "apache-superset",
        "druid",
        "rybbit",
        "countly-community-edition",
        "dittofeed",
        "keila",
        "dreeve",
    },
    "shops_websites": {
        "saleor",
        "solidus",
        "mediacms",
        "pimcore",
        "vvveb-cms",
        "automad",
    },
}


def ids(recipe: Recipe) -> str:
    return recipe.slug


@pytest.mark.parametrize("recipe", GROUP_RECIPES, ids=ids)
def test_each_recipe_is_in_the_catalogue_and_passes_the_check(recipe: Recipe) -> None:
    assert find(recipe.slug) is not None
    check(recipe)


@pytest.mark.parametrize("recipe", GROUP_RECIPES, ids=ids)
def test_each_recipe_is_registered_under_its_slug(recipe: Recipe) -> None:
    assert RECIPES[recipe.slug] is recipe


@pytest.mark.parametrize("recipe", GROUP_RECIPES, ids=ids)
def test_each_image_has_a_tag_that_is_not_latest(recipe: Recipe) -> None:
    for service in recipe.services:
        tag = service.image.split(":", 1)[1]
        assert tag and tag != "latest"


@pytest.mark.parametrize("recipe", GROUP_RECIPES, ids=ids)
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


@pytest.mark.parametrize("recipe", GROUP_RECIPES, ids=ids)
def test_the_first_login_note_is_a_sentence_without_braces(recipe: Recipe) -> None:
    # A note is optional: flipt and spoolman have none, as their apps need no first sign-in.
    if recipe.first_login is not None:
        assert "{" not in recipe.first_login


@pytest.mark.parametrize("recipe", GROUP_RECIPES, ids=ids)
def test_the_front_service_gets_the_address_the_owner_opens(recipe: Recipe) -> None:
    ports = plan.ports_for(recipe, [], 20000)
    front = next(s for s in recipe.services if s.name == recipe.front)
    assert front.port is not None
    assert ports[recipe.front] == 20000


@pytest.mark.parametrize("group", sorted(GROUPS))
def test_each_app_of_the_group_has_a_recipe_or_one_reason(group: str) -> None:
    recipes = {recipe.slug for recipe in GROUPS[group]}
    refused = REFUSED[group]
    listed = {app.slug for app in catalogue.apps() if app.group == group}
    assert listed == recipes | refused
    assert not recipes & refused
    for slug in refused:
        app = find(slug)
        assert app is not None and app.why
        assert app.why.endswith(".") and "\n" not in app.why
    for slug in recipes:
        found = find(slug)
        assert found is not None and found.why == ""


def test_the_group_counts_are_seven_and_eight_recipes() -> None:
    assert len(MARKETING_ANALYTICS) == 7
    assert len(SHOPS_WEBSITES) == 8


def test_postiz_starts_the_databases_then_temporal_then_the_app() -> None:
    names = [service.name for service in start_order(RECIPES["postiz"].services)]
    assert names.index("postiz-postgres") < names.index("postiz")
    assert names.index("postiz-redis") < names.index("postiz")
    assert names.index("temporal-postgresql") < names.index("temporal") < names.index("postiz")


def test_postiz_temporal_keeps_its_visibility_in_postgres_not_elasticsearch() -> None:
    temporal = next(s for s in RECIPES["postiz"].services if s.name == "temporal")
    assert ("ENABLE_ES", "false") in temporal.env


def test_redash_creates_the_tables_before_the_server_starts() -> None:
    server = next(s for s in RECIPES["redash"].services if s.name == "server")
    assert server.command[0] == "sh"
    assert "create_tables" in server.command[2]
    assert server.command[2].index("create_tables") < server.command[2].index("server")


def test_redash_workers_share_one_image_tag_with_the_server() -> None:
    images = {
        service.image
        for service in RECIPES["redash"].services
        if service.image.startswith("redash/")
    }
    assert images == {"redash/redash:26.9.0"}


def test_flagsmith_task_processor_uses_the_same_image_as_the_api() -> None:
    by_name = {service.name: service for service in RECIPES["flagsmith"].services}
    assert by_name["flagsmith-task-processor"].image == by_name["flagsmith"].image
    assert by_name["flagsmith"].command == ("migrate-and-serve",)
    assert by_name["flagsmith-task-processor"].command == ("run-task-processor",)


def test_listmonk_install_and_upgrade_run_before_the_app_starts() -> None:
    app = next(s for s in RECIPES["listmonk"].services if s.name == "app")
    assert app.command[:2] == ("sh", "-c")
    assert app.command[2].index("--install") < app.command[2].index("--upgrade")


def test_hi_events_frontend_and_api_share_one_address() -> None:
    app = next(s for s in RECIPES["hi.events"].services if s.name == "all-in-one")
    env = dict(app.env)
    assert env["VITE_API_URL_CLIENT"] == "{ADDRESS}/api"
    assert env["APP_FRONTEND_URL"] == "{ADDRESS}"


def test_pretix_reads_its_settings_from_the_environment_names_of_its_config_file() -> None:
    pretix = next(s for s in RECIPES["pretix"].services if s.name == "pretix")
    names = {name for name, _ in pretix.env}
    assert {"PRETIX_database_backend", "PRETIX_django_secret", "PRETIX_pretix_url"} <= names


def test_part_db_runs_its_migrations_on_start() -> None:
    part_db = next(s for s in RECIPES["part-db"].services if s.name == "part-db")
    assert ("DB_AUTOMIGRATE", "true") in part_db.env


def test_a_secret_is_made_for_every_placeholder_a_recipe_uses() -> None:
    for recipe in GROUP_RECIPES:
        secrets = plan.make_secrets(recipe)
        assert set(secrets) == {secret.name for secret in recipe.secrets}
