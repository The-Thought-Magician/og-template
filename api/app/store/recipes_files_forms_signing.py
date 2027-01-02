"""Install recipes for the files, forms and signing group. See recipes.py and docs/store.md.

Each recipe follows the project's own files, read at its newest release tag:
- dani-garcia/vaultwarden 1.38.0: .env.template gives the names DOMAIN and ADMIN_TOKEN; the image
  is vaultwarden/server, and its release tag is the release number (1.38.0, not confirmed on the
  registry). The repository has no compose file for the store to follow;
- refused here, with the reason in catalogue.json: Cloudreve, whose settings are dotted names that
  the container driver does not accept; Syncthing, Puter, Harbor, Bitwarden, Filestash, Formbricks,
  DashBeam, HeyForm, ownCloud, OpenCloud, Passbolt and Rallly.

Not confirmed: the registry tag of vaultwarden/server with its release number was not pulled or
listed.
"""

from app.store.recipe_types import Recipe, Secret, Service

VAULTWARDEN = Recipe(
    slug="vaultwarden",
    front="vaultwarden",
    secrets=(Secret("ADMIN_TOKEN"),),
    first_login=(
        "Open the address above and create your account; the admin page asks for the admin token, "
        "which the store keeps sealed."
    ),
    services=(
        Service(
            name="vaultwarden",
            image="vaultwarden/server:1.38.0",
            port=80,
            volumes=(("data", "/data"),),
            secrets=("ADMIN_TOKEN",),
            env=(("DOMAIN", "{ADDRESS}"),),
            memory_mb=512,
            disk_mb=4096,
        ),
    ),
)

RECIPES: tuple[Recipe, ...] = (VAULTWARDEN,)
