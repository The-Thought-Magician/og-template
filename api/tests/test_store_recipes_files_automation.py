"""The recipes of the automation and AI group and of the files, forms and signing group.

Each recipe passes check() and renders with no placeholder left. Each app of the two groups has
either a recipe or one plain sentence of why it has none. Secret values are made in the test,
and nothing here starts a container.
"""

import pytest

from app.store import catalogue, plan
from app.store.catalogue import find
from app.store.recipe_types import Recipe
from app.store.recipes import RECIPES, check
from app.store.recipes_automation_ai import RECIPES as AUTOMATION_AI
from app.store.recipes_files_forms_signing import RECIPES as FILES_FORMS_SIGNING

GROUPS = {
    "automation_ai": AUTOMATION_AI,
    "files_forms_signing": FILES_FORMS_SIGNING,
}
GROUP_RECIPES = AUTOMATION_AI + FILES_FORMS_SIGNING

# The apps of the two groups with no recipe, and the reason each one is shown.
REFUSED = {
    "automation_ai": {
        "hoppscotch-community-edition",
        "anythingllm",
        "appwrite",
        "apache-airflow",
        "kong",
    },
    "files_forms_signing": {
        "cloudreve",
        "syncthing",
        "puter",
        "harbor",
        "bitwarden",
        "filestash",
        "formbricks",
        "dashbeam",
        "heyform",
        "owncloud",
        "opencloud",
        "passbolt",
        "rallly",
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


def test_a_hex_16_secret_is_32_hex_characters() -> None:
    value = plan.make_value("hex-16")
    assert len(value) == 32
    assert all(char in "0123456789abcdef" for char in value)


def test_a_catalogue_reason_with_braces_or_two_lines_is_refused() -> None:
    row = {
        "slug": "demo-app",
        "name": "Demo",
        "group": "automation_ai",
        "licence": "MIT",
        "source": "https://example.com/demo",
        "what": "A demo.",
    }
    assert catalogue._app(row).why == ""
    with pytest.raises(ValueError):
        catalogue._app(row | {"why": "Has a {brace}."})
    with pytest.raises(ValueError):
        catalogue._app(row | {"why": "Two\nlines."})
    with pytest.raises(ValueError):
        catalogue._app(row | {"why": "Too long. " * 30})
    with pytest.raises(ValueError):
        catalogue._app(row | {"why": "No full stop"})
    with pytest.raises(ValueError):
        catalogue._app(row | {"extra": "not a key"})
