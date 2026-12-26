# Reference stack: Next.js, FastAPI, Postgres

A working example is the repository that holds this skill: https://github.com/The-Thought-Magician/og-template.
Copy from it instead of writing these parts again.

| Part | Where |
|---|---|
| Contract | `docs/contract.md` |
| Source format, sources, list | `api/app/insights/source.py`, `weather.py`, `github.py`, `sources.py` |
| AI calls (Claude) | `api/app/insights/ai.py` |
| Atomic limit | `api/app/usage.py` |
| Sessions, billing | `api/app/auth.py`, `api/app/billing.py` |
| Stream reader | `web/lib/stream.ts` |
| CI with the coverage gate | `.github/workflows/ci.yml` |

Lessons specific to this stack:
- The Next.js rewrite proxy ends requests after 30 seconds; set `experimental.proxyTimeout`.
- Next.js compression holds back small chunks; set `compress: false` or send `Cache-Control: no-transform`.
- Proxying the API through Next.js keeps the cookie on one origin, so no CORS setup is needed.
- `anthropic` 1.x and later is built on `httpx2`; an `httpx` transport or timeout does not work with it.
- `messages.parse()` validates before you can read the stop reason; read the raw response first.
