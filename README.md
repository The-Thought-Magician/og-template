# OG Template

A web app template: Next.js in `web/`, FastAPI in `api/`, Postgres for data.
It has accounts, Razorpay subscriptions and daily usage limits.
The Insights feature is optional: it fetches data from an outside API, has Claude explain it, and lets the user ask follow-up questions.
Weather and public GitHub repositories are the two example sources.

The routes and data shapes are in [docs/contract.md](docs/contract.md).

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
`API_URL` tells the web app where the API is; it is read when the web app is built.
Without `ANTHROPIC_API_KEY` or the Razorpay settings the app runs, and says that AI or payments are not set up.
For payments, create a monthly plan in the Razorpay dashboard and add a webhook to `/api/billing/webhook` with all `subscription` events.
Use Test Mode keys while developing: keys that start with `rzp_live_` move real money.

## Make it your app

- Name: `APP_NAME` in `api/.env`, and the title and description in `web/app/layout.tsx`.
- Home page: all its words and the example report are in `web/content/home.ts`. Set `PRO_PRICE` to show a price.
- Look: the colours at the top of `web/app/globals.css`, and the font in `web/app/layout.tsx`.
- No AI feature: `INSIGHTS_ENABLED=false`.
- New data source: copy `api/app/insights/weather.py`, change the fields, the fetch function and the guidance for the AI, and add it to `api/app/insights/sources.py`. The web app picks it up by itself.
- Different stack: the skill in `.claude/skills/api-to-app` carries the same design to any UI, backend and database.

## Tests

CI fails below 100% line and branch coverage, and `main` takes changes only through pull requests that pass.

```bash
cd api && TEST_DATABASE_URL=postgresql+psycopg://... uv run pytest --cov
cd web && pnpm test
```

The tests empty the database in `TEST_DATABASE_URL`, so give them their own.

## Limits

- There is no password reset, email confirmation or limit on login attempts.
- Open-Meteo's free service is for non-commercial use.
- The default model is Claude Haiku 5.5, which is fast and cheap. Set `AI_MODEL` for a stronger one, and check that model's data retention rules first.
