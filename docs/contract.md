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
| `POST /api/auth/signup` | `{email, password, captcha?}` | 201 `User`, sets cookie | 400 captcha missing or refused, 409 email in use, 422, 503 captcha service failing |
| `POST /api/auth/login` | `{email, password}` | 200 `User`, sets cookie | 401, 429 too many failures |
| `POST /api/auth/logout` | | 204, clears cookie | |
| `GET /api/auth/me` | | `User` | 401 |
| `POST /api/auth/name` | `{name}`, empty clears it | `User` | 401, 422 |
| `POST /api/auth/forgot` | `{email}` | 202, the same for unknown emails | 422, 503 email not set up |
| `POST /api/auth/reset` | `{token, password}` | 204 | 400 link used or expired, 422 |
| `POST /api/auth/confirm` | `{token}` | 204 | 400 link used or expired |
| `POST /api/auth/confirm/resend` | | 202 | 401, 409 already confirmed, 429 sent a minute ago, 503 |
| `GET /api/auth/oauth/{provider}` | | 303 to the provider | 404 not set up |
| `GET /api/auth/oauth/{provider}/callback` | | 303 to `/`, sets cookie | 303 to `/login?problem=<cancelled, unverified or failed>` |
| `POST /api/billing/checkout` | | `{url}` | 401, 409 already on pro or waiting for a payment, 502, 503 payments not set up |
| `POST /api/billing/cancel` | | `{ends_at}` | 401, 409 no active subscription, 502, 503 |
| `POST /api/billing/pay` | | `{url}` | 401, 501, 502, 503 payments or product not set up |
| `GET /api/billing/invoices` | | `Invoice[]` | 401, 501, 502, 503 |
| `POST /api/billing/portal` | | `{url}` | 401, 409 no billing account yet, 501, 502, 503 |
| `POST /api/billing/webhook/{provider}` | the provider's event | 204 | 400 bad signature or body, 404 unknown provider, 502, 503 |
| `POST /api/billing/webhook` | Razorpay event | 204 | as above; Razorpay's first address |

```ts
type Config = { app_name: string; insights: boolean; boards: boolean; teams: boolean; files: boolean; realtime: boolean; payments: boolean; invoices: boolean; portal: boolean; free_daily_limit: number; pro_daily_limit: number; pro_price: string | null; sign_in: { id: string; name: string }[]; platforms: Record<string, string>; settings: Record<string, string>; connect_sites: string[] }
type User = { id: string; email: string; name: string | null; email_confirmed: boolean; plan: "free" | "pro"; used_today: number; daily_limit: number; assistant: boolean }
type Invoice = { id: string; amount: number; currency: string; status: "open" | "paid" | "void"; created_at: string; url: string | null }
```

`pro_price` is the `PRO_PRICE` setting, shown as written, such as "₹299 a month". It is null when unset, and the page then shows no price.
`platforms`, `settings` and `connect_sites` are for the browser platforms and the security policy; every visitor can read them. See [browser-platforms.md](browser-platforms.md).

