"""Install recipes for the automation and AI group. See recipes.py and docs/store.md.

Each recipe follows the project's own files, read at its newest release tag:
- open-webui/open-webui v0.14.3: docker-compose.yaml (the ollama service is left out, see below);
- mudler/LocalAI v5.3.1: docker-compose.yaml;
- librechat-ai/librechat v0.9.0: deploy-compose.yml for the image names and the services that
  are kept, and .env.example for the names of the secrets. The release workflow
  (.github/workflows/tag-images.yml, docker-publish.yml) names the images
  ghcr.io/<owner>/librechat-api and gives each the release tag, so the tag is v0.9.0;
- apache/airflow 3.4.1, Kong/kong 3.9.5, Hoppscotch, AnythingLLM, Appwrite: refused, see
  catalogue.json (their "why" sentence);
- ToolJet/ToolJet v4.0.20-lts: deploy/docker/docker-compose.yaml, docker-compose-db.yaml and
  .env.internal.example; its release workflow tags tooljet/tooljet-ce with the release tag;
- appsmithorg/appsmith v2.8.4: deploy/docker/docker-compose.yml;
- halo-dev/halo v2.28.2: README.md, which gives the docker run command (there is no compose file);
- ItzCrazyKns/Vane v1.12.2: docker-compose.yaml; its release workflow tags the image with the
  release tag;
- khoj-ai/khoj 2.0.0: docker-compose.yml; its dockerize workflow tags the image with the
  release tag.

Not confirmed: the registry tags of open-webui, LocalAI, Appsmith, Halo and the base images
(postgres, mongo, meilisearch, pgvector, postgrest) were not pulled or listed here.
Ollama: its repository has no compose file; the port 11434 is its Dockerfile's EXPOSE, and the
data path /root/.ollama is the one the Open WebUI compose file mounts (not confirmed on the tag).
"""

from app.store.recipe_types import Health, Recipe, Secret, Service

OPEN_WEBUI_IMAGE = "ghcr.io/open-webui/open-webui:v0.14.3"
LIBRECHAT_API_IMAGE = "ghcr.io/librechat-ai/librechat-api:v0.9.0"
# The ToolJet app and PostgREST read the same database, so they share one URI.
PGRST_URI = "postgres://postgres:{DB_PASSWORD}@{HOST:postgres}:5432/tooljet_db"

OLLAMA = Recipe(
    slug="ollama",
    front="ollama",
    first_login="Ollama has no screen, so the address above only shows that it is running.",
    services=(
        Service(
            name="ollama",
            # Its Docker image uses the release number without the leading v (not confirmed).
            image="ollama/ollama:0.40.26",
            port=11434,
            volumes=(("models", "/root/.ollama"),),
            # A model larger than the memory limit will not load; the limit is the store's maximum.
            memory_mb=2048,
            cpus=2,
            disk_mb=10240,
        ),
    ),
)

# The compose file also runs an ollama service. Two apps cannot reach each other, so the store
# runs Open WebUI alone; its own model providers are set in its screen.
OPEN_WEBUI = Recipe(
    slug="open-webui",
    front="open-webui",
    secrets=(Secret("WEBUI_SECRET_KEY"),),
    first_login="Open the address above and create the first account, which becomes the admin.",
    services=(
        Service(
            name="open-webui",
            image=OPEN_WEBUI_IMAGE,
            port=8080,
            volumes=(("data", "/app/backend/data"),),
            secrets=("WEBUI_SECRET_KEY",),
            memory_mb=2048,
            cpus=2,
            disk_mb=4096,
        ),
    ),
)

LOCALAI = Recipe(
    slug="localai",
    front="localai",
    first_login="Open the address above; models can be installed from its screen.",
    services=(
        Service(
            name="localai",
            image="localai/localai:v5.3.1",
            port=8080,
            # The four folders of the compose file, each kept in its own volume.
            volumes=(
                ("models", "/models"),
                ("backends", "/backends"),
                ("data", "/data"),
                ("configuration", "/configuration"),
            ),
            memory_mb=2048,
            cpus=2,
            disk_mb=10240,
        ),
    ),
)

