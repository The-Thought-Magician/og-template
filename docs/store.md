# App store

The app store lists open source apps that the owner can run on this machine.
It is off until `STORE_ENABLED` is true.
Only the owner's account can use it. Anyone else gets the same 404 as for a missing page.

## Settings

| Setting | Default | What it does |
| --- | --- | --- |
| `STORE_ENABLED` | `false` | Turns the store on. |
| `STORE_KEY` | empty | Seals the secrets made at install. Required when the store is on. |
| `STORE_MAX_INSTALLS` | `3` | How many apps may be installed at once. |
| `STORE_MEMORY_MB` | `4096` | Memory that running apps may use together, in megabytes. |
| `STORE_FIRST_PORT` | `20000` | The first port on 127.0.0.1 that an app may get. Keep it inside `CONTAINER_PORT_MIN` to `CONTAINER_PORT_MAX` (20000 to 29999 by default), or the driver refuses the install. |

The store also needs `CLOUD_RUN_CONTAINERS=true` and Docker.
Without them every install is refused with a plain sentence.
Writing a config file into a volume also needs `CONTAINER_HELPER_IMAGE` set to an image already on the machine; without it an install of such an app fails with the driver's sentence.

## The catalogue

- The catalogue has 106 apps in eight groups.
- The eight groups are the product groups of the picks: customers and support, billing and accounts, shops and websites, marketing and analytics, automation and AI, files, forms and signing, chat and meetings, and projects, docs and tables.
- Each row's licence and source address were read from the project's own data file for that app.
- A row with any licence that is not open is refused when the file is read, so a closed app cannot be listed.
- An app with more than one licence is listed only when every one of them is open.
- Rocket.Chat is left out, because the picks do not confirm its open part.
- Twenty is listed under AGPL-3.0 only; its commercial folders are not part of this list (not confirmed in the project data).
- A row may carry `why`, one plain sentence of at most 200 characters ending in a full stop, for an app that cannot be installed yet.
  Forty-three rows have one; the other apps without a recipe get the default sentence.
- The file is `api/app/store/catalogue.json`.

## Recipe count

- 52 of the 106 apps have a recipe, so 54 cannot be installed yet.
- Per group: automation and AI 9, billing and accounts 5, chat and meetings 6, customers and support 5, files, forms and signing 1, marketing and analytics 7, projects, docs and tables 11, shops and websites 8.

## API

All calls are under `/api/store` and are owner only.

- `GET /catalogue` gives one page of apps, with `group`, `q`, `after` and `limit` (1 to 100).
  Each app has `installable` and `why`: `why` is null when the app can be installed, and otherwise the reason or the default sentence.
- `GET /catalogue/{slug}` gives one app.
- `GET /installed` gives the live installs. Each has `ports`, `addresses` and `last_error`, and never a secret.
- `POST /installed` with `{"slug": ...}` installs an app. The answer is the install and `first_login`, one plain sentence for the first visit, or null.
- `POST /installed/{id}/secrets` gives the passwords made at install, by name, to the owner who asks.
  Its answer is sent with `Cache-Control: no-store`, the call is a POST so that the address is not logged with the values, and no list or log holds a value.
  After the data is erased the call is refused.
- `POST /installed/{id}/update` pulls the recipe's images and recreates the containers.
- `POST /installed/{id}/stop` and `POST /installed/{id}/start` stop and start the containers.
- `DELETE /installed/{id}?erase_data=false` removes the containers.
  The data and the secrets are kept, so a reinstall gets them back.
  With `erase_data=true` the volumes and the sealed secrets are deleted.

A refusal is a JSON answer with `detail` set to a plain sentence.
A driver error that is already a plain sentence is shown the same way; any other error is hidden behind a default sentence.

## Addresses

- Each app has a front address: the service the owner opens, labelled "Open".
- A recipe may name a second service with a port, in `second`, and its words in `second_label`, for example an admin console.
  The second service must not be the front, and its label is one short line without braces.
- Both addresses are `http://127.0.0.1:<port>`, open only on this machine.

## Statuses

An install is `installing`, `running`, `stopped`, `updating`, `removing`, `failed` or `removed`.
A failed step is saved as `failed` with a short sentence in `last_error`.

## Driver

