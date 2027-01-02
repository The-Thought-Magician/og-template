"""Install recipes for the projects, docs and tables group. See recipes.py and docs/store.md.

Each recipe follows the project's own compose file or install page at its newest release tag.
Images are pinned to a tag that was seen on Docker Hub or on GitHub's container registry.

Written from the project's files:
- Stirling-PDF (Stirling-Tools/Stirling-PDF, v3.6.3): docker/compose/docker-compose.yml, which
  builds from source, so the published image frooodle/s-pdf:3.6.3 is used at the same release.
- Memos (usememos/memos, 26.11.3): the run command in README.md; image neosmemo/memos:26.11.3.
- Gitea (go-gitea/gitea, v29.0.0): Dockerfile.rootless; image gitea/gitea:29.0.0-rootless,
  with its settings in app.ini, as the rootless image reads them from /etc/gitea.
- Paperless-ngx (paperless-ngx/paperless-ngx, v3.6.3): docker/compose/docker-compose.postgres.yml
  and docker-compose.env; image ghcr.io/paperless-ngx/paperless-ngx:3.6.3. The consume and
  export folders are volumes here, not folders on the host.
- SiYuan (siyuan-note/siyuan, v3.9.1): README.md for the run options and Dockerfile;
  image b3log/siyuan:v3.9.1.
- TriliumNext (TriliumNext/Trilium, v0.109.1): docker-compose.yml;
  image triliumnext/trilium:v0.109.1.
- Wiki.js (Requarks/wiki, 3.15.0): backend/core/config.ts for CONFIG_FILE and the config file,
  and config.sample.yml; image requarks/wiki:3.15.0.
- Super Productivity (super-productivity/super-productivity, v21.0.0): Dockerfile;
  image johannesjo/super-productivity:v21.0.0. Its compose file is a test rig, so it is not used.
- DrawDB (drawdb-io/drawdb, v1.9.0): Dockerfile; image ghcr.io/drawdb-io/drawdb:v1.9.0.
  Its compose file runs a development server from source, so it is not used.
- ChartDB (chartdb/chartdb, v1.21.0): Dockerfile; image ghcr.io/chartdb/chartdb:1.21.0.
- Docmost (docmost/docmost, v0.99.0): docker-compose.yml and .env.example;
  image docmost/docmost:0.99.0.

Not written, each for the reason in one line:
- AppFlowy: its cloud needs ten services, and the store runs at most eight.
- Plane: its community compose file has sixteen services, and the store runs at most eight.
- Huly: its self-host compose file has about sixteen services, and the store runs at most eight.
"""

from app.store.recipe_types import ConfigFile, Health, Recipe, Secret, Service

STIRLING = Recipe(
    slug="stirling-pdf",
    services=(
        Service(
            name="stirling",
            image="frooodle/s-pdf:3.6.3",
            port=8080,
            volumes=(
                ("tessdata", "/usr/share/tessdata"),
                ("config", "/configs"),
                ("logs", "/logs"),
            ),
            env=(
                ("SECURITY_ENABLELOGIN", "false"),
                ("SYSTEM_DEFAULTLOCALE", "en-US"),
            ),
            cpus=2.0,
            memory_mb=1536,
            pids=512,
            disk_mb=4096,
        ),
    ),
    front="stirling",
    first_login=(
        "Open the app in the browser; sign-in is off, so anyone who can reach it on this machine "
        "can use every tool."
    ),
)

MEMOS = Recipe(
    slug="memos",
    services=(
        Service(
            name="memos",
            image="neosmemo/memos:26.11.3",
            port=5230,
            volumes=(("data", "/var/opt/memos"),),
            memory_mb=256,
        ),
    ),
    front="memos",
    first_login="Open the app in the browser and create the first account.",
)

GITEA_CONFIG = """\
# Written at install. Gitea reads this file from /etc/gitea/app.ini in the rootless image.
APP_NAME = Gitea
[server]
ROOT_URL = {ADDRESS}/
HTTP_PORT = 3000
DISABLE_SSH = true
START_SSH_SERVER = false
[database]
DB_TYPE = sqlite3
PATH = /var/lib/gitea/data/gitea.db
[security]
INSTALL_LOCK = true
SECRET_KEY = {SECRET_KEY}
INTERNAL_TOKEN = {INTERNAL_TOKEN}
[repository]
ROOT = /var/lib/gitea/git/repositories
[log]
MODE = console
"""

