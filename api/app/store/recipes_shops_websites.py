"""Install recipes for the shops and websites group. See recipes.py and docs/store.md.

Each recipe follows the app's own compose file or install notes, read at its newest release:
- EverShop 2.4.0, https://github.com/evershopcommerce/evershop: docker-compose.yml and Dockerfile;
  the image is evershop/evershop:2.4.0 on Docker Hub.
- HomeBox 0.27.1, https://github.com/sysadminsmedia/homebox: Dockerfile; the image is
  ghcr.io/sysadminsmedia/homebox:0.27.1 (the repository's compose file builds from source).
- Hi.Events v2.3.0, https://github.com/HiEventsDev/hi.events:
  docker/all-in-one/docker-compose.yml, .env.example and README; the image is
  daveearley/hi.events-all-in-one:v2.3.0 on Docker Hub.
- Spoolman 0.27.1, https://github.com/Donkie/Spoolman: Dockerfile; the image is
  ghcr.io/donkie/spoolman:0.27.1.
- Pretix 2026.10.2, https://github.com/pretix/pretix: Dockerfile and deployment/docker files,
  with the configuration names read from src/pretix/helpers/config.py; the image is
  pretix/standalone:2026.10.2.
  The repository tag is v2026.10.2-1, and the image carries the same version number.
- Ech0 v6.1.0, https://github.com/lin-snow/Ech0: docker/docker-compose.yml; the image is
  sn0wl1n/ech0:v6.1.0.
- Part-DB v2.22.5, https://github.com/Part-DB/Part-DB-server: Dockerfile, .env.docker and the
  entrypoint script; the image is jbtronics/part-db1:v2.22.5.
- Discount Bandit v4.0.5, https://github.com/Cybrarist/Discount-Bandit: docker-compose.yaml;
  the image is cybrarist/discount-bandit:v4.0.5 on Docker Hub.

Every image is pinned to a tag that was checked on its registry with a manifest request (nothing was
pulled). Secrets are made at install. Unconfirmed points are marked "Not confirmed" in the comments.
"""

from app.store.recipe_types import Health, Recipe, Secret, Service

EVERSHOP_ENV = (
    ("DB_HOST", "{HOST:database}"),
    ("DB_PORT", "5432"),
    ("DB_USER", "postgres"),
    ("DB_NAME", "postgres"),
    ("DB_PASSWORD", "{DB_PASSWORD}"),
)

HI_EVENTS_ENV = (
    ("VITE_APP_NAME", "Hi.Events"),
    ("VITE_FRONTEND_URL", "{ADDRESS}"),
    ("VITE_API_URL_CLIENT", "{ADDRESS}/api"),
    ("VITE_API_URL_SERVER", "http://localhost:80/api"),
    ("APP_NAME", "Hi.Events"),
    ("APP_KEY", "base64:{APP_KEY}"),
    ("JWT_SECRET", "{JWT_SECRET}"),
    ("APP_FRONTEND_URL", "{ADDRESS}"),
    ("APP_CDN_URL", "{ADDRESS}/storage"),
    ("APP_DISABLE_REGISTRATION", "false"),
    ("APP_SAAS_MODE_ENABLED", "false"),
    ("APP_TRUSTED_PROXIES", "*"),
    ("LOG_CHANNEL", "stderr"),
    ("QUEUE_CONNECTION", "redis"),
    ("MAIL_MAILER", "log"),
    ("MAIL_DRIVER", "log"),
    ("MAIL_FROM_ADDRESS", "test@example.com"),
    ("MAIL_FROM_NAME", "Hi Events"),
    ("FILESYSTEM_PUBLIC_DISK", "public"),
    ("FILESYSTEM_PRIVATE_DISK", "local"),
    ("DB_CONNECTION", "pgsql"),
    ("DATABASE_URL", "postgresql://postgres:{DB_PASSWORD}@{HOST:postgres}:5432/hi-events"),
    ("REDIS_HOST", "{HOST:redis}"),
    ("REDIS_PORT", "6379"),
)