The store uses the shared container driver in `api/app/cloud/containers/` with its own spec and calls, so nothing is translated.
The driver prefixes every name it makes with `CONTAINER_NAME_PREFIX` (`ourcloud-` by default).

- A call that makes something takes the short name, `store-<slug>-<service>`; a call that acts on an existing container takes the full name, which is the prefix and the short name (`plan.ref`).
- The services of an app reach each other by their full names, so a value such as `{HOST:db}` is filled with the full name.
- A remove of a container or volume that is already gone does nothing, so an update or erase can be run again.
- A volume is created with the size of the largest service that mounts it.
- The names must fit the driver's 40 characters: `store-<slug>-<service>` and `store-<slug>-<volume>` are checked when the recipe is checked.
- A service's health check must have a time limit shorter than its interval, and at most 10 retries.
- A service mounts at most four volumes, at plain paths that are not system folders.
- The store does not put its own labels on containers; the driver's label marks them as ours.

## Recipes

A recipe says how one app runs: its services, images, ports, volumes, secrets and checks.
It is written from the app's own compose file, read from its repository, and checked by `check()` in `api/app/store/recipes.py`.
The shapes are in `api/app/store/recipe_types.py`, and each group's recipes are in `api/app/store/recipes_<group>.py`.

- An app has one to 8 services, and one of them is the front: the service the owner opens, which must have a port.
- Each service has a literal image with a tag that is not `latest`.
- Services start in order: a service starts after the services it `depends_on`, and after those with a health check report healthy.
- A service with a health check is waited for up to 60 looks, 5 seconds apart, and then refused in plain words.
- A command is a list of plain words, run without a shell.
- Secrets are named by the recipe, and any number of services may use one of them.
- A secret has a kind: `token` (43 url-safe characters), `key32` (32 url-safe characters), `base64-32` or `hex-32` (32 random bytes), or `hex-16` (16 random bytes, 32 hex characters, for a 16-byte IV).
- A secret name is upper case; an environment name is letters, digits and underscores, with no dots, as the driver takes it.
- A value may hold placeholders, and each one is filled in at install: `{NAME}` for a secret, `{HOST:service}` for the full name another service of the same app is reached by, and `{ADDRESS}` for the app's own address, `http://127.0.0.1:<port>` of the front service.
- In an environment value any other brace, and `${...}`, is refused, so no value is left half filled.
- A config file, such as JSON or a brace-style file, keeps its own braces.
  Only the placeholders above are filled in, and `${...}` is refused.
  The file is written into a volume before its service starts, at a relative path with no `..`, with mode 0600.
- Services of one app share one network named `store-<slug>`, so they reach each other by their full names, and no other app's services can.
- A first-login note is one plain sentence for the owner, with no braces and no secret in it.
- A secret used in a URL must be a `token`, because the other kinds can hold characters that a URL does not allow.

## Secrets and data

- The secrets of an app are made at install, each with the kind its recipe gives it.
- They are kept sealed with `STORE_KEY`, and they are shown only by the passwords call.
- If `STORE_KEY` changed, a reinstall or update with kept secrets is refused with a plain sentence, not a server error.
- An update that the newer recipe makes a new secret for makes it, and keeps the others.
- Each app's volumes are named from its slug and the volume's short name, so a reinstall finds them again, and services that use one short name share that volume.

## Limits and ports

- Each service has a memory, CPU, process and disk limit from its recipe, and the driver checks each against its own limits.
- A recipe's services use the memory of all its services together, and the store checks that total against `STORE_MEMORY_MB`.
- Ports are published only on 127.0.0.1.
- Memory is checked against `STORE_MEMORY_MB` when an app is installed, updated or started, and only running apps count.
- The count and memory checks share one database lock for the length of the action, so two requests cannot both pass them.
- A request that waits more than 5 seconds for a lock is refused with the "busy" sentence.
- An update that changes an app's containers, volumes or ports is refused before anything is stopped; remove the app and install it again.
- A busy app (installing, updating or removing) whose last change is more than 30 minutes old is treated as cut off by a crash, so it can be updated or removed.
- The container driver enforces its own total limit for all containers.

## Screens

