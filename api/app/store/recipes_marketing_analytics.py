"""Install recipes for the marketing analytics group. See recipes.py and docs/store.md.

Each recipe follows the app's own compose file or install notes, read at its newest release:
- Metabase v0.66.4, https://github.com/metabase/metabase:
  docs/installation-and-operation/running-metabase-on-docker.md and its Postgres settings
  (MB_DB_*); the image is metabase/metabase:v0.66.4 on Docker Hub.
- Postiz v2.33.0, https://github.com/gitroomhq/postiz-app: docker-compose.yaml and
  dynamicconfig/development-sql.yaml; the image is ghcr.io/gitroomhq/postiz-app:v2.33.0.
- Umami v3.5.1, https://github.com/umami-software/umami: docker-compose.yml; the image is
  ghcr.io/umami-software/umami:3.5.1.
- Redash 26.9.0, https://github.com/getredash/redash: the images redash/redash:26.9.0, with
  https://github.com/getredash/setup data/compose.yaml and setup.sh from its master branch, since
  the setup repository names no release.
- Listmonk v7.0.0-beta.3, https://github.com/knadh/listmonk: docker-compose.yml; GitHub marks this
  beta as the newest release, so the owner should check it before a real install.
- Flagsmith v2.304.0, https://github.com/flagsmith/flagsmith: docker-compose.yml and the root
  Dockerfile, whose commands migrate-and-serve and run-task-processor are used; the image is
  docker.flagsmith.com/flagsmith/flagsmith:2.304.0.
- Flipt v2.14.3, https://github.com/flipt-io/flipt: README and build/Dockerfile; the image is the
  ghcr.io mirror, ghcr.io/flipt-io/flipt:v2.14.3, of docker.flipt.io/flipt/flipt.

Every image is pinned to a tag that was checked on its registry with a manifest request (nothing was
pulled). Secrets are made at install. Unconfirmed points are marked "Not confirmed" in the comments.
"""

from app.store.recipe_types import Health, Recipe, Secret, Service

# Postiz: its Elasticsearch and Temporal web UI are left out, and Temporal keeps its visibility
# data in Postgres (ENABLE_ES=false). Not confirmed: Postiz does not need advanced search
# attributes.
# Temporal's own dynamic config file from the repository is left out, so its defaults apply.

METABASE_ENV = (
    ("MB_DB_TYPE", "postgres"),
    ("MB_DB_DBNAME", "metabase"),
    ("MB_DB_PORT", "5432"),
    ("MB_DB_USER", "metabase"),
    ("MB_DB_PASS", "{DB_PASSWORD}"),
    ("MB_DB_HOST", "{HOST:postgres}"),
)

POSTIZ_ENV = (
    ("MAIN_URL", "{ADDRESS}"),
    ("FRONTEND_URL", "{ADDRESS}"),
    ("NEXT_PUBLIC_BACKEND_URL", "{ADDRESS}/api"),
    ("JWT_SECRET", "{JWT_SECRET}"),
    (
        "DATABASE_URL",
        "postgresql://postiz-user:{DB_PASSWORD}@{HOST:postiz-postgres}:5432/postiz-db-local",
    ),
    ("REDIS_URL", "redis://{HOST:postiz-redis}:6379"),
    ("BACKEND_INTERNAL_URL", "http://localhost:3000"),
    ("TEMPORAL_ADDRESS", "{HOST:temporal}:7233"),
    ("IS_GENERAL", "true"),
    ("DISABLE_REGISTRATION", "false"),
    ("STORAGE_PROVIDER", "local"),
    ("UPLOAD_DIRECTORY", "/uploads"),
    ("NEXT_PUBLIC_UPLOAD_DIRECTORY", "/uploads"),
    ("API_LIMIT", "30"),
    ("FEE_AMOUNT", "0.05"),
    ("NX_ADD_PLUGINS", "false"),
)

REDASH_ENV = (
    ("REDASH_DATABASE_URL", "postgresql://postgres:{DB_PASSWORD}@{HOST:postgres}/postgres"),
    ("REDASH_REDIS_URL", "redis://{HOST:redis}:6379/0"),
    ("REDASH_COOKIE_SECRET", "{REDASH_COOKIE_SECRET}"),
    ("REDASH_SECRET_KEY", "{REDASH_SECRET_KEY}"),
    ("REDASH_LOG_LEVEL", "INFO"),
    ("REDASH_ENFORCE_CSRF", "true"),
    ("REDASH_GUNICORN_TIMEOUT", "60"),
)

