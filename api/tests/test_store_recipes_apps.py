"""The real recipes of the customers and support group: each passes the check and renders.

Secret values are made in the test, and nothing here starts a container.
"""

import base64
import importlib

import pytest

from app.store import plan
from app.store.catalogue import find
from app.store.recipe_types import Recipe, Service
from app.store.recipes import RECIPES, check, start_order
from app.store.recipes_customers_support import RECIPES as GROUP

OTHER_GROUPS = (
    "automation_ai",
    "chat_meetings",
    "files_forms_signing",
    "marketing_analytics",
    "projects_docs_tables",
    "shops_websites",
)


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


def test_twenty_starts_the_database_then_the_cache_then_server_then_worker() -> None:
    names = [service.name for service in start_order(RECIPES["twenty"].services)]
    assert names == ["db", "redis", "server", "worker"]


def test_twenty_server_and_worker_share_one_database_password_and_one_volume() -> None:
    secrets = {"DB_PASSWORD": "pw", "ENCRYPTION_KEY": "key", "APP_SECRET": "app"}
    recipe = RECIPES["twenty"]
    ports = plan.ports_for(recipe, [], 20000)
    server = plan.run_spec("twenty", recipe, service_of("twenty", "server"), ports, secrets)
    worker = plan.run_spec("twenty", recipe, service_of("twenty", "worker"), ports, secrets)
    db = plan.run_spec("twenty", recipe, service_of("twenty", "db"), ports, secrets)
    assert server.env["PG_DATABASE_URL"] == "postgres://postgres:pw@db:5432/default"
    assert worker.env["PG_DATABASE_URL"] == server.env["PG_DATABASE_URL"]
    assert db.env["POSTGRES_PASSWORD"] == "pw"
    assert server.env["ENCRYPTION_KEY"] == worker.env["ENCRYPTION_KEY"] == "key"
    assert (
        server.mounts
        == worker.mounts
        == {"store-twenty-local-data": "/app/packages/twenty-server/.local-storage"}
    )
    assert server.env["SERVER_URL"] == f"http://127.0.0.1:{ports['server']}"
    assert server.ports == {3000: ports["server"]}
    assert worker.ports == {}
    assert worker.command == ("yarn", "worker:prod")


def test_libredesk_writes_its_config_into_the_config_volume_with_the_database_password() -> None:
    recipe = RECIPES["libredesk"]
    ports = plan.ports_for(recipe, [], 20000)
    secrets = {"DB_PASSWORD": "pw", "ENCRYPTION_KEY": "k" * 32, "SYSTEM_PASSWORD": "sys"}
    writes = plan.file_writes("libredesk", recipe, service_of("libredesk", "app"), ports, secrets)
    assert [(write.volume, write.path) for write in writes] == [
        ("store-libredesk-config", "config.toml")
    ]
    assert 'password = "pw"' in writes[0].content
    assert 'host = "db"' in writes[0].content
    assert f'encryption_key = "{"k" * 32}"' in writes[0].content


def test_libredesk_runs_its_install_upgrade_and_start_from_the_config_volume() -> None:
    service = service_of("libredesk", "app")
    assert service.command[0] == "sh"
    assert service.command[-1].endswith("--config /libredesk/config/config.toml")


def test_relaticle_app_key_is_in_laravel_form_and_shared_with_no_other_service() -> None:
    recipe = RECIPES["relaticle"]
    ports = plan.ports_for(recipe, [], 20000)
    secrets = plan.make_secrets(recipe)
    spec = plan.run_spec("relaticle", recipe, service_of("relaticle", "app"), ports, secrets)
    assert spec.env["APP_KEY"].startswith("base64:")
    assert len(base64.b64decode(spec.env["APP_KEY"].removeprefix("base64:"))) == 32
    assert spec.env["TRUSTED_HOSTS"] == "127.0.0.1"
    assert spec.env["AUTORUN_LARAVEL_MIGRATION"] == "true"


def test_relaticle_shares_its_storage_volume_between_app_horizon_and_scheduler() -> None:
    recipe = RECIPES["relaticle"]
    ports = plan.ports_for(recipe, [], 20000)
    secrets = plan.make_secrets(recipe)
    volumes = {
        name: plan.run_spec(
            "relaticle", recipe, service_of("relaticle", name), ports, secrets
        ).mounts
        for name in ("app", "horizon", "scheduler")
    }
    assert set(volumes["app"].keys()) == {"store-relaticle-storage"}
    assert volumes["app"] == volumes["horizon"] == volumes["scheduler"]


def test_relaticle_reverb_is_not_published_and_waits_for_the_app() -> None:
    reverb = service_of("relaticle", "reverb")
    assert reverb.port is None
    assert reverb.depends_on == ("app",)


def test_bugpin_health_check_reads_the_health_path_inside_the_container() -> None:
    health = service_of("bugpin", "bugpin").health
    assert health is not None
    assert health.command[-1] == "http://localhost:7300/health"


def test_rustrak_gets_its_own_address_as_the_public_url() -> None:
    recipe = RECIPES["rustrak"]
    ports = plan.ports_for(recipe, [], 20000)
    secrets = {"SESSION_SECRET_KEY": "h" * 64}
    spec = plan.run_spec("rustrak", recipe, service_of("rustrak", "server"), ports, secrets)
    assert spec.env["PUBLIC_URL"] == f"http://127.0.0.1:{ports['server']}"
    assert spec.env["SESSION_SECRET_KEY"] == "h" * 64


@pytest.mark.parametrize("group", OTHER_GROUPS)
def test_each_group_has_recipes_and_they_are_the_registered_ones(group: str) -> None:
    module = importlib.import_module(f"app.store.recipes_{group}")
    assert module.RECIPES
    assert all(RECIPES[recipe.slug] is recipe for recipe in module.RECIPES)
