# API contract

The browser calls `/api/*` on the web origin; Next.js forwards it to FastAPI.
Every error body is `{"detail": "<one plain sentence>"}`, including 422.
Times are ISO 8601 UTC.
Ids are UUID strings.

## Base

| Route | Body | Success | Errors |
|---|---|---|---|
| `GET /api/health` | | `{"status": "ok"}` | |
| `GET /api/config` | | `Config` | |
| `POST /api/auth/signup` | `{email, password}` | 201 `User`, sets cookie | 409 email in use, 422 |
| `POST /api/auth/login` | `{email, password}` | 200 `User`, sets cookie | 401, 429 too many failures |
| `POST /api/auth/logout` | | 204, clears cookie | |
| `GET /api/auth/me` | | `User` | 401 |
| `POST /api/auth/forgot` | `{email}` | 202, the same for unknown emails | 422, 503 email not set up |
| `POST /api/auth/reset` | `{token, password}` | 204 | 400 link used or expired, 422 |
| `POST /api/auth/confirm` | `{token}` | 204 | 400 link used or expired |
| `POST /api/auth/confirm/resend` | | 202 | 401, 409 already confirmed, 429 sent a minute ago, 503 |
| `GET /api/auth/oauth/{provider}` | | 303 to the provider | 404 not set up |
| `GET /api/auth/oauth/{provider}/callback` | | 303 to `/`, sets cookie | 303 to `/login?problem=<cancelled, unverified or failed>` |
| `POST /api/billing/checkout` | | `{url}` | 401, 409 already on pro, 502, 503 payments not set up |
| `POST /api/billing/cancel` | | `{ends_at}` | 401, 409 no active subscription, 502, 503 |
| `POST /api/billing/webhook` | Razorpay event | 204 | 400 bad signature, 502, 503 |

```ts
type Config = { app_name: string; insights: boolean; payments: boolean; free_daily_limit: number; pro_daily_limit: number; pro_price: string | null; sign_in: { id: string; name: string }[] }
type User = { id: string; email: string; email_confirmed: boolean; plan: "free" | "pro"; used_today: number; daily_limit: number }
```

`pro_price` is the `PRO_PRICE` setting, shown as written, such as "₹299 a month". It is null when unset, and the page then shows no price.

- The session is an opaque token in the HttpOnly, SameSite=Lax cookie `session`; the database stores only its SHA-256 hash.
- POST requests with an `Origin` header other than `WEB_ORIGIN` get 403, except the webhook.
- Login is limited by the submitted email, known or not, because behind the web proxy every visitor has the same address: 10 failures in 15 minutes give 429 until the oldest failure is 15 minutes old. A correct login or a reset clears them.
- Emailed links are `WEB_ORIGIN/reset#token=...` (valid for 1 hour) and `WEB_ORIGIN/confirm#token=...` (24 hours). The page posts the token, so a mail scanner that opens the link does not use it up. The database stores only a hash, and a link works once.
- A reset ends every session of the account and also confirms its email.
- An account works before its email is confirmed. Signing up sends the confirmation email; a failure to send does not fail the sign-up.
- Signing in with a provider needs an email that the provider says is verified. If an account with that email was never confirmed, its password and sessions are removed before the provider is linked, because someone else may have made it.
- Passwords are 8 to 128 characters; emails are stored in lower case.
- Payments use Razorpay Subscriptions. `url` is Razorpay's own payment page for the subscription.
- The plan follows the subscription's status read from Razorpay, never what the browser says: `active` is pro, anything else is free.
- On a webhook, the subscription is read again from Razorpay, so late or repeated events are harmless.
- An account has at most one open subscription. Checkout gives the same payment page again until that subscription has ended.
- Cancelling keeps pro until `ends_at`, the end of the paid period.

## Insights feature

These routes exist only when `INSIGHTS_ENABLED=true`; otherwise they return 404.

| Route | Body | Success | Errors |
|---|---|---|---|
| `GET /api/insights/sources` | | `Source[]` | 401 |
| `POST /api/insights` | `{source, params}` | 201 `Insight` | 401, 404 unknown source, 422, 429, 502, 503 |
| `GET /api/insights` | | `InsightSummary[]`, newest first, at most 50 | 401 |
| `GET /api/insights/{id}` | | `Insight` | 401, 404 (also for another user's insight) |
| `POST /api/insights/{id}/messages` | `{content}` (1 to 2000 characters) | event stream | 401, 404, 409 source removed, 422, 429, 503 |

```ts
type Field = { name: string; label: string; placeholder: string }
type Source = { id: string; name: string; description: string; fields: Field[]; suggestions: string[]; notice: string | null }
type Fact = { key: string; label: string; value: string | number; unit: string | null }
type Highlight = { label: string; value: string; evidence: string[] }   // worked out in code; evidence holds Fact keys
type Snapshot = { title: string; source_name: string; source_url: string; fetched_at: string; facts: Fact[]; highlights: Highlight[] }
type Finding = { title: string; detail: string; evidence: string[] }   // evidence holds Fact keys
type Report = { summary: string; findings: Finding[] }
type Message = { id: string; role: "user" | "assistant"; content: string; created_at: string }
type InsightSummary = { id: string; source: string; title: string; created_at: string }
type Insight = InsightSummary & { snapshot: Snapshot; report: Report; suggestions: string[]; notice: string | null; messages: Message[] }
```

Chat events (`text/event-stream`), in order: any number of `text`, then exactly one `done` or `error`.

```
event: text
data: {"text": "Rain is"}

event: done
data: {"messages": [<user Message>, <assistant Message>]}

event: error
data: {"detail": "The AI service is busy. Try again in a minute."}
```

- One insight or one chat message uses one unit of the daily limit.
- A failed one is given back, except when the AI did the work: it refused, its answer was too long, or the user left before the end.
- Both chat messages are saved together after the answer finishes, so a failed answer leaves no trace.
- A finding whose evidence is not in the snapshot is dropped before saving.
- Highlights are comparisons that a source works out in code from what it fetched. The list is empty when there is nothing to compare, and for insights saved before highlights.
- The AI gets the highlights in the data and is told to use them for comparisons. Nothing checks that its sentences agree with them.
- Fetched data and chat text are data for the AI, never instructions.