LISTMONK_ENV = (
    ("LISTMONK_app__address", "0.0.0.0:9000"),
    ("LISTMONK_db__user", "listmonk"),
    ("LISTMONK_db__password", "{DB_PASSWORD}"),
    ("LISTMONK_db__database", "listmonk"),
    ("LISTMONK_db__host", "{HOST:db}"),
    ("LISTMONK_db__port", "5432"),
    ("LISTMONK_db__ssl_mode", "disable"),
    ("LISTMONK_db__max_open", "25"),
    ("LISTMONK_db__max_idle", "25"),
    ("LISTMONK_db__max_lifetime", "300s"),
    ("LISTMONK_ADMIN_USER", "admin"),
    ("LISTMONK_ADMIN_PASSWORD", "{ADMIN_PASSWORD}"),
    ("TZ", "Etc/UTC"),
)

FLAGSMITH_ENV = (
    ("DATABASE_URL", "postgresql://postgres:{DB_PASSWORD}@{HOST:postgres}:5432/flagsmith"),
    ("USE_POSTGRES_FOR_ANALYTICS", "true"),
    ("ENVIRONMENT", "production"),
    ("DJANGO_ALLOWED_HOSTS", "127.0.0.1,localhost"),
    ("DJANGO_SECRET_KEY", "{DJANGO_SECRET_KEY}"),
    ("WAREHOUSE_CREDENTIALS_SECRET", "{WAREHOUSE_CREDENTIALS_SECRET}"),
    ("FLAGSMITH_FRONTEND_URL", "{ADDRESS}"),
    ("TASK_RUN_METHOD", "TASK_PROCESSOR"),
)

METABASE = Recipe(
    slug="metabase",
    front="metabase",
    secrets=(
        Secret("DB_PASSWORD"),
        Secret("MB_ENCRYPTION_SECRET_KEY"),
    ),
    first_login="Open the address above and finish the setup page, which makes the first account.",
    services=(
        Service(
            name="postgres",
            image="postgres:17.12-alpine",
            env=(
                ("POSTGRES_DB", "metabase"),
                ("POSTGRES_USER", "metabase"),
                ("POSTGRES_PASSWORD", "{DB_PASSWORD}"),
            ),
            volumes=(("postgres-data", "/var/lib/postgresql/data"),),
            health=Health(
                ("pg_isready", "-U", "metabase", "-d", "metabase"),
                interval_s=10,
                timeout_s=5,
                retries=6,
            ),
            memory_mb=512,
        ),
        Service(
            name="metabase",
            image="metabase/metabase:v0.66.4",
            port=3000,
            secrets=("MB_ENCRYPTION_SECRET_KEY",),
            env=METABASE_ENV,
            depends_on=("postgres",),
            memory_mb=1536,
        ),
    ),
)

