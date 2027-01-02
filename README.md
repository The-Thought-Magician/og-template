# OG Template

A web app template: Next.js in `web/`, FastAPI in `api/`, Postgres for data.
It has accounts, subscriptions through Razorpay or Stripe, and daily usage limits.
The Insights feature is optional: it fetches data from an outside API, has Claude explain it, and lets the user ask follow-up questions.
Weather and public GitHub repositories are the two example sources.

The routes and data shapes are in [docs/contract.md](docs/contract.md).
Every setting, its default and what it does are in [docs/settings.md](docs/settings.md).

## Run it

You need Postgres, [uv](https://docs.astral.sh/uv/), Node 24 and pnpm.

```bash
createdb og_template
cp api/.env.example api/.env   # set DATABASE_URL, then the keys you have
cd api && uv sync && uv run alembic upgrade head
uv run uvicorn app.main:create_app --factory --reload
```

In a second terminal:

```bash
cd web && pnpm install && pnpm dev
```

Open http://localhost:3000.
`API_URL` tells the web app where the API is; set it both when you build the web app and when you run it.
Without `ANTHROPIC_API_KEY` or the payment settings the app runs, and says that AI or payments are not set up.
For Razorpay, create a monthly plan in its dashboard and add a webhook to `/api/billing/webhook/razorpay` with all `subscription` and `payment_link` events.
For Stripe, set `PAYMENTS_PROVIDER=stripe`, create a monthly price, and add a webhook to `/api/billing/webhook/stripe` with all `checkout.session` and `customer.subscription` events.
To give money back for a one-time payment, run `uv run python -m app.refund <payment id> [amount]` in `api/`.
To let users store files, set `STORAGE_PROVIDER` and follow [docs/storage.md](docs/storage.md), which also sets up your own storage server.
To get task boards for teams, with roles and invites, set `BOARDS_ENABLED=true`.
To get tables with books, forms and public links, set `TABLES_ENABLED=true` and a `FORM_KEY` of long random text, which the server needs to start; make one with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
For an app that is only the task board, also set `INSIGHTS_ENABLED=false`.
To run work in the background or on a timetable, set `QUEUE_PROVIDER` and follow [docs/jobs.md](docs/jobs.md), which also has your own queue and schedule server.
To make open pages update by themselves, set `REALTIME_PROVIDER` and follow [docs/live-updates.md](docs/live-updates.md).
To add visitor statistics, browser error reports, a help chat or a captcha, follow [docs/browser-platforms.md](docs/browser-platforms.md), which also has your own statistics and error servers.
To get alerts, ship logs, change DNS records or keep keys in a secrets server, follow [docs/operations.md](docs/operations.md).
The same page covers deploys, CI runs, metrics, uptime checks, cache purges, image tags and branch commits.
Our own cloud server (`python -m app.cloud`) answers the calls of Amazon, Google, Azure and Oracle on this machine.
It needs `CLOUD_SECRET`, and each service stays off until its switch in [docs/settings.md](docs/settings.md) is on; [docs/cloud/services.md](docs/cloud/services.md) lists them.
Our own mail servers are off until `STALWART_ENABLED=true`, and [docs/mail-server.md](docs/mail-server.md) sets them up.
The app store is off until `STORE_ENABLED=true`; it also needs `STORE_KEY`, `CLOUD_RUN_CONTAINERS=true` and Docker, as [docs/store.md](docs/store.md) explains.
The error tracker is off until `ERRORS_ENABLED=true`, and [docs/deploy/errors.md](docs/deploy/errors.md) says how to use it.
Use Test Mode keys while developing: keys that start with `rzp_live_` move real money.

## Make it your app

- Name: `APP_NAME` in `api/.env`, and the title and description in `web/app/layout.tsx`.
- Home page: all its words and the example report are in `web/content/home.ts`. Set `PRO_PRICE` to show a price.
- Look: the colours at the top of `web/app/globals.css`, and the font in `web/app/layout.tsx`.
  The side menu is `web/components/shell.tsx`, and its pages are listed in `web/lib/nav.ts`.
- No AI feature: `INSIGHTS_ENABLED=false`.
- New data source: copy `api/app/insights/weather.py`, change the fields, the fetch function and the guidance for the AI, and add it to `api/app/insights/sources.py`. The web app picks it up by itself.
- Different stack: use the `api-to-app` skill below.

## Skills

Skills are instructions that Claude Code follows while it works.

`api-to-app` is part of this repository, in `.claude/skills/api-to-app`.
It builds the same kind of app with any UI, backend, database, AI provider or payment service.
Claude Code finds it when you work in this folder.
To use it in every project, link it from the root of this repository:

```bash
mkdir -p ~/.claude/skills
ln -s "$PWD/.claude/skills/api-to-app" ~/.claude/skills/api-to-app
```

Then ask for what you want, for example: "Use api-to-app to build a train times app with Vue, Django and MySQL".

These design skills guided the screens. They are not in this repository, so install them from their authors:

- [unslop](https://heydamir.design/unslop) by Damir Sokolovsky: the direction and the look.
- [ui-ux-pro-max](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill): usability checks.
- [taste-skill](https://github.com/Leonxlnx/taste-skill): plain wording on the home page.

## Tests

CI fails below 100% line and branch coverage, and `main` takes changes only through pull requests that pass.

```bash
cd api && TEST_DATABASE_URL=postgresql+psycopg://... uv run pytest --cov
cd web && pnpm test
```

The tests empty the database in `TEST_DATABASE_URL`, so give them their own, with `test` in its name.

## Limits

Before real customers use an app made from this template:

- Set `EMAIL_PROVIDER` and `EMAIL_FROM` in `api/.env`. Without a provider, no password reset or confirmation email is sent. In development each email is saved as a file in `api/outbox`.
- Check the terms of your data source. Open-Meteo, the weather source, is free only for non-commercial use.

About the AI:

- It can misread the data, so a finding can be wrong even when the numbers beside it are right.
- Comparisons under "Worked out from the data", such as the windiest day, are made by code. The AI is told to use them, but nothing checks that it does.
- The model is Claude Haiku 5.5, which is fast and cheap. To use another one, set `AI_MODEL` in `api/.env`. Some models need your data to be kept for a time, so read the model's data retention rules first.