PRETIX_ENV = (
    ("PRETIX_database_backend", "postgresql"),
    ("PRETIX_database_name", "pretix"),
    ("PRETIX_database_user", "pretix"),
    ("PRETIX_database_password", "{DB_PASSWORD}"),
    ("PRETIX_database_host", "{HOST:postgres}"),
    ("PRETIX_redis_location", "redis://{HOST:redis}:6379/0"),
    ("PRETIX_pretix_url", "{ADDRESS}"),
    ("PRETIX_django_secret", "{DJANGO_SECRET}"),
)

EVERSHOP = Recipe(
    slug="evershop",
    front="app",
    secrets=(Secret("DB_PASSWORD"),),
    # Not confirmed: the store does not run EverShop's own setup steps, which its install guide
    # describes and which were not read here. The owner should check the first visit.
    first_login="Open the address above and follow the setup steps the shop shows.",
    services=(
        Service(
            name="app",
            image="evershop/evershop:2.4.0",
            port=3000,
            env=EVERSHOP_ENV,
            depends_on=("database",),
            memory_mb=768,
        ),
        Service(
            name="database",
            image="postgres:16.16",
            env=(
                ("POSTGRES_USER", "postgres"),
                ("POSTGRES_DB", "postgres"),
                ("POSTGRES_PASSWORD", "{DB_PASSWORD}"),
            ),
            volumes=(("postgres-data", "/var/lib/postgresql/data"),),
            health=Health(
                ("pg_isready", "-U", "postgres", "-d", "postgres"),
                interval_s=10,
                timeout_s=5,
                retries=6,
            ),
            memory_mb=512,
        ),
    ),
)

HOMEBOX = Recipe(
    slug="homebox-sysadminsmedia",
    front="homebox",
    secrets=(Secret("HBOX_AUTH_API_KEY_PEPPER"),),
    first_login="Open the address above and create an account.",
    services=(
        Service(
            name="homebox",
            image="ghcr.io/sysadminsmedia/homebox:0.27.1",
            port=7745,
            volumes=(("data", "/data"),),
            secrets=("HBOX_AUTH_API_KEY_PEPPER",),
            health=Health(
                (
                    "wget",
                    "--no-verbose",
                    "--tries=1",
                    "-O",
                    "-",
                    "http://localhost:7745/api/v1/status",
                ),
                interval_s=30,
                timeout_s=5,
                retries=3,
            ),
            memory_mb=256,
        ),
    ),
)

HI_EVENTS = Recipe(
    slug="hi.events",
    front="all-in-one",
    secrets=(
        Secret("APP_KEY", "base64-32"),
        Secret("JWT_SECRET", "base64-32"),
        Secret("DB_PASSWORD"),
    ),
    first_login="Open the address above and go to its register page to create the first account.",
    services=(
        Service(
            name="all-in-one",
            image="daveearley/hi.events-all-in-one:v2.3.0",
            port=80,
            env=HI_EVENTS_ENV,
            depends_on=("postgres", "redis"),
            memory_mb=1024,
        ),
        Service(
            name="redis",
            image="redis:7.4.12-alpine",
            volumes=(("redis-data", "/data"),),
            health=Health(("redis-cli", "ping"), interval_s=10, timeout_s=5, retries=6),
            memory_mb=256,
        ),
        Service(
            name="postgres",
            image="postgres:17.12-alpine",
            env=(
                ("POSTGRES_DB", "hi-events"),
                ("POSTGRES_USER", "postgres"),
                ("POSTGRES_PASSWORD", "{DB_PASSWORD}"),
            ),
            volumes=(("pgdata", "/var/lib/postgresql/data"),),
            health=Health(
                ("pg_isready", "-U", "postgres", "-d", "hi-events"),
                interval_s=10,
                timeout_s=5,
                retries=6,
            ),
            memory_mb=512,
        ),
    ),
)

SPOOLMAN = Recipe(
    slug="spoolman",
    front="spoolman",
    services=(
        Service(
            name="spoolman",
            image="ghcr.io/donkie/spoolman:0.27.1",
            port=8000,
            volumes=(("data", "/home/app/.local/share/spoolman"),),
            memory_mb=256,
        ),
    ),
)