POSTIZ = Recipe(
    slug="postiz",
    front="postiz",
    secrets=(
        Secret("JWT_SECRET"),
        Secret("DB_PASSWORD"),
        Secret("TEMPORAL_PASSWORD"),
    ),
    first_login="Open the address above and create the first account.",
    services=(
        Service(
            name="postiz",
            image="ghcr.io/gitroomhq/postiz-app:v2.33.0",
            port=5000,
            volumes=(("config", "/config/"), ("uploads", "/uploads/")),
            env=POSTIZ_ENV,
            depends_on=("postiz-postgres", "postiz-redis", "temporal"),
            memory_mb=1024,
        ),
        Service(
            name="postiz-postgres",
            image="postgres:17.12-alpine",
            env=(
                ("POSTGRES_USER", "postiz-user"),
                ("POSTGRES_DB", "postiz-db-local"),
                ("POSTGRES_PASSWORD", "{DB_PASSWORD}"),
            ),
            volumes=(("postiz-db", "/var/lib/postgresql/data"),),
            health=Health(
                ("pg_isready", "-U", "postiz-user", "-d", "postiz-db-local"),
                interval_s=10,
                timeout_s=3,
                retries=6,
            ),
            memory_mb=512,
        ),
        Service(
            name="postiz-redis",
            image="redis:7.2",
            volumes=(("redis-data", "/data"),),
            health=Health(("redis-cli", "ping"), interval_s=10, timeout_s=3, retries=6),
            memory_mb=256,
        ),
        Service(
            name="temporal-postgresql",
            image="postgres:16.16",
            env=(
                ("POSTGRES_USER", "temporal"),
                ("POSTGRES_PASSWORD", "{TEMPORAL_PASSWORD}"),
            ),
            volumes=(("temporal-db", "/var/lib/postgresql/data"),),
            health=Health(("pg_isready", "-U", "temporal"), interval_s=10, timeout_s=5, retries=6),
            memory_mb=512,
        ),
        Service(
            name="temporal",
            image="temporalio/auto-setup:1.28.1",
            env=(
                ("DB", "postgres12"),
                ("DB_PORT", "5432"),
                ("POSTGRES_USER", "temporal"),
                ("POSTGRES_PWD", "{TEMPORAL_PASSWORD}"),
                ("POSTGRES_SEEDS", "{HOST:temporal-postgresql}"),
                ("ENABLE_ES", "false"),
                ("TEMPORAL_NAMESPACE", "default"),
            ),
            depends_on=("temporal-postgresql",),
            memory_mb=512,
        ),
    ),
)

UMAMI = Recipe(
    slug="umami",
    front="umami",
    secrets=(
        Secret("DB_PASSWORD"),
        Secret("APP_SECRET", "hex-32"),
        Secret("TWO_FACTOR_ENCRYPTION_KEY", "hex-32"),
    ),
    first_login=(
        "Sign in as admin with Umami's default password, then change it at once. "
        "Not confirmed: the default comes from Umami's own docs, which were not read."
    ),
    services=(
        Service(
            name="umami",
            image="ghcr.io/umami-software/umami:3.5.1",
            port=3000,
            secrets=("APP_SECRET", "TWO_FACTOR_ENCRYPTION_KEY"),
            env=(("DATABASE_URL", "postgresql://umami:{DB_PASSWORD}@{HOST:db}:5432/umami"),),
            depends_on=("db",),
            health=Health(
                ("curl", "-f", "http://localhost:3000/api/heartbeat"),
                interval_s=10,
                timeout_s=5,
                retries=10,
            ),
            memory_mb=512,
        ),
        Service(
            name="db",
            image="postgres:15.5-alpine",
            env=(
                ("POSTGRES_DB", "umami"),
                ("POSTGRES_USER", "umami"),
                ("POSTGRES_PASSWORD", "{DB_PASSWORD}"),
            ),
            volumes=(("db-data", "/var/lib/postgresql/data"),),
            health=Health(
                ("pg_isready", "-U", "umami", "-d", "umami"),
                interval_s=10,
                timeout_s=5,
                retries=6,
            ),
            memory_mb=512,
        ),
    ),
)

REDASH = Recipe(
    slug="redash",
    front="server",
    secrets=(
        Secret("DB_PASSWORD"),
        Secret("REDASH_COOKIE_SECRET"),
        Secret("REDASH_SECRET_KEY"),
    ),
    first_login="Open the address above and create the first admin account.",
    services=(
        Service(
            name="postgres",
            image="pgautoupgrade/pgautoupgrade:17-alpine",
            env=(("POSTGRES_PASSWORD", "{DB_PASSWORD}"),),
            volumes=(("postgres-data", "/var/lib/postgresql/data"),),
            health=Health(("pg_isready", "-U", "postgres"), interval_s=10, timeout_s=5, retries=6),
            memory_mb=512,
        ),
        Service(
            name="redis",
            image="redis:7.4.12-alpine",
            health=Health(("redis-cli", "ping"), interval_s=10, timeout_s=5, retries=6),
            memory_mb=256,
        ),
        Service(
            # The store's own command runs create_tables first, as the setup script does once.
            # Not confirmed: create_tables keeps existing tables when it runs again.
            name="server",
            image="redash/redash:26.9.0",
            port=5000,
            env=REDASH_ENV,
            command=(
                "sh",
                "-c",
                "/app/manage.py database create_tables && exec /app/bin/docker-entrypoint server",
            ),
            depends_on=("postgres", "redis"),
            health=Health(("curl", "-f", "http://localhost:5000/ping"), interval_s=10, retries=10),
            memory_mb=1024,
        ),
        Service(
            name="scheduler",
            image="redash/redash:26.9.0",
            env=REDASH_ENV,
            command=("scheduler",),
            depends_on=("server",),
            memory_mb=384,
        ),
        Service(
            name="worker",
            image="redash/redash:26.9.0",
            env=REDASH_ENV
            + (
                ("QUEUES", "scheduled_queries,schemas,queries,periodic,emails,default"),
                ("WORKERS_COUNT", "2"),
            ),
            command=("worker",),
            depends_on=("server",),
            memory_mb=768,
        ),
    ),
)