GITEA = Recipe(
    slug="gitea",
    services=(
        Service(
            name="gitea",
            image="gitea/gitea:29.0.0-rootless",
            port=3000,
            volumes=(("data", "/var/lib/gitea"), ("config", "/etc/gitea")),
            files=(ConfigFile(volume="config", path="app.ini", content=GITEA_CONFIG),),
            memory_mb=512,
        ),
    ),
    front="gitea",
    secrets=(Secret(name="SECRET_KEY"), Secret(name="INTERNAL_TOKEN")),
    first_login="Open the app in the browser and register the first account.",
)

PAPERLESS = Recipe(
    slug="paperless-ngx",
    services=(
        Service(
            name="broker",
            image="valkey/valkey:9.0-alpine",
            volumes=(("broker", "/data"),),
            health=Health(command=("valkey-cli", "ping")),
            memory_mb=128,
        ),
        Service(
            name="db",
            image="postgres:18.1",
            volumes=(("db", "/var/lib/postgresql"),),
            env=(
                ("POSTGRES_DB", "paperless"),
                ("POSTGRES_USER", "paperless"),
                ("POSTGRES_PASSWORD", "{DB_PASSWORD}"),
            ),
            health=Health(command=("pg_isready", "-U", "paperless", "-d", "paperless")),
            memory_mb=512,
        ),
        Service(
            name="webserver",
            image="ghcr.io/paperless-ngx/paperless-ngx:3.6.3",
            port=8000,
            volumes=(
                ("data", "/usr/src/paperless/data"),
                ("media", "/usr/src/paperless/media"),
                ("export", "/usr/src/paperless/export"),
                ("consume", "/usr/src/paperless/consume"),
            ),
            env=(
                ("PAPERLESS_REDIS", "redis://{HOST:broker}:6379"),
                ("PAPERLESS_DBENGINE", "postgresql"),
                ("PAPERLESS_DBHOST", "{HOST:db}"),
                ("PAPERLESS_DBNAME", "paperless"),
                ("PAPERLESS_DBUSER", "paperless"),
                ("PAPERLESS_DBPASS", "{DB_PASSWORD}"),
                ("PAPERLESS_SECRET_KEY", "{SECRET_KEY}"),
                ("PAPERLESS_URL", "{ADDRESS}"),
                ("PAPERLESS_ADMIN_USER", "admin"),
                ("PAPERLESS_ADMIN_PASSWORD", "{ADMIN_PASSWORD}"),
            ),
            depends_on=("db", "broker"),
            memory_mb=2048,
            cpus=2.0,
        ),
    ),
    front="webserver",
    secrets=(
        Secret(name="DB_PASSWORD"),
        Secret(name="SECRET_KEY"),
        Secret(name="ADMIN_PASSWORD"),
    ),
    first_login=(
        "Sign in as admin with the password made at install; the store keeps it sealed and cannot "
        "show it yet."
    ),
)

SIYUAN = Recipe(
    slug="siyuan",
    services=(
        Service(
            name="siyuan",
            image="b3log/siyuan:v3.9.1",
            port=6806,
            command=("serve",),
            volumes=(("workspace", "/siyuan/workspace"),),
            env=(
                ("SIYUAN_WORKSPACE_PATH", "/siyuan/workspace"),
                ("SIYUAN_ACCESS_AUTH_CODE", "{ACCESS_CODE}"),
            ),
            memory_mb=512,
        ),
    ),
    front="siyuan",
    secrets=(Secret(name="ACCESS_CODE"),),
    first_login=(
        "Open the app in the browser and enter the lock screen code made at install; the store "
        "keeps it sealed and cannot show it yet."
    ),
)

TRILIUM = Recipe(
    slug="triliumnext-notes",
    services=(
        Service(
            name="trilium",
            image="triliumnext/trilium:v0.109.1",
            port=8080,
            volumes=(("data", "/home/node/trilium-data"),),
            memory_mb=512,
        ),
    ),
    front="trilium",
    first_login="Open the app in the browser and set the password on the first visit.",
)