- The session is an opaque token in the HttpOnly, SameSite=Lax cookie `session`; the database stores only its SHA-256 hash.
- POST and DELETE requests with an `Origin` header other than `WEB_ORIGIN` get 403, except the two webhook addresses.
- Login is limited by the submitted email, known or not, because behind the web proxy every visitor has the same address: 10 failures in 15 minutes give 429 until the oldest failure is 15 minutes old. A correct login or a reset clears them.
- Emailed links are `WEB_ORIGIN/reset#token=...` (valid for 1 hour) and `WEB_ORIGIN/confirm#token=...` (24 hours). The page posts the token, so a mail scanner that opens the link does not use it up. The database stores only a hash, and a link works once.
- A reset ends every session of the account and also confirms its email.
- An account works before its email is confirmed. Signing up sends the confirmation email; a failure to send does not fail the sign-up.
- Signing in with a provider needs an email that the provider says is verified. If an account with that email was never confirmed, its password and sessions are removed before the provider is linked, because someone else may have made it.
- Passwords are 8 to 128 characters; emails are stored in lower case.
- Payments go through a platform from `api/app/platforms/payments/`. `url` is that platform's own hosted page.
- `PAYMENTS_PROVIDER` picks the platform for new checkouts only; unset means `razorpay`. A stored subscription or payment always uses the platform that made it.
- `config.payments` is about new checkouts. `config.invoices` and `config.portal` are true when any set-up platform has that part.
- The plan follows the subscription's status read from the platform, never what the browser says: `active` is pro, anything else is free.
- Razorpay's webhook needs all `subscription` and `payment_link` events. Stripe's needs snapshot events for `checkout.session` and `customer.subscription`.
- On a webhook, the subscription or payment is read again from the platform, so late or repeated events are harmless.
- An ended subscription is final, so events about it change nothing.
- An account has at most one open or active subscription. Checkout gives the same payment page again until that subscription has ended.
- Cancelling keeps pro until `ends_at`, the end of the paid period. After it has ended, it can be bought again.
- A part that a platform does not have answers 501.
- Money is an integer in the smallest unit of its currency, with a three letter code.
- `pay` sells the one product in `PAY_PRODUCT`, `PAY_AMOUNT` and `PAY_CURRENCY`. The browser never names an amount.
- Refunds are the owner's command, `uv run python -m app.refund <payment id> [amount]`, run in `api/`. There is no route for them. It never refunds more than was paid.

## Teams

Only when a feature that uses teams is on, which today means `BOARDS_ENABLED=true`; `config.teams` is then true.

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `GET /api/teams` | signed in | | `TeamSummary[]`, oldest first | 401 |
| `POST /api/teams` | signed in | `{name}` | 201 `TeamSummary`, the caller is owner | 401, 422 |
| `GET /api/teams/{id}` | viewer | | `Team` | 401, 404 |
| `POST /api/teams/{id}` | owner | `{name}` | 204 | 401, 403, 404, 422 |
| `DELETE /api/teams/{id}` | owner | | 204 | 401, 403, 404 |
| `POST /api/teams/{id}/invites` | owner | `{email, role}` | 201 `{link, emailed}` | 401, 403, 404, 409 already a member or team full, 422 |
| `DELETE /api/teams/{id}/invites/{invite_id}` | owner | | 204 | 401, 403, 404 |
| `POST /api/teams/invites/accept` | signed in | `{token}` | `TeamSummary` | 400 used or expired, 401, 403 another address, 409 team full |
| `POST /api/teams/{id}/people/{user_id}` | owner | `{role}` | 204 | 401, 403, 404, 409 last owner, 422 |
| `DELETE /api/teams/{id}/people/{user_id}` | owner, or the person | | 204 | 401, 403, 404, 409 last owner |

```ts
type Role = "owner" | "member" | "viewer"
type TeamSummary = { id: string; name: string; role: Role; pro: boolean }
type Team = TeamSummary & { limits: { people: number; boards: number } | null; people: { user_id: string; name: string | null; email: string; role: Role }[]; invites: { id: string; email: string; role: Role; expires_at: string }[] }
```

- A team that the caller is not in answers 404, the same as one that does not exist. A role that is too low answers 403.
- Names of people and teams are 1 to 80 readable characters after trimming. The direction override characters U+202A to U+202E and U+2066 to U+2069 are refused; joiners such as U+200D are allowed.
- `invites` holds the unexpired invites, and only owners get them.
- A team is pro while one of its owners is on the pro plan; `limits` is then null. A free team has at most `FREE_TEAM_PEOPLE` people. Inviting counts members and unexpired invites; accepting counts members only. `FREE_TEAM_BOARDS` limits its boards. Falling back to free removes nobody and only stops adding.
- An invite link is `WEB_ORIGIN/invite#token=...`, valid for 7 days, and works once, for the invited email address. The database stores only a hash. Inviting the address again replaces the link.
- An invite is emailed only when the inviter's own address is confirmed, at most `INVITE_EMAILS_A_DAY` (20) times per inviter in 24 hours, over all their teams and repeats included. A send the platform refused counts too. Otherwise the invite is still made and the link returned.
- The email names the inviter by their address and leaves out the team's name.
- `emailed` is true when a real email sender took the message, which does not prove that it arrived. A failure to send does not fail the invite.
- Accepting an invite does not confirm the email address.