PRETIX = Recipe(
    slug="pretix",
    front="pretix",
    secrets=(
        Secret("DB_PASSWORD"),
        Secret("DJANGO_SECRET"),
    ),
    # Not confirmed: the first admin account is made in pretix's own screens; its setup steps were
    # not read.
    first_login=(
        "Open the address above and follow the setup steps to make the first admin account."
    ),
    services=(
        Service(
            name="pretix",
            image="pretix/standalone:2026.10.2",
            port=80,
            volumes=(("data", "/data"),),
            env=PRETIX_ENV,
            depends_on=("postgres", "redis"),
            memory_mb=1024,
        ),
        Service(
            name="postgres",
            image="postgres:17.12-alpine",
            env=(
                ("POSTGRES_USER", "pretix"),
                ("POSTGRES_DB", "pretix"),
                ("POSTGRES_PASSWORD", "{DB_PASSWORD}"),
            ),
            volumes=(("postgres-data", "/var/lib/postgresql/data"),),
            health=Health(
                ("pg_isready", "-U", "pretix", "-d", "pretix"),
                interval_s=10,
                timeout_s=5,
                retries=6,
            ),
            memory_mb=512,
        ),
        Service(
            name="redis",
            image="redis:7.4.12-alpine",
            volumes=(("redis-data", "/data"),),
            health=Health(("redis-cli", "ping"), interval_s=10, timeout_s=5, retries=6),
            memory_mb=256,
        ),
    ),
)

ECH0 = Recipe(
    slug="ech0",
    front="ech0",
    # Not confirmed: the first-run steps of Ech0 were not read, so the owner should check the first
    # visit.
    first_login="Open the address above and follow the first-run steps.",
    services=(
        Service(
            name="ech0",
            image="sn0wl1n/ech0:v6.1.0",
            port=6277,
            volumes=(("data", "/app/data"),),
            memory_mb=256,
        ),
    ),
)

PART_DB = Recipe(
    slug="part-db",
    front="part-db",
    secrets=(Secret("APP_SECRET"),),
    # Not confirmed: the admin password that Part-DB sets on its first start was not read.
    first_login="Open the address above and sign in as the admin user.",
    services=(
        Service(
            name="part-db",
            image="jbtronics/part-db1:v2.22.5",
            port=80,
            volumes=(
                ("uploads", "/var/www/html/uploads"),
                ("media", "/var/www/html/public/media"),
                ("var", "/var/www/html/var"),
            ),
            secrets=("APP_SECRET",),
            env=(
                ("APP_DEBUG", "0"),
                ("DB_AUTOMIGRATE", "true"),
            ),
            memory_mb=512,
        ),
    ),
)

DISCOUNT_BANDIT = Recipe(
    slug="discount-bandit",
    front="discount-bandit",
    secrets=(Secret("APP_KEY", "base64-32"),),
    # Not confirmed: the first-run steps of Discount Bandit were not read, so the owner should check
    # the first visit.
    first_login="Open the address above and follow the first-run steps.",
    services=(
        Service(
            name="discount-bandit",
            image="cybrarist/discount-bandit:v4.0.5",
            port=80,
            volumes=(
                ("database", "/app/database/sqlite"),
                ("logs", "/logs"),
            ),
            env=(
                ("APP_KEY", "base64:{APP_KEY}"),
                ("APP_URL", "{ADDRESS}"),
                ("ASSET_URL", "{ADDRESS}"),
                ("DB_CONNECTION", "sqlite"),
                ("DB_DATABASE", "/app/database/sqlite/database.sqlite"),
                ("APP_TIMEZONE", "UTC"),
                ("THEME_COLOR", "Red"),
                ("CRON", "*/5 * * * *"),
            ),
            memory_mb=512,
        ),
    ),
)

RECIPES: tuple[Recipe, ...] = (
    EVERSHOP,
    HOMEBOX,
    HI_EVENTS,
    SPOOLMAN,
    PRETIX,
    ECH0,
    PART_DB,
    DISCOUNT_BANDIT,
)
