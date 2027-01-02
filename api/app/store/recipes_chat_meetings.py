"""Install recipes for the chat and meetings group. See recipes.py and docs/store.md.

Each recipe follows the project's own compose file or install page at its newest release tag.
Images are pinned to a tag that was seen on Docker Hub or on GitHub's container registry.

Written from the project's files:
- ntfy (binwiederhier/ntfy, v2.41.0): docker-compose.yml and Dockerfile;
  image binwiederhier/ntfy:v2.41.0.
- Apprise API (caronc/apprise-api, v2.5.0): docker-compose.yml and .env.example;
  image caronc/apprise:2.5.0.
- Gotify (gotify/server, v3.2.0): gotify-server.env.example and Dockerfile;
  image gotify/server:3.2.0.
- Answer (apache/answer, v2.0.4): docker-compose.yaml and .env.example;
  image apache/answer:2.0.4.
- Centrifugo (centrifugal/centrifugo, v6.11.0): Dockerfile and internal/config/config.go for the
  CENTRIFUGO_ variable prefix; image centrifugo/centrifugo:v6.11.0. Its compose file is a test rig,
  so only the image and its variables are used.
- Misskey (misskey-dev/misskey, 2026.12.1): compose_example.yml and .config/docker_example.yml;
  image misskey/misskey:2026.12.1, with the database and cache images of its compose file.

Not written, each for the reason in one line:
- Discourse: its only supported install is a separate launcher that starts containers on the host.
- Novu (v3.23.0 images, ghcr.io/novuhq/novu): its dashboard runs in the browser and must reach the
  API and the websocket service at their own addresses. The store gives an app a second address, so
  one of these two would have no address of its own. Not written until the owner decides.
- Jitsi Meet: its video needs a UDP port that the store does not publish.
- OpenWA: its compose file starts containers through the Docker socket.
- NodeBB: its compose file builds the image from source; its only image line is commented out and
  not pinned (ghcr.io/nodebb/nodebb:latest), so no published image with a tag was confirmed.
- Lemmy: its compose file builds the server from source (from docker/Dockerfile); the UI image is
  only named nightly, and no pinned published server image was confirmed.
- Fluxer: its repository has no self-host compose file.
"""

from app.store.recipe_types import ConfigFile, Health, Recipe, Secret, Service

NTFY = Recipe(
    slug="ntfy",
    services=(
        Service(
            name="ntfy",
            image="binwiederhier/ntfy:v2.41.0",
            port=80,
            command=("serve",),
            volumes=(("cache", "/var/cache/ntfy"), ("etc", "/etc/ntfy")),
            env=(
                ("NTFY_BASE_URL", "{ADDRESS}"),
                ("NTFY_CACHE_FILE", "/var/cache/ntfy/cache.db"),
            ),
            memory_mb=256,
        ),
    ),
    front="ntfy",
    first_login=(
        "Open the app in the browser and choose a topic name; with the default settings anyone who "
        "can reach it on this machine can read and send messages."
    ),
)

APPRISE = Recipe(
    slug="apprise",
    services=(
        Service(
            name="apprise",
            image="caronc/apprise:2.5.0",
            port=8000,
            volumes=(("config", "/config"), ("plugin", "/plugin"), ("attach", "/attach")),
            env=(
                ("APPRISE_STATEFUL_MODE", "simple"),
                ("APPRISE_WORKER_COUNT", "1"),
                ("APPRISE_DEFAULT_FORMAT", "text"),
            ),
            memory_mb=256,
        ),
    ),
    front="apprise",
    first_login=(
        "Open the app in the browser, add the notification addresses you use, and send a test "
        "message."
    ),
)

GOTIFY = Recipe(
    slug="gotify",
    services=(
        Service(
            name="gotify",
            image="gotify/server:3.2.0",
            port=80,
            volumes=(("data", "/app/data"),),
            env=(
                ("GOTIFY_DEFAULTUSER_NAME", "admin"),
                ("GOTIFY_DEFAULTUSER_PASS", "{ADMIN_PASSWORD}"),
            ),
            memory_mb=256,
        ),
    ),
    front="gotify",
    secrets=(Secret(name="ADMIN_PASSWORD"),),
    first_login=(
        "Sign in as admin with the password made at install; the store keeps it sealed and cannot "
        "show it yet."
    ),
)

ANSWER = Recipe(
    slug="answer",
    services=(
        Service(
            name="answer",
            image="apache/answer:2.0.4",
            port=80,
            volumes=(("data", "/data"),),
            memory_mb=256,
        ),
    ),
    front="answer",
    first_login=(
        "Open the app in the browser and finish the setup form; choose SQLite so the data stays "
        "in its volume."
    ),
)

CENTRIFUGO = Recipe(
    slug="centrifugo",
    services=(
        Service(
            name="centrifugo",
            image="centrifugo/centrifugo:v6.11.0",
            port=8000,
            env=(
                ("CENTRIFUGO_CLIENT_TOKEN_HMAC_SECRET_KEY", "{TOKEN_KEY}"),
                ("CENTRIFUGO_HTTP_API_KEY", "{API_KEY}"),
            ),
            memory_mb=256,
        ),
    ),
    front="centrifugo",
    secrets=(Secret(name="TOKEN_KEY"), Secret(name="API_KEY")),
    first_login=(
        "The token key and the API key were made at install and are kept sealed; the store cannot "
        "show them yet."
    ),
)

MISSKEY_CONFIG = """\
# Written at install. The names follow the project's docker_example.yml.
url: "{ADDRESS}/"
port: 3000
id: "aidx"
db:
  host: "{HOST:db}"
  port: 5432
  db: misskey
  user: misskey
  pass: "{DB_PASSWORD}"
redis:
  host: "{HOST:redis}"
  port: 6379
"""

MISSKEY = Recipe(
    slug="misskey",
    services=(
        Service(
            name="db",
            image="postgres:18.1-alpine",
            volumes=(("db", "/var/lib/postgresql"),),
            env=(
                ("POSTGRES_USER", "misskey"),
                ("POSTGRES_DB", "misskey"),
                ("POSTGRES_PASSWORD", "{DB_PASSWORD}"),
            ),
            health=Health(command=("pg_isready", "-U", "misskey", "-d", "misskey")),
            memory_mb=512,
        ),
        Service(
            name="redis",
            image="redis:8.2-alpine",
            volumes=(("redis", "/data"),),
            health=Health(command=("redis-cli", "ping")),
            memory_mb=256,
        ),
        Service(
            name="web",
            image="misskey/misskey:2026.12.1",
            port=3000,
            volumes=(("config", "/misskey/.config"), ("files", "/misskey/files")),
            depends_on=("db", "redis"),
            files=(ConfigFile(volume="config", path="default.yml", content=MISSKEY_CONFIG),),
            memory_mb=1024,
        ),
    ),
    front="web",
    secrets=(Secret(name="DB_PASSWORD"),),
    first_login=(
        "Open the app in the browser and create the first account; the store does not set one for "
        "you."
    ),
)

RECIPES: tuple[Recipe, ...] = (NTFY, APPRISE, GOTIFY, ANSWER, CENTRIFUGO, MISSKEY)
