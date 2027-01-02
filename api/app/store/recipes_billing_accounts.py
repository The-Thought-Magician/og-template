"""Install recipes for the billing and accounts group. See recipes.py and docs/store.md.

Each recipe follows the project's own compose file or install page, read at its newest release:
- ghostfolio/ghostfolio at 3.112.0: docker/docker-compose.yml and .env.example;
- we-promise/sure at v2026.12.31: compose.example.yml and docs/hosting/docker.md;
- actualbudget/actual at v26.12.0: packages/docs/docs/install/docker.md;
- ellite/wallos at v6.4.0: docker-compose.yaml;
- firefly-iii/docker (main, the project's Docker repository): docker-compose.yml, with the
  app's .env.example at v6.7.25.

Images are pinned to a tag that was listed on Docker Hub (ghostfolio, actual-server, wallos,
firefly, postgres, redis, mariadb and alpine). Sure's image is on GitHub's registry and its tag
follows the date pattern in the project's doc; that tag was not read from the registry
(not confirmed).
Firefly's database user and password names are MariaDB's own, since its .db.env file is not in the
repository (not confirmed).

Not written, each with its reason in the catalogue's `why`: Odoo, HyperSwitch, ERPNext, Lago,
grocy, Frappe HR, solidtime, Ever Gauzy and OctoBot.
"""

from app.store.recipe_types import Health, Recipe, Secret, Service

GHOSTFOLIO_DB_URL = "postgresql://user:{POSTGRES_PASSWORD}@{HOST:postgres}:5432/ghostfolio-db"

# Ghostfolio: the app, Postgres and Redis. Names and values follow the example .env file.
GHOSTFOLIO = Recipe(
    slug="ghostfolio",
    front="ghostfolio",
    secrets=(
        Secret("POSTGRES_PASSWORD"),
        Secret("REDIS_PASSWORD"),
        Secret("ACCESS_TOKEN_SALT"),
        Secret("JWT_SECRET_KEY"),
    ),
    first_login="Open the address above and create your account.",
    services=(
        Service(
            name="postgres",
            image="postgres:15.20-alpine",
            env=(("POSTGRES_DB", "ghostfolio-db"), ("POSTGRES_USER", "user")),
            secrets=("POSTGRES_PASSWORD",),
            volumes=(("postgres", "/var/lib/postgresql/data"),),
            health=Health(("pg_isready", "-d", "ghostfolio-db", "-U", "user")),
        ),
        Service(
            name="redis",
            image="redis:8.6.10-alpine",
            secrets=("REDIS_PASSWORD",),
            command=("sh", "-c", 'redis-server --requirepass "$REDIS_PASSWORD"'),
            health=Health(("sh", "-c", 'redis-cli --pass "$REDIS_PASSWORD" ping | grep PONG')),
        ),
        Service(
            name="ghostfolio",
            image="ghostfolio/ghostfolio:3.112.0",
            port=3333,
            secrets=("ACCESS_TOKEN_SALT", "JWT_SECRET_KEY", "REDIS_PASSWORD"),
            env=(
                ("DATABASE_URL", GHOSTFOLIO_DB_URL + "?connect_timeout=300"),
                ("REDIS_HOST", "{HOST:redis}"),
                ("REDIS_PORT", "6379"),
            ),
            depends_on=("postgres", "redis"),
            health=Health(("curl", "-f", "http://localhost:3333/api/v1/health")),
            memory_mb=1024,
        ),
    ),
)

SURE_DB_ENV = (("POSTGRES_USER", "sure_user"), ("POSTGRES_DB", "sure_production"))
SURE_RAILS_ENV = (
    ("SELF_HOSTED", "true"),
    ("RAILS_FORCE_SSL", "false"),
    ("RAILS_ASSUME_SSL", "false"),
    ("DB_HOST", "{HOST:db}"),
    ("DB_PORT", "5432"),
    ("REDIS_URL", "redis://{HOST:redis}:6379/1"),
)
SURE_IMAGE = "ghcr.io/we-promise/sure:2026.12.31"
SURE_SECRETS = ("SECRET_KEY_BASE", "POSTGRES_PASSWORD")