# LibreChat's compose file also runs a nginx client, an admin panel, a RAG API and a vector
# database. The store keeps the API and the two stores it needs; search is on, and the RAG
# features are left out because their release image is not named in the repository.
LIBRECHAT = Recipe(
    slug="librechat",
    front="api",
    secrets=(
        Secret("CREDS_KEY", "hex-32"),
        Secret("CREDS_IV", "hex-16"),
        Secret("JWT_SECRET"),
        Secret("JWT_REFRESH_SECRET"),
        Secret("MEILI_MASTER_KEY"),
    ),
    first_login="Open the address above and register the first account.",
    services=(
        Service(
            name="mongodb",
            image="mongo:8.0.20",
            volumes=(("mongo-data", "/data/db"),),
            command=("mongod", "--noauth"),
            health=Health(
                ("mongosh", "--quiet", "--eval", "db.adminCommand('ping')"),
                interval_s=10,
                timeout_s=5,
                retries=10,
            ),
            memory_mb=1024,
            disk_mb=8192,
        ),
        Service(
            name="meilisearch",
            image="getmeili/meilisearch:v1.35.1",
            volumes=(("meili-data", "/meili_data"),),
            secrets=("MEILI_MASTER_KEY",),
            env=(("MEILI_NO_ANALYTICS", "true"),),
            memory_mb=1024,
            disk_mb=4096,
        ),
        Service(
            name="api",
            image=LIBRECHAT_API_IMAGE,
            port=3080,
            volumes=(("librechat-data", "/app/data"), ("uploads", "/app/uploads")),
            secrets=(
                "CREDS_KEY",
                "CREDS_IV",
                "JWT_SECRET",
                "JWT_REFRESH_SECRET",
                "MEILI_MASTER_KEY",
            ),
            env=(
                ("HOST", "0.0.0.0"),
                ("PORT", "3080"),
                ("NODE_ENV", "production"),
                ("DOMAIN_CLIENT", "{ADDRESS}"),
                ("DOMAIN_SERVER", "{ADDRESS}"),
                ("MONGO_URI", "mongodb://{HOST:mongodb}:27017/LibreChat"),
                ("MEILI_HOST", "http://{HOST:meilisearch}:7700"),
                ("SEARCH", "true"),
                ("ALLOW_EMAIL_LOGIN", "true"),
                ("ALLOW_REGISTRATION", "true"),
            ),
            depends_on=("mongodb", "meilisearch"),
            memory_mb=2048,
            cpus=2,
            disk_mb=4096,
        ),
    ),
)

# ToolJet's compose file uses postgres:13 and latest for the app. The store uses the release
# tag and keeps ToolJet's own database and PostgREST, the two parts the app needs to run.
TOOLJET = Recipe(
    slug="tooljet",
    front="tooljet",
    secrets=(
        Secret("DB_PASSWORD"),
        Secret("LOCKBOX_MASTER_KEY", "hex-32"),
        Secret("SECRET_KEY_BASE", "hex-32"),
        Secret("PGRST_JWT_SECRET", "hex-32"),
    ),
    first_login="Open the address above and sign up for the first account.",
    services=(
        Service(
            name="postgres",
            # The compose file names postgres:13; the store uses 16, which is not yet confirmed.
            image="postgres:16.16",
            env=(
                ("POSTGRES_USER", "postgres"),
                ("POSTGRES_PASSWORD", "{DB_PASSWORD}"),
                ("POSTGRES_DB", "tooljet_production"),
            ),
            volumes=(("db-data", "/var/lib/postgresql/data"),),
            health=Health(("pg_isready", "-U", "postgres"), interval_s=5, timeout_s=3, retries=10),
            memory_mb=512,
            disk_mb=4096,
        ),
        Service(
            name="postgrest",
            image="postgrest/postgrest:v12.0.2",
            env=(
                ("PGRST_SERVER_PORT", "80"),
                ("PGRST_DB_PRE_CONFIG", "postgrest.pre_config"),
                ("PGRST_DB_URI", PGRST_URI),
                ("PGRST_JWT_SECRET", "{PGRST_JWT_SECRET}"),
            ),
            depends_on=("postgres",),
            memory_mb=128,
            cpus=0.5,
        ),
        Service(
            name="tooljet",
            image="tooljet/tooljet-ce:v4.0.20-lts",
            port=80,
            command=("npm", "run", "start:prod"),
            env=(
                ("SERVE_CLIENT", "true"),
                ("PORT", "80"),
                ("TOOLJET_HOST", "{ADDRESS}"),
                ("ORM_LOGGING", "none"),
                ("PG_HOST", "{HOST:postgres}"),
                ("PG_DB", "tooljet_production"),
                ("PG_USER", "postgres"),
                ("PG_PASS", "{DB_PASSWORD}"),
                ("TOOLJET_DB", "tooljet_db"),
                ("TOOLJET_DB_USER", "postgres"),
                ("TOOLJET_DB_HOST", "{HOST:postgres}"),
                ("TOOLJET_DB_PASS", "{DB_PASSWORD}"),
                ("PGRST_HOST", "{HOST:postgrest}"),
                ("PGRST_DB_URI", PGRST_URI),
                ("PGRST_JWT_SECRET", "{PGRST_JWT_SECRET}"),
                ("LOCKBOX_MASTER_KEY", "{LOCKBOX_MASTER_KEY}"),
                ("SECRET_KEY_BASE", "{SECRET_KEY_BASE}"),
                ("CHECK_FOR_UPDATES", "false"),
                ("DEPLOYMENT_PLATFORM", "docker"),
                ("USER_SESSION_EXPIRY", "2880"),
            ),
            depends_on=("postgres", "postgrest"),
            memory_mb=2048,
            cpus=2,
            pids=512,
            disk_mb=4096,
        ),
    ),
)

