"""Install recipes for the customers and support group. See recipes.py and docs/store.md.

Compose files read from the default branch of each repository:
- twentyhq/twenty: packages/twenty-docker/docker-compose.yml, with its .env.example;
- abhinavxd/libredesk: docker-compose.yml, with config.sample.toml;
- rustrak/rustrak: docker-compose.yml;
- relaticle/relaticle: compose.yml;
- aranticlabs/bugpin: docker-compose.yml.
Not written: frappe/helpdesk has only a development bench (docker/docker-compose.yml), and no
compose file was found in freescout-help-desk/freescout, RotherOSS/otobo or GitLab's glitchtip.

Each recipe follows the project's own compose file, read from its repository. Images are pinned to
a tag that was seen on the project's registry or in its release workflow. Where a compose file
used a bind mount, a host folder or a variable tag, the recipe uses a volume or a fixed tag instead.
"""

from app.store.recipe_types import ConfigFile, Health, Recipe, Secret, Service

TWENTY_IMAGE = "twentycrm/twenty:v2.77.0"
TWENTY_ENV = (
    ("NODE_PORT", "3000"),
    ("PG_DATABASE_URL", "postgres://postgres:{DB_PASSWORD}@{HOST:db}:5432/default"),
    ("SERVER_URL", "{ADDRESS}"),
    ("REDIS_URL", "redis://{HOST:redis}:6379"),
)

LIBREDESK_CONFIG = """\
# Copied from the project's config.sample.toml. Hosts and secrets are filled in at install.
[app]
log_level = "debug"
env = "dev"
check_updates = true
encryption_key = "{ENCRYPTION_KEY}"

[app.server]
address = "0.0.0.0:9000"
socket = ""
client_ip_header = ""
disable_secure_cookies = false
session_lifetime = "9h"
read_timeout = "60s"
write_timeout = "60s"
max_body_size = 104857600
read_buffer_size = 65536
keepalive_timeout = "10s"

[auth]
local_login_enabled = true

[upload]
provider = "fs"

[upload.fs]
upload_path = "uploads"
expiry = "1h"

[db]
host = "{HOST:db}"
port = 5432
user = "libredesk"
password = "{DB_PASSWORD}"
database = "libredesk"
ssl_mode = "disable"
max_open = 30
max_idle = 30
max_lifetime = "300s"

[redis]
address = "{HOST:redis}:6379"
user = ""
password = ""
db = 0
"""

RELATICLE_IMAGE = "ghcr.io/relaticle/relaticle:3.25.4"
RELATICLE_ENV = {
    "APP_NAME": "Relaticle",
    "APP_ENV": "production",
    "APP_KEY": "base64:{APP_KEY}",
    "APP_DEBUG": "false",
    "APP_URL": "{ADDRESS}",
    # Only the store's own address is a host the app answers to.
    "TRUSTED_HOSTS": "127.0.0.1",
    "LOG_CHANNEL": "stderr",
    "DB_CONNECTION": "pgsql",
    "DB_HOST": "{HOST:postgres}",
    "DB_PORT": "5432",
    "DB_DATABASE": "relaticle",
    "DB_USERNAME": "relaticle",
    "DB_PASSWORD": "{DB_PASSWORD}",
    "REDIS_HOST": "{HOST:redis}",
    "REDIS_PORT": "6379",
    "CACHE_STORE": "redis",
    "QUEUE_CONNECTION": "redis",
    "BROADCAST_CONNECTION": "reverb",
    "BROADCAST_REVERB_HOST": "{HOST:reverb}",
    "BROADCAST_REVERB_PORT": "8080",
    "BROADCAST_REVERB_SCHEME": "http",
    "REVERB_APP_SECRET": "{REVERB_APP_SECRET}",
    "REQUIRE_EMAIL_VERIFICATION": "true",
    "MAIL_MAILER": "log",
    "MAIL_FROM_ADDRESS": "hello@example.com",
    "MAIL_FROM_NAME": "Relaticle",
    "AUTORUN_ENABLED": "false",
}
RELATICLE_STORAGE = ("storage", "/var/www/html/storage/app")
RELATICLE_SECRETS = (
    Secret("APP_KEY", "base64-32"),
    Secret("DB_PASSWORD"),
    Secret("REVERB_APP_SECRET"),
)