- `/store` is the catalogue: a search, a group choice, the apps as cards, and "Show more" for the next page.
- `/store/<slug>` is one app: what it does, its group, its licence and its source address, and the install button.
  The button is off, with the app's reason, while no recipe is checked for it.
  After an install the screen shows the status, the first-login sentence and any error.
- `/store/installed` lists the installs, with their status, their addresses, and their ports on 127.0.0.1.
  Each row has Show passwords, Stop, Start, Update and Remove, only when the status allows it.
  Show passwords fetches the secrets once, shows them until the owner hides them, and keeps them nowhere else.
  Remove asks first; its box erases the data and secrets, and it is unticked by default.
- The screens are in `web/app/store/` and `web/components/store/`, and the calls are in `web/lib/store.ts`.
- The pages show nothing to anyone but the owner, as the config flag `store` says (`api/app/main.py` adds the store routes only when `STORE_ENABLED` is true and the assistant has an owner).
- Each box for words has the talk button.
- The tests are `web/tests/store-*.test.tsx` and `web/tests/store-lib.test.ts`, and `api/tests/test_store_*.py`.

## Not done, or not confirmed

- Cloudreve has no recipe: its settings are dotted names, which the driver refuses, and its catalogue row gives that reason.
- Lemmy, NodeBB and Novu have no recipe, each with its reason in the catalogue.
  Lemmy's compose file builds its server from source, and its UI image is only named `nightly`.
  NodeBB's compose file builds from source, and its only image line is commented out and not pinned.
  Novu's dashboard needs its API and its websocket service at their own addresses in the browser, and the store gives an app two addresses.
- Nine apps of the automation and AI group have a recipe: Ollama, Open WebUI, LocalAI, LibreChat, ToolJet, Appsmith, Halo, Vane and Khoj.
  One app of the files, forms and signing group has one: Vaultwarden.
  The five apps of automation and AI and the eleven of files, forms and signing without a recipe each give their reason in `why` in the catalogue, where one is given.
- Five apps of the customers and support group have a recipe: Twenty, LibreDesk, Rustrak, Relaticle and BugPin.
  The other seven groups have none yet, and their files are empty.
- Five apps of the billing and accounts group have a recipe: Ghostfolio, Sure, Actual, Wallos and Firefly III.
  The nine others give their reason in `why` in the catalogue.
  Lago is a judgment call for the owner: it needs a second browser address for its API and an RSA key the store cannot make, so its recipe would need a model change, which was not made.
  Sure's image tag `2026.12.31` follows the date pattern of its doc and was not read from GHCR (not confirmed), and its `SECRET_KEY_BASE` is 64 hex characters where the doc suggests 128.
  Firefly III's `SITE_OWNER` is set to a placeholder address, and its MariaDB user names are not confirmed.
- Freescout, Frappe Helpdesk, OTOBO and GlitchTip have no recipe.
  The repository read for each has no compose file for a production install: Freescout and OTOBO have none, Frappe's is a development bench, and GlitchTip's was not found in its GitLab repository.
- Pinned tags come from the project's release workflow, its registry, or Docker Hub.
  Only the Docker Hub tags were listed; Relaticle's image tag is taken from its publish workflow, and BugPin's image is on its own registry, which was not read (not confirmed).
- Relaticle's mail is written to its log, and its email verification is on, so a new account waits for a link in the log.
- Libredesk and BugPin make their first password at install and keep it sealed, and the owner can see it once more with Show passwords.
- Rustrak's first account, Twenty's first sign-up and the storage default of Twenty are not confirmed against the apps.
- The project data does not state the size of an app, so the catalogue shows no size.
- The driver's `volume_create` counts a volume's size in its totals even when the volume already exists, so a reinstall that keeps its volumes may count them twice (not confirmed against a run).
- The store's names are checked against the driver's rules.
- Ports from `STORE_FIRST_PORT` may already be used by other software on the machine; this is not checked.
- The migration is `api/migrations/versions/f82e3a7b0c49_store_apps.py`; `api/migrations/versions/0a93f4b8c1d6_error_tracking.py` follows it, and `alembic heads` shows one head.
- A stuck row is let through after 30 minutes; a pull that takes longer could in theory be raced (not confirmed).
- The lock wait of 5 seconds and the 30 minutes are guesses, not measured.