APPSMITH = Recipe(
    slug="appsmith",
    front="appsmith",
    secrets=(Secret("APPSMITH_ENCRYPTION_PASSWORD"), Secret("APPSMITH_ENCRYPTION_SALT")),
    first_login="Open the address above and create the first account.",
    services=(
        Service(
            name="appsmith",
            # The release tag is read from the repository; the registry tag is not confirmed.
            image="appsmith/appsmith-ce:v2.8.4",
            port=80,
            volumes=(("stacks", "/appsmith-stacks"),),
            secrets=("APPSMITH_ENCRYPTION_PASSWORD", "APPSMITH_ENCRYPTION_SALT"),
            # Appsmith keeps its own database and cache inside this one container.
            memory_mb=2048,
            cpus=2,
            pids=512,
            disk_mb=10240,
        ),
    ),
)

HALO = Recipe(
    slug="halo",
    front="halo",
    first_login="Open the address above and follow the first-run setup.",
    services=(
        Service(
            name="halo",
            # The README gives halohub/halo:2.28; the store pins the release number (not confirmed).
            image="halohub/halo:2.28.2",
            port=8090,
            volumes=(("data", "/root/.halo2"),),
            memory_mb=1024,
            disk_mb=4096,
        ),
    ),
)

VANE = Recipe(
    slug="vane",
    front="vane",
    first_login="Open the address above; model providers are set in its settings.",
    services=(
        Service(
            name="vane",
            image="itzcrazykns1337/vane:v1.12.2",
            port=3000,
            volumes=(("data", "/home/vane/data"),),
            memory_mb=1024,
            disk_mb=4096,
        ),
    ),
)

# Khoj's compose file also runs a web search (SearXNG) and a code sandbox. Their images are
# tagged latest there, and no release tag for them is in the repository, so the store leaves
# both out. Anonymous mode is kept as the compose file has it: the port is on 127.0.0.1 only.
KHOJ = Recipe(
    slug="khoj",
    front="server",
    secrets=(Secret("DB_PASSWORD"), Secret("KHOJ_ADMIN_PASSWORD")),
    first_login="Open the address above; Khoj runs in anonymous mode, so no sign-in is asked.",
    services=(
        Service(
            name="database",
            image="pgvector/pgvector:0.8.0-pg15-trixie",
            env=(
                ("POSTGRES_USER", "postgres"),
                ("POSTGRES_PASSWORD", "{DB_PASSWORD}"),
                ("POSTGRES_DB", "postgres"),
            ),
            volumes=(("db-data", "/var/lib/postgresql/data"),),
            health=Health(("pg_isready", "-U", "postgres"), interval_s=10, timeout_s=5, retries=5),
            memory_mb=512,
            disk_mb=4096,
        ),
        Service(
            name="server",
            image="ghcr.io/khoj-ai/khoj:2.0.0",
            port=42110,
            volumes=(
                ("config", "/root/.khoj"),
                ("torch-cache", "/root/.cache/torch/sentence_transformers"),
                ("hf-cache", "/root/.cache/huggingface"),
            ),
            secrets=("KHOJ_ADMIN_PASSWORD",),
            env=(
                ("POSTGRES_DB", "postgres"),
                ("POSTGRES_USER", "postgres"),
                ("POSTGRES_PASSWORD", "{DB_PASSWORD}"),
                ("POSTGRES_HOST", "{HOST:database}"),
                ("POSTGRES_PORT", "5432"),
                ("KHOJ_DEBUG", "False"),
                ("KHOJ_ADMIN_EMAIL", "admin@example.com"),
            ),
            command=(
                "--host=0.0.0.0",
                "--port=42110",
                "-vv",
                "--anonymous-mode",
                "--non-interactive",
            ),
            depends_on=("database",),
            memory_mb=2048,
            cpus=2,
            pids=512,
            disk_mb=10240,
        ),
    ),
)

RECIPES: tuple[Recipe, ...] = (
    OLLAMA,
    OPEN_WEBUI,
    LOCALAI,
    LIBRECHAT,
    TOOLJET,
    APPSMITH,
    HALO,
    VANE,
    KHOJ,
)