def _relaticle_env(extra: dict[str, str]) -> tuple[tuple[str, str], ...]:
    return tuple((RELATICLE_ENV | extra).items())


TWENTY = Recipe(
    slug="twenty",
    front="server",
    secrets=(
        Secret("DB_PASSWORD"),
        Secret("ENCRYPTION_KEY", "base64-32"),
        Secret("APP_SECRET", "base64-32"),
    ),
    first_login="Open the address above to create your account.",
    services=(
        Service(
            name="db",
            image="postgres:16.16",
            env=(
                ("POSTGRES_DB", "default"),
                ("POSTGRES_USER", "postgres"),
                ("POSTGRES_PASSWORD", "{DB_PASSWORD}"),
            ),
            volumes=(("db-data", "/var/lib/postgresql/data"),),
            health=Health(
                ("pg_isready", "-U", "postgres", "-h", "localhost", "-d", "postgres"),
                interval_s=5,
                timeout_s=3,
                retries=10,
            ),
            memory_mb=512,
        ),
        Service(
            name="redis",
            image="redis:8.8.6",
            command=("--maxmemory-policy", "noeviction"),
            health=Health(("redis-cli", "ping"), interval_s=5, timeout_s=3, retries=10),
            memory_mb=256,
        ),
        Service(
            name="server",
            image=TWENTY_IMAGE,
            port=3000,
            volumes=(("local-data", "/app/packages/twenty-server/.local-storage"),),
            secrets=("ENCRYPTION_KEY", "APP_SECRET"),
            env=TWENTY_ENV,
            depends_on=("db", "redis"),
            health=Health(
                ("curl", "--fail", "http://localhost:3000/healthz"),
                interval_s=5,
                timeout_s=3,
                retries=10,
            ),
            memory_mb=1536,
            pids=512,
        ),
        Service(
            name="worker",
            image=TWENTY_IMAGE,
            volumes=(("local-data", "/app/packages/twenty-server/.local-storage"),),
            command=("yarn", "worker:prod"),
            secrets=("ENCRYPTION_KEY", "APP_SECRET"),
            env=TWENTY_ENV
            + (("DISABLE_DB_MIGRATIONS", "true"), ("DISABLE_CRON_JOBS_REGISTRATION", "true")),
            depends_on=("db", "server"),
            memory_mb=1024,
            pids=512,
        ),
    ),
)