# Sure: the web app, its Sidekiq worker, Postgres and Redis. The example's check that guards an
# upgrade of an old Postgres volume is left out, since this is a new install with no old data.
SURE = Recipe(
    slug="sure",
    front="web",
    secrets=(
        # The doc suggests `openssl rand -hex 64`; this kind makes 32 bytes in hex
        # (not confirmed enough).
        Secret("SECRET_KEY_BASE", "hex-32"),
        Secret("POSTGRES_PASSWORD"),
    ),
    first_login="Open the address above and create your account.",
    services=(
        Service(
            name="db",
            image="postgres:18.7",
            env=SURE_DB_ENV,
            secrets=("POSTGRES_PASSWORD",),
            volumes=(("postgres-data", "/var/lib/postgresql"),),
            health=Health(
                ("pg_isready", "-U", "sure_user", "-d", "sure_production"),
                interval_s=5,
                timeout_s=3,
            ),
        ),
        Service(
            name="redis",
            image="redis:8.6.10",
            volumes=(("redis-data", "/data"),),
            health=Health(("redis-cli", "ping"), interval_s=5, timeout_s=3),
        ),
        Service(
            name="web",
            image=SURE_IMAGE,
            port=3000,
            volumes=(("app-storage", "/rails/storage"),),
            secrets=SURE_SECRETS,
            env=SURE_DB_ENV + SURE_RAILS_ENV,
            depends_on=("db", "redis"),
            memory_mb=1024,
        ),
        Service(
            name="worker",
            image=SURE_IMAGE,
            command=("bundle", "exec", "sidekiq"),
            volumes=(("app-storage", "/rails/storage"),),
            secrets=SURE_SECRETS,
            env=SURE_DB_ENV + SURE_RAILS_ENV,
            depends_on=("db", "redis"),
            memory_mb=1024,
        ),
    ),
)

# Actual: one server on port 5006 that keeps the budget files in /data, as its install page shows.
ACTUAL = Recipe(
    slug="actual",
    front="actual",
    first_login="Open the address above and follow the setup steps to make your budget.",
    services=(
        Service(
            name="actual",
            image="actualbudget/actual-server:26.12.0",
            port=5006,
            volumes=(("data", "/data"),),
        ),
    ),
)

# Wallos: one PHP app on SQLite, with its database and uploaded logos in two folders.
WALLOS = Recipe(
    slug="wallos",
    front="wallos",
    first_login="Open the address above and create your account.",
    services=(
        Service(
            name="wallos",
            image="bellamy/wallos:6.4.0",
            port=80,
            volumes=(("db", "/var/www/html/db"), ("logos", "/var/www/html/images/uploads/logos")),
        ),
    ),
)

# Firefly III: the app, MariaDB and a small cron container that calls the app's daily job. The cron
# container's install of tzdata is left out, so it needs no internet; TZ is set to UTC instead.
FIREFLY_IMAGE = "fireflyiii/core:version-6.7.25"
FIREFLY = Recipe(
    slug="firefly-iii",
    front="app",
    secrets=(
        Secret("APP_KEY", "key32"),
        Secret("STATIC_CRON_TOKEN", "key32"),
        Secret("MARIADB_PASSWORD"),
        Secret("MARIADB_ROOT_PASSWORD"),
    ),
    first_login="Open the address above and register your account.",
    services=(
        Service(
            name="db",
            image="mariadb:11.8.10",
            env=(("MARIADB_DATABASE", "firefly"), ("MARIADB_USER", "firefly")),
            secrets=("MARIADB_PASSWORD", "MARIADB_ROOT_PASSWORD"),
            volumes=(("db-data", "/var/lib/mysql"),),
            health=Health(
                ("sh", "-c", 'mariadb-admin ping -h 127.0.0.1 -u root -p"$MARIADB_ROOT_PASSWORD"'),
                interval_s=10,
            ),
        ),
        Service(
            name="app",
            image=FIREFLY_IMAGE,
            port=8080,
            volumes=(("upload", "/var/www/html/storage/upload"),),
            secrets=("APP_KEY", "STATIC_CRON_TOKEN"),
            env=(
                ("APP_URL", "{ADDRESS}"),
                ("TZ", "UTC"),
                ("SITE_OWNER", "mail@example.com"),
                ("TRUSTED_PROXIES", ""),
                ("DB_CONNECTION", "mysql"),
                ("DB_HOST", "{HOST:db}"),
                ("DB_PORT", "3306"),
                ("DB_DATABASE", "firefly"),
                ("DB_USERNAME", "firefly"),
                ("DB_PASSWORD", "{MARIADB_PASSWORD}"),
            ),
            depends_on=("db",),
            memory_mb=1024,
        ),
        Service(
            name="cron",
            image="alpine:3.23.8",
            secrets=("STATIC_CRON_TOKEN",),
            env=(("CRON_URL", "http://{HOST:app}:8080/api/v1/cron"), ("TZ", "UTC")),
            command=(
                "sh",
                "-c",
                'echo "0 3 * * * wget -qO- $CRON_URL/$STATIC_CRON_TOKEN; echo" | crontab - '
                "&& exec crond -f -L /dev/stdout",
            ),
            depends_on=("app",),
            memory_mb=128,
        ),
    ),
)

RECIPES: tuple[Recipe, ...] = (GHOSTFOLIO, SURE, ACTUAL, WALLOS, FIREFLY)