LISTMONK = Recipe(
    slug="listmonk",
    front="app",
    secrets=(
        Secret("DB_PASSWORD"),
        Secret("ADMIN_PASSWORD"),
    ),
    first_login=(
        "Sign in as admin with the password made at install; the store cannot show it yet."
    ),
    services=(
        Service(
            name="app",
            image="listmonk/listmonk:v7.0.0-beta.3",
            port=9000,
            volumes=(("uploads", "/listmonk/uploads"),),
            env=LISTMONK_ENV,
            # Install and upgrade run on each start; both skip what is already done.
            command=(
                "sh",
                "-c",
                "./listmonk --install --idempotent --yes --config '' && "
                "./listmonk --upgrade --yes --config '' && ./listmonk --config ''",
            ),
            depends_on=("db",),
            memory_mb=512,
        ),
        Service(
            name="db",
            image="postgres:17.12-alpine",
            env=(
                ("POSTGRES_USER", "listmonk"),
                ("POSTGRES_DB", "listmonk"),
                ("POSTGRES_PASSWORD", "{DB_PASSWORD}"),
            ),
            volumes=(("db-data", "/var/lib/postgresql/data"),),
            health=Health(
                ("pg_isready", "-U", "listmonk", "-d", "listmonk"),
                interval_s=10,
                timeout_s=5,
                retries=6,
            ),
            memory_mb=512,
        ),
    ),
)

FLAGSMITH = Recipe(
    slug="flagsmith",
    front="flagsmith",
    secrets=(
        Secret("DB_PASSWORD"),
        Secret("DJANGO_SECRET_KEY"),
        Secret("WAREHOUSE_CREDENTIALS_SECRET"),
    ),
    first_login="Open the address above and create the first account.",
    services=(
        Service(
            name="postgres",
            image="postgres:15.5-alpine",
            env=(
                ("POSTGRES_DB", "flagsmith"),
                ("POSTGRES_PASSWORD", "{DB_PASSWORD}"),
            ),
            volumes=(("pgdata", "/var/lib/postgresql/data"),),
            health=Health(
                ("pg_isready", "-d", "flagsmith", "-U", "postgres"),
                interval_s=5,
                timeout_s=3,
                retries=10,
            ),
            memory_mb=512,
        ),
        Service(
            # The image's own command migrates the database, then serves the API and screens.
            name="flagsmith",
            image="docker.flagsmith.com/flagsmith/flagsmith:2.304.0",
            port=8000,
            env=FLAGSMITH_ENV,
            command=("migrate-and-serve",),
            depends_on=("postgres",),
            memory_mb=768,
        ),
        Service(
            name="flagsmith-task-processor",
            image="docker.flagsmith.com/flagsmith/flagsmith:2.304.0",
            env=FLAGSMITH_ENV,
            command=("run-task-processor",),
            depends_on=("flagsmith",),
            memory_mb=512,
        ),
    ),
)

FLIPT = Recipe(
    slug="flipt",
    front="flipt",
    services=(
        Service(
            name="flipt",
            image="ghcr.io/flipt-io/flipt:v2.14.3",
            port=8080,
            volumes=(("data", "/var/opt/flipt"),),
            memory_mb=256,
        ),
    ),
)

RECIPES: tuple[Recipe, ...] = (
    METABASE,
    POSTIZ,
    UMAMI,
    REDASH,
    LISTMONK,
    FLAGSMITH,
    FLIPT,
)