## Files

Only when `STORAGE_PROVIDER` is set; `config.files` is then true. Setup and limits are in [storage.md](storage.md).

| Route | Body | Answer | Errors |
|---|---|---|---|
| `GET /api/files` | | `Files`, newest first | 401 |
| `POST /api/files` | `{name, size, type}` | 201 `{file: StoredFile, upload: {url, headers}}` | 401, 409 no space or too many files, 413 too large, 422, 429 too much in 10 minutes, 502 |
| `POST /api/files/{id}/finish` | | `StoredFile` | 400 not the announced file, 401, 404, 409 not arrived, 502 |
| `GET /api/files/{id}/download` | | `{url}`, valid for 5 minutes | 401, 404, 502 |
| `DELETE /api/files/{id}` | | 204 | 401, 404 |

```ts
type StoredFile = { id: string; name: string; size: number; type: string; created_at: string }
type Files = { files: StoredFile[]; used_bytes: number; max_total_bytes: number; max_file_bytes: number }
```

- The browser sends the bytes with `PUT` to `upload.url`, with `upload.headers`, then calls `finish`. The file is listed only after that.
- An upload must start within 10 minutes. `finish` compares the stored size and type with what was announced, and removes the file if they differ.
- Another user's file answers 404.
- Every download is an attachment, sent from the storage's own address.

## Live updates

Only when `REALTIME_PROVIDER` is set; `config.realtime` is then true. See [live-updates.md](live-updates.md).

| Route | Body | Answer | Errors |
|---|---|---|---|
| `GET /api/realtime` | | `{client, url, channel, token?}`, for the user's own channel | 401 |
| `POST /api/realtime/auth` | `{socket_id, channel_name}` | `{auth}` | 401, 403 not your channel, 404 the platform does not sign, 422 |

- An event holds only `{kind, id}`, with kind `files`, `account` or `assistant`. The page then reads the data from the API.
- A failed publish never fails the request that caused it.

## Assistant

Only when `ASSISTANT_ENABLED` and `ASSISTANT_OWNER_EMAIL` are set.
Every route answers 404 to anyone but that account with a confirmed email; `user.assistant` is true for it.
[assistant.md](assistant.md) says what it does and asks. The answer types are in `web/lib/api.ts`.

| Route | Body | Answer | Errors |
|---|---|---|---|
| `GET /api/assistant` | | everything on the page; `voice_seconds` is the longest recording, or null when voice is off | |
| `POST /api/assistant/voice` | the recording, with its `audio/...` content type | `{text}`, which the page then sends to `messages` | 404 voice off, 409 stopped, 413 too big, 415 not audio, 422 no usable words |
| `POST /api/assistant/messages` | `{content}` | event stream, as for insights | 409 stopped, 422, 503 AI not set up |
| `POST /api/assistant/new` | | 204, a new chat | |
| `POST /api/assistant/approvals/{id}/approve` or `/refuse` | | `{status}` | 409 no longer waiting, or stopped |
| `POST /api/assistant/actions/{id}/undo` | | 204 | 409 cannot be undone |
| `POST /api/assistant/stop` | `{stopped}` | 204 | |
| `POST /api/assistant/notes` | `{kind, content}` | 201 | 422 |
| `POST /api/assistant/notes/{id}` | `{content}` | 204 | 404, 422 |
| `POST /api/assistant/notes/{id}/delete`, also `events` and `reminders` | | 204 | 404 |
| `POST /api/assistant/telegram/code` | | `{code}`, valid for 10 minutes | |
| `POST /api/assistant/telegram/unlink` | | 204 | |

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