LIBREDESK = Recipe(
    slug="libredesk",
    front="app",
    secrets=(
        Secret("DB_PASSWORD"),
        Secret("ENCRYPTION_KEY", "key32"),
        Secret("SYSTEM_PASSWORD"),
    ),
    first_login=(
        "Sign in as the system user. Its password was made at install and is kept sealed; "
        "the store cannot show it yet."
    ),
    services=(
        Service(
            name="app",
            image="libredesk/libredesk:v2.10.0",
            port=9000,
            volumes=(("uploads", "/libredesk/uploads"), ("config", "/libredesk/config")),
            env=(("LIBREDESK_SYSTEM_USER_PASSWORD", "{SYSTEM_PASSWORD}"),),
            command=(
                "sh",
                "-c",
                "./libredesk --install --idempotent-install --yes "
                "--config /libredesk/config/config.toml && "
                "./libredesk --upgrade --yes --config /libredesk/config/config.toml && "
                "./libredesk --config /libredesk/config/config.toml",
            ),
            depends_on=("db", "redis"),
            files=(ConfigFile("config", "config.toml", LIBREDESK_CONFIG),),
            memory_mb=768,
        ),
        Service(
            name="db",
            image="postgres:17.12-alpine",
            env=(
                ("POSTGRES_USER", "libredesk"),
                ("POSTGRES_DB", "libredesk"),
                ("POSTGRES_PASSWORD", "{DB_PASSWORD}"),
            ),
            volumes=(("postgres-data", "/var/lib/postgresql/data"),),
            health=Health(
                ("pg_isready", "-U", "libredesk", "-d", "libredesk"),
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

RUSTRAK = Recipe(
    slug="rustrak",
    front="server",
    secrets=(Secret("SESSION_SECRET_KEY", "hex-32"),),
    first_login="Open the address above and follow the first-run page.",
    services=(
        Service(
            name="server",
            image="rustrak/rustrak-server:v0.42.0",
            port=8080,
            volumes=(("data", "/data"),),
            env=(
                ("SESSION_SECRET_KEY", "{SESSION_SECRET_KEY}"),
                ("PUBLIC_URL", "{ADDRESS}"),
                ("RUSTRAK_METRICS", "off"),
            ),
            memory_mb=256,
        ),
    ),
)

RELATICLE = Recipe(
    slug="relaticle",
    front="app",
    secrets=RELATICLE_SECRETS,
    first_login=(
        "Open the address above and register. Mail is only written to the app's log, "
        "so the verification link is in that log, not in an inbox."
    ),
    services=(
        Service(
            name="postgres",
            image="postgres:17.12-alpine",
            env=(
                ("POSTGRES_DB", "relaticle"),
                ("POSTGRES_USER", "relaticle"),
                ("POSTGRES_PASSWORD", "{DB_PASSWORD}"),
            ),
            volumes=(("postgres", "/var/lib/postgresql/data"),),
            health=Health(
                ("pg_isready", "-U", "relaticle", "-d", "relaticle"),
                interval_s=10,
                timeout_s=5,
                retries=5,
            ),
            memory_mb=512,
        ),
        Service(
            name="redis",
            image="redis:7.4.12-alpine",
            command=("redis-server", "--appendonly", "yes"),
            volumes=(("redis", "/data"),),
            health=Health(("redis-cli", "ping"), interval_s=10, timeout_s=5, retries=5),
            memory_mb=256,
        ),
        Service(
            name="app",
            image=RELATICLE_IMAGE,
            port=8080,
            volumes=(RELATICLE_STORAGE,),
            env=_relaticle_env({"AUTORUN_ENABLED": "true", "AUTORUN_LARAVEL_MIGRATION": "true"}),
            depends_on=("postgres", "redis"),
            health=Health(("curl", "-f", "http://localhost:8080/up"), interval_s=30, retries=10),
            memory_mb=768,
        ),
        Service(
            name="horizon",
            image=RELATICLE_IMAGE,
            volumes=(RELATICLE_STORAGE,),
            command=("php", "/var/www/html/artisan", "horizon"),
            env=_relaticle_env({}),
            depends_on=("app",),
            health=Health(("healthcheck-horizon",)),
            memory_mb=384,
        ),
        Service(
            name="scheduler",
            image=RELATICLE_IMAGE,
            volumes=(RELATICLE_STORAGE,),
            command=("php", "/var/www/html/artisan", "schedule:work"),
            env=_relaticle_env({"RELATICLE_UPDATE_CHECK": "true"}),
            depends_on=("app",),
            health=Health(("healthcheck-schedule",)),
            memory_mb=256,
        ),
        Service(
            name="reverb",
            image=RELATICLE_IMAGE,
            command=(
                "php",
                "/var/www/html/artisan",
                "reverb:start",
                "--host=0.0.0.0",
                "--port=8080",
            ),
            env=_relaticle_env({}),
            depends_on=("app",),
            health=Health(("healthcheck-reverb",)),
            memory_mb=256,
        ),
    ),
)

BUGPIN = Recipe(
    slug="bugpin",
    front="bugpin",
    secrets=(Secret("ADMIN_PASSWORD"),),
    first_login=(
        "Sign in at the address above as admin@example.com. The first password was made at "
        "install and is kept sealed; the store cannot show it yet. BugPin asks for a new "
        "password after the first sign-in."
    ),
    services=(
        Service(
            name="bugpin",
            image="registry.arantic.cloud/bugpin/bugpin:1.3.2",
            port=7300,
            volumes=(("data", "/data"),),
            env=(
                ("LOG_LEVEL", "info"),
                ("TRUST_PROXY", "false"),
                ("ADMIN_EMAIL", "admin@example.com"),
                ("ADMIN_PASSWORD", "{ADMIN_PASSWORD}"),
            ),
            health=Health(
                ("wget", "-q", "-O", "/dev/null", "http://localhost:7300/health"),
                interval_s=30,
                timeout_s=3,
                retries=3,
            ),
            memory_mb=256,
        ),
    ),
)

RECIPES: tuple[Recipe, ...] = (TWENTY, LIBREDESK, RUSTRAK, RELATICLE, BUGPIN)
