"""The recipes of the chat and meetings group and of the projects, docs and tables group.

Each recipe passes check(), renders with no placeholder left, and has one line of words for the
owner. Each app refused for a reason has no recipe. Secret values are made in the test, and
nothing here starts a container.
"""

import pytest

from app.store import plan
from app.store.catalogue import find
from app.store.recipe_types import Recipe
from app.store.recipes import RECIPES, check, recipe_for, start_order
from app.store.recipes_chat_meetings import RECIPES as CHAT
from app.store.recipes_projects_docs_tables import RECIPES as PROJECTS

GROUP = CHAT + PROJECTS

# Apps of the two groups that have no recipe, each for a reason that is written in its module.
REFUSED = (
    "discourse",
    "novu",
    "jitsi-meet",
    "openwa",
    "nodebb",
    "lemmy",
    "fluxer",
    "appflowy",
    "plane",
    "huly",
)


def ids(recipe: Recipe) -> str:
    return recipe.slug


@pytest.mark.parametrize("recipe", GROUP, ids=ids)
def test_each_recipe_is_in_the_catalogue_and_passes_the_check(recipe: Recipe) -> None:
    assert find(recipe.slug) is not None
    check(recipe)


@pytest.mark.parametrize("recipe", GROUP, ids=ids)
def test_each_recipe_is_the_one_the_index_gives(recipe: Recipe) -> None:
    assert RECIPES[recipe.slug] is recipe
    assert recipe_for(recipe.slug) is recipe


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
    assert "{" not in recipe.first_login and "}" not in recipe.first_login


@pytest.mark.parametrize("slug", REFUSED)
def test_each_refused_app_is_in_the_catalogue_and_has_no_recipe(slug: str) -> None:
    assert find(slug) is not None
    assert recipe_for(slug) is None


def test_the_groups_hold_the_recipes_that_were_written() -> None:
    assert len(CHAT) == 6
    assert len(PROJECTS) == 11
    assert len(GROUP) == 17


def test_paperless_starts_the_broker_and_database_before_the_web_server() -> None:
    names = [service.name for service in start_order(RECIPES["paperless-ngx"].services)]
    assert names == ["broker", "db", "webserver"]


def test_misskey_starts_the_database_and_cache_before_the_web_server() -> None:
    names = [service.name for service in start_order(RECIPES["misskey"].services)]
    assert names == ["db", "redis", "web"]


def test_docmost_and_wiki_start_their_database_first() -> None:
    docmost_services = RECIPES["docmost-community-edition"].services
    docmost = [service.name for service in start_order(docmost_services)]
    wiki = [service.name for service in start_order(RECIPES["wiki.js"].services)]
    assert docmost == ["db", "redis", "docmost"]
    assert wiki == ["db", "wiki"]


def test_gitea_writes_its_config_with_the_secrets_filled_in() -> None:
    recipe = RECIPES["gitea"]
    service = recipe.services[0]
    secrets = {"SECRET_KEY": "key-one", "INTERNAL_TOKEN": "token-two"}
    ports = plan.ports_for(recipe, [], 20000)
    writes = plan.file_writes(recipe.slug, recipe, service, ports, secrets)
    assert len(writes) == 1
    content = writes[0].content
    assert "SECRET_KEY = key-one" in content
    assert "INTERNAL_TOKEN = token-two" in content
    assert f"ROOT_URL = http://127.0.0.1:{ports['gitea']}/" in content


def test_misskey_config_points_the_database_at_its_service_name() -> None:
    recipe = RECIPES["misskey"]
    service = next(s for s in recipe.services if s.name == "web")
    secrets = {"DB_PASSWORD": "db-secret"}
    ports = plan.ports_for(recipe, [], 20000)
    content = plan.file_writes(recipe.slug, recipe, service, ports, secrets)[0].content
    assert 'host: "db"' in content
    assert 'pass: "db-secret"' in content
    assert 'host: "redis"' in content