WIKI_CONFIG = """\
# Written at install. Wiki.js reads this file through CONFIG_FILE and merges it with its base.yml.
port: 3000
bindIP: 0.0.0.0
db:
  host: "{HOST:db}"
  port: 5432
  user: wiki
  pass: "{DB_PASSWORD}"
  db: wiki
  schema: wiki
  ssl: false
"""

WIKI = Recipe(
    slug="wiki.js",
    services=(
        Service(
            name="db",
            image="postgres:18.1-alpine",
            volumes=(("db", "/var/lib/postgresql"),),
            env=(
                ("POSTGRES_DB", "wiki"),
                ("POSTGRES_USER", "wiki"),
                ("POSTGRES_PASSWORD", "{DB_PASSWORD}"),
            ),
            health=Health(command=("pg_isready", "-U", "wiki", "-d", "wiki")),
            memory_mb=512,
        ),
        Service(
            name="wiki",
            image="requarks/wiki:3.15.0",
            port=3000,
            volumes=(("config", "/wiki-config"),),
            env=(("CONFIG_FILE", "/wiki-config/config.yml"),),
            depends_on=("db",),
            files=(ConfigFile(volume="config", path="config.yml", content=WIKI_CONFIG),),
            memory_mb=512,
        ),
    ),
    front="wiki",
    secrets=(Secret(name="DB_PASSWORD"),),
    first_login=(
        "Open the app in the browser and follow the setup page to create the admin account."
    ),
)

SUPER_PRODUCTIVITY = Recipe(
    slug="super-productivity",
    services=(
        Service(
            name="app",
            image="johannesjo/super-productivity:v21.0.0",
            port=80,
            memory_mb=128,
        ),
    ),
    front="app",
    first_login="Open the app in the browser and add your first task.",
)

DRAWDB = Recipe(
    slug="drawdb",
    services=(
        Service(
            name="drawdb",
            image="ghcr.io/drawdb-io/drawdb:v1.9.0",
            port=80,
            memory_mb=128,
        ),
    ),
    front="drawdb",
    first_login="Open the app in the browser and create a diagram.",
)

CHARTDB = Recipe(
    slug="chartdb",
    services=(
        Service(
            name="chartdb",
            image="ghcr.io/chartdb/chartdb:1.21.0",
            port=80,
            memory_mb=128,
        ),
    ),
    front="chartdb",
    first_login="Open the app in the browser and create or import a diagram.",
)

DOCMOST = Recipe(
    slug="docmost-community-edition",
    services=(
        Service(
            name="db",
            image="postgres:18.1",
            volumes=(("db", "/var/lib/postgresql"),),
            env=(
                ("POSTGRES_DB", "docmost"),
                ("POSTGRES_USER", "docmost"),
                ("POSTGRES_PASSWORD", "{DB_PASSWORD}"),
            ),
            health=Health(command=("pg_isready", "-U", "docmost", "-d", "docmost")),
            memory_mb=512,
        ),
        Service(
            name="redis",
            image="redis:8.2-alpine",
            command=("redis-server", "--appendonly", "yes", "--maxmemory-policy", "noeviction"),
            volumes=(("redis", "/data"),),
            health=Health(command=("redis-cli", "ping")),
            memory_mb=256,
        ),
        Service(
            name="docmost",
            image="docmost/docmost:0.99.0",
            port=3000,
            volumes=(("storage", "/app/data/storage"),),
            env=(
                ("APP_URL", "{ADDRESS}"),
                ("APP_SECRET", "{APP_SECRET}"),
                ("DATABASE_URL", "postgresql://docmost:{DB_PASSWORD}@{HOST:db}:5432/docmost"),
                ("REDIS_URL", "redis://{HOST:redis}:6379"),
            ),
            depends_on=("db", "redis"),
            memory_mb=512,
        ),
    ),
    front="docmost",
    secrets=(Secret(name="APP_SECRET"), Secret(name="DB_PASSWORD")),
    first_login="Open the app in the browser and sign up to create the first workspace.",
)

RECIPES: tuple[Recipe, ...] = (
    STIRLING,
    MEMOS,
    GITEA,
    PAPERLESS,
    SIYUAN,
    TRILIUM,
    WIKI,
    SUPER_PRODUCTIVITY,
    DRAWDB,
    CHARTDB,
    DOCMOST,
)
