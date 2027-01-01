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
type Config = { app_name: string; insights: boolean; boards: boolean; tables: boolean; teams: boolean; files: boolean; realtime: boolean; payments: boolean; invoices: boolean; portal: boolean; free_daily_limit: number; pro_daily_limit: number; pro_price: string | null; sign_in: { id: string; name: string }[]; platforms: Record<string, string>; settings: Record<string, string>; connect_sites: string[] }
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
| `POST /api/teams/{id}/ai-reads-rows` | owner | `{on}` | 204, whether the AI may read the rows of the team's books to answer | 401, 403, 404 |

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

## Boards

Only when `BOARDS_ENABLED=true`; `config.boards` is then true.

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `GET /api/teams/{id}/boards` | viewer | | `BoardSummary[]`, oldest first, archived ones too, templates left out | 401, 404 |
| `POST /api/teams/{id}/boards` | member | `{title, colour}` | 201 `BoardSummary`, with the lists To do, Doing and Done | 401, 403, 404, 409 free limit, 422 |
| `GET /api/teams/{id}/search?q=` | viewer | | `FoundCard[]`, up to 50, last changed first | 401, 404, 422 |
| `GET /api/boards/{id}` | viewer | | `Board` | 401, 404 |
| `POST /api/boards/{id}` | member | `{title?, colour?, archived?}` | 204 | 401, 403, 404, 409 free limit when brought back, 422 |
| `DELETE /api/boards/{id}` | owner | | 204 | 401, 403, 404 |
| `GET /api/boards/{id}/archive?offset=` | viewer | | `Archived[]`, newest first, 100 at a time | 401, 404, 422 |
| `POST /api/boards/{id}/lists` | member | `{title}` | 201 `BoardList` | 401, 403, 404, 409 100 lists, 422 |
| `POST /api/lists/{id}` | member | `{title?, archived?}` | 204 | 401, 403, 404, 409 changed meanwhile, 422 |
| `POST /api/lists/{id}/move` | member | `{before}` | 204 | 401, 403, 404, 409 changed meanwhile, 422 |
| `POST /api/lists/{id}/cards` | member | `{title}` | 201 `CardSummary` | 401, 403, 404, 409 list archived, 5,000 cards or changed meanwhile, 422 |
| `GET /api/cards/{id}` | viewer | | `Card` | 401, 404 |
| `POST /api/cards/{id}` | member | `{title?, description?, due_at?, due_done?, archived?}` | 204 | 401, 403, 404, 409 changed meanwhile, 422 |
| `POST /api/cards/{id}/move` | member | `{list_id, before}` | 204 | 401, 403, 404, 409 target board full or changed meanwhile, 422 |
| `DELETE /api/cards/{id}` | member | | 204 | 401, 403, 404, 409 not archived or changed meanwhile |
| `POST /api/boards/{id}/labels` | member | `{name, colour}` | 201 `Label` | 401, 403, 404, 409 50 labels, 422 |
| `POST /api/labels/{id}` | member | `{name?, colour?}` | 204 | 401, 403, 404, 409 changed meanwhile, 422 |
| `DELETE /api/labels/{id}` | member | | 204 | 401, 403, 404, 409 changed meanwhile |
| `POST` and `DELETE /api/cards/{id}/labels/{label_id}` | member | | 204 | 401, 403, 404, 409 changed meanwhile, 422 |
| `POST` and `DELETE /api/cards/{id}/people/{user_id}` | member | | 204 | 401, 403, 404, 409 changed meanwhile, 422 |
| `POST /api/cards/{id}/checklists` | member | `{title}` | 201 `Checklist` | 401, 403, 404, 409 20 checklists or changed meanwhile, 422 |
| `POST /api/checklists/{id}` | member | `{title}` | 204 | 401, 403, 404, 409 changed meanwhile, 422 |
| `DELETE /api/checklists/{id}` | member | | 204 | 401, 403, 404, 409 changed meanwhile |
| `POST /api/checklists/{id}/items` | member | `{text}` | 201 `{id, text, done}` | 401, 403, 404, 409 100 items or changed meanwhile, 422 |
| `POST /api/items/{id}` | member | `{text?, done?, before?}` | 204 | 401, 403, 404, 409 changed meanwhile, 422 |
| `DELETE /api/items/{id}` | member | | 204 | 401, 403, 404, 409 changed meanwhile |
| `POST /api/cards/{id}/comments` | member | `{text}` | 201 `Comment` | 401, 403, 404, 409 changed meanwhile, 422 |
| `POST /api/comments/{id}` | member who wrote it | `{text}` | 204 | 401, 403, 404, 409 changed meanwhile, 422 |
| `DELETE /api/comments/{id}` | member who wrote it, or owner | | 204 | 401, 403, 404, 409 changed meanwhile |
| `POST /api/cards/{id}/files` | member | `{file_id}` | 204 | 401, 403, 404, 409 50 files or changed meanwhile, 422 |
| `GET /api/cards/{id}/files/{file_id}/download` | viewer | | `{url}`, valid for 5 minutes | 401, 404, 502 |
| `DELETE /api/cards/{id}/files/{file_id}` | member | | 204 | 401, 403, 404, 409 changed meanwhile |

The types are in `web/lib/api.ts`: `BoardSummary`, `Board`, `BoardList`, `Label`, `CardSummary`, `Card`, `Checklist`, `Comment`, `CardEvent`, `Archived` and `FoundCard`.
Colours are `blue`, `green`, `yellow`, `orange`, `red`, `purple`, `pink` and `grey`.

- A thing in a team that the caller is not in answers 404, the same as one that does not exist.
- An id in a body or a path that belongs elsewhere answers 422 for a list, label, person, attached file or `before`. A file to download or remove that is not on the card answers 404.
- Titles, label names and item texts are 1 to 200 characters after trimming, on one line. A description is at most 20,000 characters and a comment 1 to 20,000.
- A board holds 100 lists (archived ones too), 5,000 cards (archived ones too) and 50 labels. A card holds 20 checklists of 100 items and 50 files.
- A missing field changes nothing. `due_at: null` clears the date, and `due_at` needs a time zone. An item's `before: null` moves it to the end.
- `before` is the row to go in front of, or null for the end. An archived one, or the row itself, is refused. Archived lists and cards keep their place.
- A card can move to a list of another board of the same team. It then loses its labels and takes its history with it. A move to an archived list is refused.
- `Board` leaves out archived lists, archived cards and the cards of archived lists. Search also leaves out archived boards.
- Search finds cards whose title or description contains the text, in any letter case. `%` and `_` mean themselves. An empty text finds nothing.
- A `name` of a comment, or `by` or `person` of an activity line, is null for a member without a name; the page then shows their email from `people`. It is `"Former member"` for someone without a name who left or whose account is gone.
- A board keeps its newest 1,000 activity lines, and `Card` has the last 50 of the card.
- The files routes exist only when files are on. An attached file is the attacher's own, stays in their space, and leaves every card when they delete it.
- Removing a person from a team takes them off its cards. Their comments stay.

## Extras: base

Only when `BOARDS_ENABLED=true`, as for Boards.

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `DELETE /api/links/{id}` | member | | 204 | 401, 403, 404, 409 changed meanwhile |

The types are in `web/lib/api.ts`: `Board` with `template` and `shared`, `Card` with `links`, and `CardLink`.

- `Board` says whether it is a template (`template`) and whether a share link is on (`shared`). The link itself is never sent.
- Templates are left out of the board list, the search and the free limit. A member can still archive one and bring it back when the team is full.
- `Card.links` lists the card's links, `{id, name, url}`, oldest first.
- A comment imported with no account has `user_id` null and its writer's name as `name`.
- Leaving a team, or being removed from it, also deletes the board rules that assign that person.

## Extras: rules

Only when `BOARDS_ENABLED=true`, as for Boards.

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `GET /api/boards/{id}/rules` | viewer | | `Rule[]`, oldest first | 401, 404 |
| `POST /api/boards/{id}/rules` | member | `{trigger, action}` | 201 `Rule` | 401, 403, 404, 409 50 rules, 422 |
| `DELETE /api/rules/{id}` | member | | 204 | 401, 403, 404 |

The types are in `web/lib/api.ts`: `Rule`, `RuleTrigger` and `RuleAction`.

- A trigger is `created` in a list, `moved` to a list, `labelled` with a label, or `checklists_done` (`list_id` may be null for any list). An action is `move` (to the end of `to_list_id`), `label` or `unlabel` (`with_label_id`), `assign` (`user_id`), `tick` (every item), `done` (the due date), `due_in` (`days` from 0 to 365) or `archive`.
- A body holds exactly the fields its kind names. A missing or extra field answers 422, as does an unknown kind.
- Every list, label or person in a body must belong to the board, or to its team for a person. Otherwise 422.
- A rule cannot be edited. Delete it and make it again.
- Rules run in the same transaction as the change that set them off, oldest first. A rule never starts another rule.
- A rule with nothing to do is passed over, with no error and no activity line: a label already there, a list archived or the same as the card's, a card already archived, a person no longer in the team, a due date missing or already done.
- A rule that does something writes one activity line, kind `rule`, with the action's name (`move`, `label`, and so on) and the person it assigned.
- A `checklists_done` rule runs when a tick finishes the last open item of the card.
- Removing a person from a team, or leaving it, deletes the rules that assign them.

## Extras: share link

Only when `BOARDS_ENABLED=true`, as for Boards.

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/boards/{id}/share` | owner | | 201 `{link}`, shown once; a new one replaces the old | 401, 403, 404, 409 template |
| `DELETE /api/boards/{id}/share` | owner | | 204 | 401, 403, 404 |
| `POST /api/shared` | nobody, no sign-in | `{token}` | 200 `SharedBoard`, `Cache-Control: no-store` | 404, 422 |

The types are in `web/lib/api.ts`: `ShareLink`, `SharedBoard`, `SharedCard`, `SharedChecklist`, `SharedComment` and `SharedUrl`.

- The link is `WEB_ORIGIN/shared#token=...`, with 256 random bits. Only the SHA-256 of the token is stored, so the link cannot be shown again; a new one replaces it.
- A link that is unknown, switched off or whose board is archived gets the same 404: "That board does not exist."
- The shared board has no user ids, no email addresses, no activity and nothing archived. Files are a count only.
- A person without a name is "Team member". A comment by someone who left is "Former member", and a comment imported from Trello keeps its writer's name.
- No limit per address applies to `POST /api/shared`, because it takes no address; the token is too long to guess.

## Extras: templates

Only when `BOARDS_ENABLED=true`, as for Boards.

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `GET /api/teams/{id}/templates` | viewer | | `Templates` | 401, 404 |
| `POST /api/boards/{id}/template` | member | | 201 `BoardSummary`, a template of the team | 401, 403, 404, 409 50 templates |

`POST /api/teams/{id}/boards` also takes `template`: one of our keys, or the id of a template of the same team. Otherwise it answers 422 `That template does not exist.`

```ts
type OurTemplate = { key: string; title: string; about: string }
type TeamTemplate = { id: string; title: string; colour: string; archived: boolean }
type Templates = { ours: OurTemplate[]; team: TeamTemplate[] }
```

- `ours` are the six templates we keep: Weekly plan, Product launch, Hiring, Content calendar, Bug tracker and Event. Each has lists, labels and two to five example cards, one with a checklist.
- A team holds 50 templates, archived ones too. A template is left out of the board list, the search and the free limit.
- A board made from a template copies its lists, labels, cards with their labels, links, checklists with nothing ticked, and rules, except rules that assign a person and rules that name an archived list. It copies no people, due dates, comments, files, activity, archived things or share link.
- An owner deletes a template with `DELETE /api/boards/{id}`, as any board.

## Extras: Trello import

Only when `BOARDS_ENABLED=true`, as for Boards.

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/teams/{id}/import/trello` | member | the JSON file that Trello's menu exports | 201 `TrelloImport` | 401, 403, 404, 409 free limit, 413 over 20 MB, 422 not valid JSON, not a Trello export or over a limit |

```ts
type TrelloImport = { board: BoardSummary; counts: { lists: number; cards: number; comments: number; links: number }; left_out: Record<string, number> }
```

- Only the fields we use are read. Every field is checked by hand: a value of the wrong type, an id that repeats or points nowhere, or a date out of range is left out or dropped, and counted.
- `left_out` counts, by reason, what was not imported or was cut: `unreadable`, `repeated`, `dangling` (points to a list or card not in the file), `due` (a date that cannot be read or is out of range), `not_web` (an attachment that is not an http or https link), `extra_links` (past 50 on a card), `extra_checklists` (past 20 on a card), `extra_items` (past 100 on a checklist) and `cut` (a text longer than ours, cut to length). A reason appears only when it happened.
- Closed lists and cards come over archived. A comment keeps its writer's name as text, and `Trello member` when there is none. People are not matched to accounts.
- Trello's export holds only the latest 1,000 actions, so older comments may be missing.
- Over 100 lists, 50 labels or 5,000 cards answers 422, and nothing is made.
- The file is refused with 413 once it passes 20 MB, before anything is read. Reading runs off the event loop, and the whole import is one transaction in batches.

## Tables

Only when `TABLES_ENABLED=true`; `config.tables` is then true.
This part has books, tables, columns and rows.
Views, row history, row comments and search in a book are described after the rows.

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `GET /api/teams/{id}/books` | viewer | | `BookSummary[]`, oldest first, archived ones too, templates left out | 401, 404 |
| `POST /api/teams/{id}/books` | member | `{title, colour}` | 201 `BookSummary`, with one table "Table 1": Name (text), Notes (long text), Status (choice: To do, Doing, Done) and three empty rows, or fewer when the free rows run out | 401, 403, 404, 409 100 books, 422 |
| `GET /api/books/{id}` | viewer | | `Book`, with `samples`, the count of sample rows in the book | 401, 404 |
| `POST /api/books/{id}` | member | `{title?, colour?, archived?}` | 204 | 401, 403, 404, 422 |
| `DELETE /api/books/{id}` | owner | | 204 | 401, 403, 404 |
| `POST /api/books/{id}/tables` | member | `{title}` | 201 `{id, title}`, with one column: Name (text) | 401, 403, 404, 409 50 tables, 422 |
| `POST /api/tables/{id}` | member | `{title?}` | 204 | 401, 403, 404, 422 |
| `POST /api/tables/{id}/move` | member | `{before}` | 204 | 401, 403, 404, 422 |
| `DELETE /api/tables/{id}` | member | | 204 | 401, 403, 404 |
| `POST /api/tables/{id}/columns` | member | `{title, kind, options?}` | 201 `Column` | 401, 403, 404, 409 100 columns or title taken, 422 |
| `POST /api/columns/{id}` | member | `{title?, kind?, options?, zone?}` | 204; with `?dry=true` 200 `{lost}` and nothing changed | 401, 403, 404, 409 title taken, 422 |
| `POST /api/columns/{id}/move` | member | `{before}` | 204 | 401, 403, 404, 422 |
| `DELETE /api/columns/{id}` | member | | 204 | 401, 403, 404, 422 |

```ts
type BookSummary = { id: string; title: string; colour: string; archived: boolean }
type Book = BookSummary & { team_id: string; role: Role; people: Person[]; tables: { id: string; title: string; rows: number; columns: Column[] }[] }
type Column = { id: string; title: string; kind: Kind; options: Record<string, unknown> }
```

- A book of a team that the caller is not in answers 404, the same as one that does not exist. A role that is too low answers 403.
- `Book.people` is the team's people, as on a board. `rows` is the number of rows of each table.
- Titles of books, tables and columns are 1 to 200 readable characters after trimming. Colours are the board colours.
- Kinds: `text`, `long_text`, `number`, `checkbox`, `date`, `choice`, `choices`, `person`, `url`, `email`, `phone`, `rating`, `file`, `link`, `created_at`, `updated_at`, `created_by`, `formula`, `lookup` and `rollup`. `file` answers 422 when files are off. `created_at`, `updated_at`, `created_by`, `formula`, `lookup` and `rollup` are worked out and cannot be set: no row can hold their value (422).
- Options are strict for their kind: a field the kind does not name answers 422.
  - `number`: `decimals` from 0 to 6, and `sign` one of "", `%`, `$`, `€`, `£`, `₹`. These only say how a number is shown; the stored value keeps every digit it was given. A number with more than 15 digits before the point or 6 after it answers 422.
  - `date`: `time`, true for a date with a time, which is stored in UTC.
  - `choice` and `choices`: `choices` of `{id?, name, colour}`, at most 200. An `id` that the column already has is kept; any other gets a new one. Two choices cannot have the same name, whatever the case (422).
  - `link`: `table`, a table of the same book. The column gets a partner column in that table, titled with this table's title, or with the next number after it when that title is taken ("Projects", "Projects 2"). The partner takes one of the 100 columns of its table; a link to this table needs two places.
- The first column is the name of its table: `text`, `number` or `date`. It cannot be removed. A move or a kind change that would leave another kind first answers 422.
- A `link` or `file` column keeps its kind, and a `link` keeps its table.
- Titles of columns are unique in a table whatever their case (409).
- Removing a choice clears it from the cells that held it.
- A change of kind converts each value that its new kind can hold. A value is lost when it cannot, or when a choice it held was removed. `?dry=true` answers the number lost and changes nothing.
- A choice or choices column changed without `options` keeps its choices and their ids. Any other kind changed to a choice or choices without `options` gets the choices made from its values: the 200 most used texts, most used first, one of each name whatever the case, with colours in turn. The other values are lost.
- A date changes its time with `zone` (an IANA name, default `UTC`; an unknown one answers 422). A time becomes its day in that zone; a day becomes midnight in it. A value is lost only when this takes it outside the years 1970 to 9000.
- A change of kind writes only the changed cells, in batches of 1,000 rows.
- Deleting a link column deletes its partner. Deleting a table deletes the link columns in it and those that lead to it, with their partners.
- A `before` or a table or column from another book, or another team, answers 422 or 404.
- A row is written under its book's lock, and so is a person's removal: no change to a row is lost when someone leaves the team.
- The book page takes the same number of queries for any number of rows.
- Every change in a book tells the team's open pages with live kind `book` and the book's id, after the commit.
- `GET /api/config` says `tables`.
- `GET /api/config` says `automation_email`, which is `AUTOMATION_EMAIL`: when false, an email step's run says "Email is off here."
- `GET /api/config` says `email`: true when an email provider is set. When it is false, the form builder's "one answer an email" is off, with "Email is off here, so this cannot be used.".

### Rows and queries

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/tables/{id}/query` | viewer | `{filter?, sort?, search?, after?, limit?, zone?}` | `Page` | 401, 404, 422 |
| `POST /api/tables/{id}/rows` | member | `{rows: [{cells}], before?}` | 201 `Row[]` | 401, 403, 404, 409 table or free team full, 422 |
| `POST /api/tables/{id}/rows/change` | member | `{rows: [{id, cells}]}` | 200 `Row[]` | 401, 403, 404, 422 |
| `POST /api/tables/{id}/rows/delete` | member | `{ids}` | 204 | 401, 403, 404, 422 |
| `POST /api/rows/{id}/move` | member | `{before}` | 204 | 401, 403, 404, 422 |
| `GET /api/rows/{id}` | viewer | | `Row` | 401, 404 |
| `POST /api/rows/{id}/files/{column_id}` | member | `{file_id}` | 204, only when files are on | 401, 403, 404, 409 20 files, 422 |
| `GET /api/rows/{id}/files/{column_id}/{file_id}/download` | viewer | | `{url}`, valid for 5 minutes | 401, 404, 502 |
| `DELETE /api/rows/{id}/files/{column_id}/{file_id}` | member | | 204 | 401, 403, 404 |

Attaching or detaching a file sets the row's `updated_at`.

```ts
type Row = { id: string; cells: Record<string, unknown> }
type Cursor = { sort: (string | null)[]; position: number; id: string }
type Page = { rows: Row[]; total: number; next: Cursor | null }
```

- A row's `cells` has a key for every column of its table, `null` when empty. A file cell is a list of `{id, name}`, with the name of the file. A link cell is `{rows, total}`: `rows` is the first 100 linked rows by place then id, each `{id, name}` with the name of the row (its first column), and `total` counts all of them, however many there are. `created_at` and `updated_at` are ISO times, `created_by` a person's id or `null`.
- A filter is `{all: [...]}` or `{any: [...]}`, or a condition `{column, op, value?}`. At most 50 conditions and 5 groups deep. An empty group matches every row.
- Operators by kind. Text (`text`, `long_text`, `url`, `email`, `phone`): is, is_not, contains, not_contains, starts, ends, empty, not_empty. Number and rating: =, !=, <, <=, >, >=, empty, not_empty. Date (`date`, `created_at`, `updated_at`): is, before, after, on_or_before, on_or_after, within, empty, not_empty. Checkbox: is. Choice and person (`person`, `created_by`): any_of, none_of, empty, not_empty. Choices and link: any_of, none_of, all_of, empty, not_empty. An id list (of choices, people or rows) holds at most 200 UUIDs. Its ids are not looked up: one that is gone, or unknown, matches nothing and the filter still runs. File: empty, not_empty.
- Negative operators (is_not, not_contains, !=, none_of) also match empty cells. An operator that does not fit the kind answers 422 with the column's title.
- Text is compared without regard to case, and `%` and `_` mean themselves. `search` finds rows where a text column contains the text, a number holds it as written, or a choice's name contains it.
- Dates are compared by the day in `zone`, an IANA name (default `UTC`). `within` takes `today`, `yesterday`, `tomorrow`, `last_7_days`, `next_7_days`, `last_30_days`, `next_30_days`, `this_week` (from Monday), `this_month` or `this_year`; the last days are the days before today and the next ones after it.
- `sort` is a list of up to 3 `{column, dir}`, each column once (422 otherwise). A choice sorts by the order of its choices. Choices, link and file columns cannot be sorted. Empty values come last in each sort, in both directions; ties go by position, then id.
- `limit` is 1 to 200, 50 by default. `next` is the cursor of the last row: send it back as `after` for the next page. Paging never uses an offset. The page goes on from the row's present place when the row is still there, and from the place in the cursor when it is gone.
- A page link that does not read answers 422 "That page link is not valid.": a sort value its column cannot hold (a number with too many digits, NaN, a NUL), a time without a zone, a place outside the 32-bit range, or a sort list of another length.
- A zone that Python does not know answers 422 "Use a time zone name like Europe/London."
- A zone that Python knows but the database does not answers the same 422 only when a date filter reads it.
- A query that runs for more than 10 seconds answers 422 "That query took too long". Other database errors are not reported that way.
- Adding answers the rows as stored. A batch holds 1 to 500 rows; if one row is refused, nothing is stored and the sentence names it: `Row 2, Amount: ...`.
- A change keeps a cell that is left out, and `null` empties one. A `link` cell takes either a list of ids of rows of the linked table, which replaces all its rows (at most 100; 409 when the cell holds more than 100 now, because the rest would be lost), or `{add, remove}` lists of ids, at most 100 together, where adding a row that is held changes nothing. Both sides stay in step. A cell may hold any number of rows, and a row that is added beyond 100 is counted in `total`.
- Ids in a body or path that belong to another table, book or team answer 422, or 404 for a row or file the caller cannot see.
- A table holds 50,000 rows (409). A free team holds `FREE_TEAM_ROWS` (10,000) rows in all its books (409), counted under the team lock; falling back to free deletes nothing.
- A person cell holds team members only. When someone leaves the team, they leave every person cell of its books.
- Every change in a book tells the team's open pages with live kind `book` and the book's id, after the commit.

### Formulas, lookups and rollups

Worked-out columns hold no cells: each one is read in the query. Each is made with `POST /api/tables/{id}/columns` and changed with `POST /api/columns/{id}`, with the errors of columns.

- `formula`: options `{formula}`, a text with a column of the table written as `{Column title}`. A brace or a backslash inside a title is written as `\}` or `\\`. The formula is stored with column ids and shown with the present titles, so a renamed column keeps working. Its options come back as `{formula, result}`, where `result` is `text`, `number`, `checkbox`, `date` or `moment`, the type the formula gives.
- A formula is at most 5,000 characters and 30 levels deep (422). Its parts are literals (numbers, `"text"` with `\"` and `\\` inside, `TRUE`, `FALSE`), column references, the operators `-` (unary), `* /`, `+ -`, `&`, then `= != < <= > >=` (weakest), and the functions IF, AND, OR, NOT, ROUND (places 0 to 6), ABS, MIN, MAX, LEN, UPPER, LOWER, TRIM, LEFT, RIGHT, CONTAINS (no regard to case), TODAY, NOW, DATEADD (days, weeks, months or years), DATEDIFF (days, hours, weeks, months or years, hours for moments only), YEAR, MONTH, DAY and BLANK. Function names are in any letter case.
- A formula is checked before it is stored, and each refusal is a 422 with a sentence. A syntax error names its place: `Position 14: a ) is missing.` An unknown title: `There is no column called Nope in this table.` A wrong type: `ROUND needs a number.`, `+ needs numbers.`, `IF needs two results of the same type.`, `DATEADD takes days, weeks, months or years as text in the last place.`. A result that is not one of the five types: `A formula must give text, a number, a checkbox, a date or a moment.`
- Columns read as: text kinds as text; a choice as its name; choices, person, created_by and link as their names joined with `, ` in place order (a person with no name reads as `Team member`, never an email address); rating as a number; a checkbox is never empty. A file column cannot be used (422).
- Empty values: in `+` and `-` an empty side counts as 0, unless both are empty; in `*` and `/` the result is empty; `&`, MIN and MAX skip an empty side; `=` and `!=` treat empty as a value; `< <= > >=` with an empty side are false. Dividing by 0 is empty. A text result that is empty is empty.
- No value makes a formula fail: a number of 10^15 or more is empty, numbers are rounded to 6 places, a date outside the years 1970 to 9000 is empty, and text is cut to 20,000 characters at each `&` and in the result. Sizes given to DATEADD, LEFT, RIGHT and ROUND are clamped.
- Dates and moments use the zone of the request; routes without a zone use UTC.
- `lookup`: options `{link, column}`: a link column of this table and a column of the linked table. A lookup cell is `{values, total}`: `values` are the first 100 linked values by place, as text (names where the target holds ids), and `total` counts all of them. A lookup filters as text, on its values joined with `, `, and cannot be sorted. A lookup cannot show a link, file or lookup column (422).
- `rollup`: options `{link, column?, count}`, `count` one of `count` (no column), `filled`, `sum`, `average`, `min`, `max`. `sum` and `average` need numbers; `min` and `max` need numbers or dates; the others need a column of the linked table (422 with a sentence). With no linked row, count, filled and sum are 0, and the rest are empty. A sum is the same limits as a number.
- A worked-out column that leads back to itself, through any columns of the book, is refused: `"Price with tax" leads back to itself.` (422), named by the title of the column being saved. A total of more than 500 steps, counted as it is walked, is refused: `"Price with tax" has more than 500 steps. Use fewer columns in it.` (422). A chain of more than 100 columns is refused: `"Price with tax" leads through more than 100 columns. Use fewer of them.` (422).
- A column that a formula, lookup or rollup needs cannot be removed or changed in kind or options when the total would no longer work out: `"Price with tax" uses this column.` (409), named by the title of the total that would break, also with `?dry=true`. A move of a column that would make a loop through the names of the rows is refused in the same way (409) with the loop's sentence, which is named by the total that loops. A link is refused this way when a lookup or rollup on either side reads it. Removing a table counts only the totals outside it.
- A formula with a result of text, number or date may be the name column; the name of a linked row is then its value.
- Changing a column to a worked-out kind drops its values, and `?dry=true` counts them. Changing a worked-out column to another kind keeps the values that fit, as text in UTC for a moment.
- A page's worked-out values come in one query, however many rows and columns it has.

### Summary

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/tables/{id}/summary` | viewer | `{filter?, search?, zone?, by?, step?, split?, measures}` | `TableSummary` | 401, 404, 422 |

```ts
type SummaryGroup = { key: unknown; split: unknown; values: unknown[]; count: number }
type TableSummary = { groups: SummaryGroup[]; more: number; total: number }
```

- `measures` is 1 to 20 of `{measure, column?}`.
- `count` takes no column; `filled` and `empty` take any column; `checked` needs a checkbox; `sum` and `average` need numbers; `min` and `max` need numbers or dates.
- Every measure but `count` needs a column of this table of a fitting kind (422).
- `by` and `split` are columns of this table, except long text, file and lookup (422).
- Without `by`, one group has key `null` and holds all rows; without `split`, every group has split `null`.
- `step` is `day`, `week` (from Monday), `month` or `year`, in `zone`.
- A date or date-with-time column in `by` or `split` needs a step, and both use the same one; a step with no date column is 422.
- A key is the choice's id, the person's id, `{id, name}` for a linked row, the number as text, the day as ISO, a checkbox as true or false, or the text itself; an empty row has key `null`.
- A checkbox is never empty: a cell that is not set counts as false.
- A choices or link column counts a row once in each of its values.
- `values` follow `measures`: counts are numbers; `sum` is text, `0` when nothing is summed; `average` is text rounded to 6 places, `null` when nothing is summed; `min` and `max` are text for numbers, ISO days, or ISO moments in `zone`, `null` when empty.
- Groups are ordered: choices in their own order; numbers, days and checkboxes ascending; other keys by count, most first, then by name (a person's name, or `Team member`; a linked row's name); empty last.
- At most 200 groups and 50 split values are listed; `more` counts the groups left out, so nothing is cut silently.
- `total` counts the rows that the filter and search keep.
- `filter`, `search` and `zone` work as on the query route, with its timeout (422) and its errors.
### Views

Each table has views. A new table, and a table of the migration, starts with a grid view "Grid". The book page (`Book.tables[].views`) lists them in order, with the same number of queries for any number of tables.

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/tables/{id}/views` | member | `{title, kind, options?}` | 201 `TableView` | 401, 403, 404, 409 50 views, 422 |
| `POST /api/views/{id}` | member | `{title?, options?}` | 204; `options` replaces all options | 401, 403, 404, 422 |
| `POST /api/views/{id}/move` | member | `{before}` | 204 | 401, 403, 404, 422 |
| `POST /api/views/{id}/copy` | member | | 201 `TableView`, titled with " copy" (cut to 200 characters) | 401, 403, 404, 409 50 views |
| `DELETE /api/views/{id}` | member | | 204 | 401, 403, 404, 409 the last view |

```ts
type TableView = { id: string; title: string; kind: "grid" | "board" | "calendar" | "gallery" | "chart"; options: Record<string, unknown> }
```

- The kind is set on creation and does not change.
- A column is picked by its family, as the query route reads it: a formula, lookup or rollup counts as the family its values have (a formula is its result, a rating a number). The grouping and chart rules are the summary route's, so a view that saves also runs in the summary.
- Options are strict for their kind. Every kind takes `filter` (checked by compiling it, as the query route does), `sort` (up to 3 `{column, dir}`, each column once, not a choice list, link or file), `hidden` and `order` (column ids; the name column cannot be hidden) and `widths` (column id to 60 to 800).
- `grid`: `group` (a column that is not long text, file or lookup) and `height` (`short`, `medium` or `tall`).
- `board`: `by` (a choice column), required.
- `calendar`: `date` (a date or a moment, including a formula that gives one), required, and `end` (the same kinds).
- `gallery`: `cover` (a file column).
- `chart`: `chart` (`bar`, `line`, `pie` or `number`), `measure` (`count`, `filled`, `empty`, `sum`, `average`, `min`, `max` or `checked`), `column` (not for `count`; `checked` needs a checkbox, `sum` and `average` a number, `min` and `max` a number or a date), `by` and `split` (any column but long text, file and lookup), and `step` (`day`, `week`, `month` or `year`), required when `by` or `split` is a date and refused otherwise.
- A view's columns are checked on every save. A change to a column, or its removal, that a view can no longer take answers 409 `The view "Open" uses this column.`, with `?dry=true` too. The columns a view only shows, sorts, hides, orders, sizes, groups under a grid, or uses as a calendar end or a gallery cover are taken out of the view on removal.
- Moving a column to the front is checked like a removal: it answers 409 when a view hides the column that becomes the name, or when a formula, lookup or rollup would loop, make a total of too many steps, or no longer work out.

### Row history

A change of cells, links or files writes one entry for the row in its transaction. Creating a row writes none. Only the cells that differ are kept, and nothing is kept when none does. A row keeps its last 50 entries. Text is kept up to 1,000 characters. A link or file cell is kept as the names at that time: `{names, count}`, at most 20 names.

| Route | Who | Answer | Errors |
|---|---|---|---|
| `GET /api/rows/{id}/history` | viewer | `HistoryChange[]`, newest first | 401, 404 |

```ts
type HistoryChange = { id: string; who: string; at: string; cells: { column_id: string; title: string; kind: string; old: unknown; new: unknown }[] }
```

- `who` is the name of the person who made the change, or "Former member" when they left the team, or "Team member" when they have no name.
- A value is shown as the kind it had when it was written, so a text that became a person shows its text. A choice shows its present name, "Removed choice" when it is gone; a person shows their present name, or "Former member" when they left. A column that is gone is left out.
- Formula, lookup and rollup columns are left out: they hold no cells. A linked row is named by the first column of its table as it reads, so a formula name works.
- No email address is ever shown.

### Row comments

The same rules, limits and answers as comments on a card: a member writes, each person changes or deletes their own comment, and an owner may delete any. At most 1,000 a row (409 `A row holds 1000 comments.`).

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `GET /api/rows/{id}/comments` | viewer | | `Comment[]`, oldest first | 401, 404 |
| `POST /api/rows/{id}/comments` | member | `{text}` | 201 `Comment` | 401, 403, 404, 409, 422 |
| `POST /api/row-comments/{id}` | member, author | `{text}` | 204 | 401, 403, 404, 422 |
| `DELETE /api/row-comments/{id}` | member, author or owner | | 204 | 401, 403, 404 |

`GET /api/rows/{id}` now also answers `comments`: the number of comments on the row.

### Search in a book

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/books/{id}/search` | viewer | `{search}` | `SearchHit[]`, by table order, then row place | 401, 404, 422 |

```ts
type SearchHit = { table_id: string; row_id: string; name: string; column_id: string; text: string }
```

- The rows are the query route's search: text, lookup, number and choice values are searched, formulas included, in any letter case; `%` and `_` mean themselves.
- A row the SQL finds is always shown with the piece of the value that holds the text. The name is the first column as the query route shows it.
- A row gives one hit, at its first matching column. `text` is a piece of up to 200 characters around the hit. At most 20 rows a table and 100 in all.
- A blank search answers an empty list. The ten seconds are for the whole search, not for each table: each table gets what is left, and with nothing left the answer is the query route's 422.

### CSV export

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/tables/{id}/export` | viewer | `{view?, filter?, search?, sort?, hidden?, zone?}` | `text/csv`, streamed | 401, 404, 422 |

```ts
type TableExport = { view?: string | null; filter?: unknown; search?: string | null; sort?: { column: string; dir: "asc" | "desc" }[]; hidden?: string[]; zone?: string }
```

- The file starts with a UTF-8 byte order mark. Its name is the table's title, with each character that is not a letter, a digit, a space or one of `-_.` written as `_`; a header holds only plain text, so the name is also given in UTF-8 (`filename*`).
- With `view`, the file takes the view's filter, sort, hidden columns and order. A field the body sends (even as `null` or `[]`) replaces the view's. `view` must be a view of this table (422).
- The columns are those of the view's order, then the table's order, without the hidden columns. The first column cannot be hidden (422).
- The rows are the query route's rows: the same filter, search, sort and zone, with its statement timeout (422). The first batch is read before the answer starts, so a timeout there is answered with the query route's sentence. A later batch that runs out of time ends the file early.
- A choice shows its name, a choices column the names joined with `, `, a person their name (`Team member` when they have none, never an email address), a link the names of its linked rows (the first 100), a file its file names, a lookup its values, a checkbox `Yes` or `No`, a date as it is, a moment in the request's zone.
- A number stays a number as stored. A text, name or formula text that begins with `=`, `+`, `-`, `@`, a tab, or a line break gets an apostrophe in front, so a spreadsheet does not run it. The header is written the same way.
- Rows are written in batches of 200 and each is read in a session of its own.

### CSV import

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/teams/{id}/import/csv/look` | member | the file, as the raw body | `CsvLook` | 401, 403, 404, 413, 422 |
| `POST /api/teams/{id}/import/csv?into=...` | member | the file, as the raw body; `into` in the query, as JSON | 201 `CsvImported` | 401, 403, 404, 409 a team holds 100 books, a book 50 tables, a free team or a table its rows, 413, 422 |

```ts
type CsvLook = { columns: { title: string; kind: string; samples: string[] }[]; rows: number }
type CsvInto = { into: "book"; title: string; colour: string } | { into: "table"; book: string; title: string } | { into: "existing"; table: string; columns: { from: string; to: string }[] }
type CsvImported = { book_id: string; table_id: string; rows: number; left_out: Record<string, number> }
```

- The file is refused when it is larger than 20 MB (413) before any of it is read. An empty file answers 422.
- The separator is a comma, a semicolon or a tab: the one that gives the first line the most fields. The text is UTF-8 with or without its byte order mark, UTF-16 with its mark or, without one, when the empty bytes are every second byte, else Windows-1252.
- The first line holds the titles. An empty title becomes `Column N`, N being its place, and a repeat gets ` 2`, ` 3` and so on, whatever the case. A title is cut to 200 characters.
- A file has at most 100 columns (422). A line whose cells are all empty is not a row. A short line is filled with empty cells, and a cell past the last column is left out.
- Each kind is guessed from every value of its column, in this order: `checkbox` (yes, no, true, false, in any case), `number`, `date` (all days `2026-12-31`, or all moments with their zone), `url`, `email`, `choice` (at most 20 different values, each used twice on average, at most 60 characters, each a readable name), `long_text` (a line break, or more than 1000 characters), else `text`. A date in another form, such as `01/02/2026`, stays text.
- The first column is the name of its table, so a guess other than `text`, `number` or `date` becomes `text`.
- `samples` are the first three values that are not empty, each cut to 100 characters.

Import (`into` is one of three, as JSON in the query, so `into={"into":"book",...}`):

- `book`: a new book, coloured as given, with one table of the same title holding the file's columns and rows. The importer is the creator of each row.
- `table`: a new table of a book (a book of this team, else 422), with the file's columns and rows.
- `existing`: an existing table of this team. `columns` pairs a title of the file (`from`, as the look gives it) with a column of the table (`to`), each title and each column once (422). A file column that is not paired is not imported. A link, person, file, `created_at`, `updated_at`, `created_by`, formula, lookup or rollup column cannot be a target (422).
- A new book or table takes each file column with the kind it was guessed to be. Its choices are the names found in the file, in the order they first come, and no choice is made for an existing table.
- A cell that does not fit its column's kind is left empty and counted in `left_out` under the column's title. An empty cell is not counted. Each kind is read as follows: a checkbox takes `yes`, `no`, `true` or `false`; a choice is found by its name, in any case; a choices column takes its names joined with `, ` (or one name that holds commas); a date takes `YYYY-MM-DD`, and a column that keeps a time takes that day at midnight UTC or a moment with its zone; every other kind takes its usual check.
- A line whose cells are all empty is not a row.
- The limits are checked under the team's lock before anything is made, and a refusal makes nothing: 100 books a team, 50 tables a book, the free team's rows and a table's 50,000 rows (409). A file of more than 100 columns is 422.
- Rows are written in one transaction, in batches of 1,000, with the team and the book locked. The answer is sent after the commit, and the team's open pages are told with live kind `book`.

### Public view link

A view can be shared with anyone who has its link. Off by default.

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/views/{id}/share` | owner | | 201 `ViewLink`, shown once; a new link replaces the old one | 401, 403, 404 |
| `DELETE /api/views/{id}/share` | owner | | 204 | 401, 403, 404 |
| `POST /api/views/{id}/share/columns` | owner | `{columns}` | 204 | 401, 403, 404, 409 the view is not shared, 422 |
| `POST /api/shared/view` | nobody (no account) | `{token, search?, after?}` | `SharedView`, `Cache-Control: no-store` | 404, 422 |

```ts
type ViewLink = { link: string }
type SharedView = { title: string; kind: ViewKind; options: Record<string, unknown>; columns: SharedColumn[]; rows: TableRow[]; next: TableCursor | null; summary: TableSummary | null }
```

- The link is `{web origin}/shared/view#token={token}`. The token is random; only its SHA-256 hash is stored. The book page's views say `shared`: the ids of the columns of the link, or `null` when the view is not shared.
- A new link keeps the columns the view shows at that moment (not hidden, in the view's order). A column added later is not public until `share/columns` names it. `columns` must be columns of this table, each once (422); an empty list is allowed.
- A column is public when the link keeps it, it still exists and the view does not hide it. Columns are answered in the order the link keeps them.
- The view's options are answered without the filter, and without any column that is not public (its `sort`, `hidden`, `order`, `widths`, `group`, `cover`, `end`, `by`, `date`, `split` and `column` lose it). A formula, lookup or rollup column has `options: {}`, so neither its text nor the columns it reads are shown.
- A cell shows a person's name (`Team member` when they have none), `created_by` likewise, a link `{names, total}`, a file its count, and a formula, lookup or rollup its value. Never a user id, an email address, a comment, a history entry or a file download.
- `search` looks in the public columns only. The view's sort uses the public columns only. The view's filter applies even when it names a column that is not public, and the answer does not show it.
- A page is 50 rows, paged by `next` as the query route pages. Nothing else is counted.
- A chart answers `rows: []` and its `summary`, which is the summary route's shape, when its `by`, `split` and `column` are public; otherwise `summary` is `null`.
- A link column's `options` are `{}`: they name a table by its id. A formula, lookup or rollup has `{}` too.
- In a chart's `summary`, a group's `key` or `split` of a person, `created_by` or link column is `{name}`, never an id: a person's name, or a linked row's name. Two people with one name are two groups.
- The view's sort on a person or `created_by` column is not used on the public page, since a page link would carry the person's id. `options.sort` leaves it out too.
- An unknown link, a stopped one, one whose view was removed, and one in an archived book answer the same 404 `That view does not exist.`
- Every change to a link tells the team's open pages with live kind `book` and the book's id, after the commit.


### Forms

A form adds rows to its table. Set `FORM_KEY` when `TABLES_ENABLED` is true; the server does not start without it.

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `GET /api/tables/{id}/forms` | viewer | | `TableForm[]`, oldest first | 401, 404 |
| `POST /api/tables/{id}/forms` | member | `{title, about?, thanks?, open?, fields}` | 201 `TableForm` | 401, 403, 404, 409 20 forms, 422 |
| `POST /api/forms/{id}` | member | `{title?, about?, thanks?, open?, fields?}` | 204 | 401, 403, 404, 409 the form uses a column or it is a form app, 422 |
| `POST /api/forms/{id}/copy` | member | | 201 `TableForm` | 401, 403, 404, 409 20 forms or a form app |
| `DELETE /api/forms/{id}` | member | | 204 | 401, 403, 404 |
| `POST /api/forms/{id}/limit` | owner | `{daily_limit}` | 204 | 401, 403, 404, 422 |
| `POST /api/forms/{id}/share` | owner | | 201 `FormLink`, shown once; a new link replaces the old one | 401, 403, 404 |
| `DELETE /api/forms/{id}/share` | owner | | 204 | 401, 403, 404 |
| `POST /api/forms/show` | nobody (no account) | `{token}` | `PublicForm`, `Cache-Control: no-store` | 404 |
| `POST /api/forms/send` | nobody (no account) | `{token, cells, trap?}` | 201 `{thanks}`, `Cache-Control: no-store` | 404, 409 and 429 "This form takes no more answers today.", 422 |
| `POST /api/forms/confirm` | nobody (no account) | `{token}` | 201 `{thanks}`, `Cache-Control: no-store` | 404, 409 the form's closed word, 422 |
| `POST /api/forms/progress` | nobody (no account) | `{token, event, question?}` | 204, `Cache-Control: no-store` | 404, 422 |
| `GET /api/forms/{id}/frame` | nobody (no account) | | 200 the frame policy as text, also in `Content-Security-Policy`, `Cache-Control: no-store`; only for a form app with an open link | 404 |
| `POST /api/forms/file` | nobody (no account) | `{token, question, name, size, type}` | 201 `{id, secret, upload}`, `Cache-Control: no-store`; only with `STORAGE_PROVIDER` and a form app | 404, 422, 429, 409 the form takes no more files |
| `POST /api/forms/file/finish` | nobody (no account) | `{token, id, secret}` | 204, `Cache-Control: no-store` | 400 not the file sent or not its kind (removed), 404, 409 not arrived, 502 |

```ts
type FormField = { column: string; label: string; help: string; required: boolean }
type TableForm = { id: string; title: string; about: string; thanks: string; open: boolean; daily_limit: number; shared: boolean; fields: FormField[] }
type FormLink = { link: string; embed: string | null }
type PublicForm = { title: string; about: string; fields: { id: string; kind: TableKind; label: string; help: string; required: boolean; choices: { id: string; name: string }[] }[] }
```

- A field's `column` is a column of this table of kind `text`, `long_text`, `url`, `email`, `phone`, `number`, `checkbox`, `date`, `choice`, `choices` or `rating`; any other kind answers 422. Each column is asked once (422). `label` is 1 to 200 readable characters; `help`, `about` and `thanks` are up to 20,000 characters; `fields` holds 1 to 100 fields.
- Removing a column that a form asks for, or changing its kind to one a form cannot take, answers 409 `The form "{title}" uses this column.`. A dry run answers the same, and nothing changes.
- A new form has `daily_limit` 200 and no public link. A copy has the same fields, title "{title} copy" (cut to 200 characters), and no public link.
- Members make, change, copy, delete and close forms. Only an owner makes or removes the public link, or changes `daily_limit` (0 to 100,000).
- The public link is `{web origin}/form#token={token}`. Only the hash of its token is stored.
- `show` answers the title, the about text and the fields, and nothing else of the table. A field's `id` is its column id, the key its answer uses. Only a choice field has choices, their ids and names.
- `send` checks each value as a member's cell is checked. A `cells` key that is not a field of the form answers 422 `Pick a field of this form.`. An empty required field answers 422 `{label} is required.`. A value that does not fit answers 422 `{label}: {reason}`.
- An answer adds one row with no `created_by`, and the team's open pages get the live change with kind `book`.
- Each answer is counted per form per UTC day. `daily_limit` caps all answers of the day. `FORM_ANSWERS_A_DAY` (10) caps the answers of one email: the email is the first email field given in the answer. An answer with no email counts toward `daily_limit` only.
- Over any limit, or with no row left in the table or the free team, the answer is refused with 429 (one email) or 409 (anything else), both with `This form takes no more answers today.`. No answer says why.
- The email is kept only as an HMAC-SHA256, keyed with `FORM_KEY`, of the day and the lowercased email. Counts for days before yesterday are deleted on each answer to the form.
- A filled `trap` answers 201 `{thanks}` as a real answer would, and keeps nothing and counts nothing.
- An unknown link, a closed form (`open` false), a removed form and a form in an archived book answer the same 404 `That form does not exist.`.
- The two public routes pass the Origin check as the shared board does.
- Answers are written under the team's and the book's lock, so two answers for the last free row give one row.


### Templates

Six templates are ours, in code. A team can keep one of its books as a template.

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `GET /api/teams/{id}/book-templates` | viewer | | `BookTemplates` | 401, 404 |
| `POST /api/books/{id}/template` | member | `{rows?}`, optional | 201 `BookSummary`, a template of the team | 401, 403, 404, 409 50 templates |

`POST /api/teams/{id}/books` also takes `template`: one of our keys, or the id of a template of the same team. Otherwise it answers 422 `That template does not exist.`

```ts
type OurBookTemplate = { key: string; title: string; about: string }
type BookTemplates = { ours: OurBookTemplate[]; team: BookSummary[] }
```

- `ours` are Stock list, Clients, Spending, Content plan, Habits and Events. Each has tables with their columns, views and three to six example rows. Events also has a sign-up form, which is not public.
- Dates in the examples are days from the day the book is made.
- A book made from one of ours runs the same checks and writes as the routes, so a template cannot hold what a route would refuse. Its example rows are checked against the free row limit, and a team without room for them gets 409 with the usual sentence.
- A book made from a template of the team copies its tables, columns, views, forms and rows, and its rows are checked against the free limit.
- `POST /api/books/{id}/template` copies the tables, columns, views and forms. The rows are copied only when the body says `rows: true`. A copy takes no people (a person column keeps its kind, not its cells), no files, comments, history or public links, and no record of who made a row. Every id in a copy is new, and each choice, link, view option and formula refers to the new ids.
- Templates are left out of the book list, the book limit (100 books) and the free row limit. A team holds 50 templates.

### Ask your data

A question about a book, in words. The model answers one query in the shapes of the query and summary routes, and only ids that the book lists. Our code runs it and does all the counting. Every route here needs AI to be on (`config.ai`); without it, 404.

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/books/{id}/ask` | viewer | `{text, zone?}` | 200 `AskAnswer` | 401, 403 AI is for its owner only here, 404, 422, 429, 502 |
| `GET /api/books/{id}/asks` | viewer | | `AskTurn[]`, the person's last five, oldest first | 401, 404 |
| `DELETE /api/books/{id}/asks` | viewer | | 204, the person's questions in the book are removed | 401, 404 |
| `DELETE /api/books/{id}/asks/{turn}` | viewer | | 204, one of the person's questions is removed | 401, 404 (someone else's, or unknown) |
| `POST /api/teams/{id}/ai-reads-rows` | owner | `{on}` | 204 | 401, 403, 404 |

```ts
type AskAnswer = { id: string; sentence: string; table: string | null; number: unknown; rows: TableRow[]; groups: TableSummary | null; by: string | null; split: string | null; labels: string[]; how: string[]; draft: { filter: unknown; sort: { column: string; dir: "asc" | "desc" }[] } }
type AskTurn = { id: string; question: string; sentence: string; created_at: string }
```

- The model answers `answerable`, a table, a filter, a sort, measures, `by`, `split` and `step`. A query with no measures, `by` or `split` gives rows: the number is the count, and `rows` holds up to 200 of them in the order of the sort. Otherwise it gives groups in `groups`, or one value as the number when there is no `by` or `split`.
- When the book cannot answer, or names a table that is not in it, the answer is the sentence `This book cannot answer that.` with no table. When a check refuses the query, the same sentence comes with the check's reason after it.
- Without the owner's switch, the model sees only the titles, kinds and choices of the book, and our code writes the sentence, such as `Found 3 rows in Clients.`
- The model is never given the email or phone columns, nor the columns hidden in the table's first view: not their titles in the outline, not their cells in the rows. A query that names a column the model was not given gets the sentence `This book cannot answer that.`
- With `ai_reads_rows` on, the model gets up to 200 matching rows, in the shown cells, without person or file cells, to write the sentence. If the model cannot write it, our sentence stands.
- `how` is the query in plain lines. `draft` is the filter and sort as a view keeps them, every row when the book could not answer: the web opens the table with them as a view that is not saved.
- The turns are kept for the person who asked, only the last five per book, and the last five are sent with the next question.
- A viewer may ask. Only the owner of the AI account may ask at all (`CLAUDE_CLI_OWNER_EMAIL`), as for every AI route.
- The owner's switch is off by default. The team page says what it sends.


## Meetings

Only when `MEETINGS_ENABLED=true`; `config.meetings` is then true.
They also need `STORAGE_PROVIDER`, `QUEUE_PROVIDER` and `TRANSCRIBE_PROVIDER`. Without them, creating a meeting or sending a part gets 409 with the names of the settings missing.
A meeting belongs to its owner. It is private until the owner shares it with one team; then the team's members read it, and only the owner changes, shares, stops or deletes it.
Someone who is not the owner and cannot see the meeting gets the same 404 as for an unknown id.

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `GET /api/meetings` | signed in | | `{meetings: Summary[], missing: string[]}`, newest first, 200 at most | 401 |
| `POST /api/meetings` | signed in | `{title}` | 201 `{id}` | 401, 409 settings missing, 422 |
| `GET /api/meetings/{id}` | owner or team | | `Shown`: its parts, notes, tasks and the day each part's audio goes | 401, 404 |
| `POST /api/meetings/{id}` | owner | `{title}` | 204 | 401, 403, 404, 422 |
| `DELETE /api/meetings/{id}` | owner | | 204; the audio is removed now, or by the daily clean-up | 401, 403, 404 |
| `POST /api/meetings/{id}/share` | owner, member of the team | `{team_id}` | 204 | 401, 403, 404 |
| `DELETE /api/meetings/{id}/share` | owner | | 204, the meeting is private again | 401, 403, 404, 409 not shared |
| `POST /api/meetings/{id}/stop` | owner | `{seconds}` (0 to 86400) | 204; when every part is heard the notes are written | 401, 403, 404, 409 stopped already, 422 |
| `POST /api/meetings/{id}/parts` | owner | `{number, size, content_type}` | 201 `{url, headers}`, the address to send the part to | 401, 403, 404, 409 setup, stopped or already here, 422, 502 |
| `POST /api/meetings/{id}/parts/{number}/finish` | owner | | 204; the part is checked in storage and sent to be heard | 401, 403, 404, 409, 422 not all there, 502 |
| `POST /api/meetings/{id}/parts/{number}/retry` | owner | | 204; a failed part, or one left transcribing for 15 minutes | 401, 403, 404, 409 |
| `POST /api/meetings/{id}/parts/{number}/text` | owner | `{text}` | 204; only a heard part | 401, 403, 404, 409, 422 |
| `POST /api/meetings/{id}/notes/write` | owner | | 204; the notes are written again, when failed or left writing for 15 minutes | 401, 403, 404, 404 AI off, 409 not ready, 429 |
| `POST /api/meetings/{id}/notes` | owner | `{summary, decisions, tasks: [{id, text}]}` | 204; corrects the notes that are ready, with each task of them once | 401, 403, 404, 409 not ready, 422 |
| `POST /api/meetings/{id}/tasks/{task_id}/card` | any who can see the meeting, member of the board's team | `{board_id, list_id}` | 201 `{card_id}` | 401, 403, 404, 409 already has a card, 409 archived, 422 |

- `Summary` is `{id, title, mine, team_id, started_at, seconds, state, notes_state}`. `state` is `recording` or `stopped`. `notes_state` is `none`, `writing`, `ready` or `failed`.
- A part has a number from 1 to 100 and is one complete file of up to 5 minutes, up to 20 MB, in ogg, webm, mp4, mpeg or wav. A part is `uploading`, `uploaded`, `transcribing`, `done` or `failed`. A part sent again while it uploads takes the new size.
- `Shown` holds `parts` as `{number, state, text, problem, audio_until}`, the notes as `summary` and `decisions`, `tasks` as `{id, text, who, when, made, card_id}`, and `missing`, the settings that are not set. `who` is `{text, user}`, and `user` is set only when exactly one team member has that name. `when` is `{text, day}`, and `day` is set only for a real date written as 2026-01-31.
- Parts go straight from the browser to storage. Storage is checked for the part's size when it is finished, and a part that does not match gets 422.
- Each heard part is text by the speech to text platform, read in full. A failed part says why, and can be tried again.
- When the meeting has stopped and every part is heard, the notes are written by AI in pieces of 12,000 characters, then joined: one summary, all decisions and all tasks in order. A meeting over 40 pieces is refused with a sentence. One AI request is taken for the notes, and a request that fails gives it back. Writing notes again takes one request.
- A task becomes a card only when the person picks a board and a list they are in. A task makes one card at most. The card is made by the same rules as on a board, and gets the member and the day (at 00:00 UTC) that the meeting matched, if any.
- Transcripts and notes lose NUL and other control characters (not tab, line feed or return) before they are saved.
- Audio is deleted `MEETING_AUDIO_DAYS` (30) days after the recording, by the daily clean-up job at 03:23 UTC, and with the meeting. The text stays. `audio_until` shows the day.
- AI for a meeting follows `ai_for`: with `claude_cli`, only the owner may write notes.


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
| `POST /api/presence` | `{kind: "book" or "board", id, row?, column?, card?, editing?}` | 204 | 401, 404 not on your team, or a row, column or card not on that book or board, 422 a place that does not fit its kind |

- An event holds only `{kind, id}`, with kind `files`, `account`, `assistant` or `board`. The page then reads the data from the API.
- Presence is the one event with more than `{kind, id}`. A viewer or member sends where they are, at most once a second: a message sooner than that is dropped with a 204, and nothing is read or sent for it. The team's members are read once for each message that is sent, and it goes to each member of the team on their own channel: `kind` `presence`, `id` the person, `name` (`Someone` when unnamed), `place`, `box` the book or board id, `row`, `column`, `card` (empty when not given), `editing` (`1` or `0`) and `time`. A cell is `row` with `column`; `editing` needs both. No cell or card value is sent, and nothing is stored: a place not sent for 15 seconds is gone. Outsiders and public pages get nothing.
- A `book` place holds a row, and a column only with its row. A `board` place holds a card only. A book has no card, a board no row or column.
- After a change to a board, every member of its team gets `board` with the board's id.
- A failed publish never fails the request that caused it.

## Assistant

Only when `ASSISTANT_ENABLED` and `ASSISTANT_OWNER_EMAIL` are set.
Every route answers 404 to anyone but that account with a confirmed email; `user.assistant` is true for it.
[assistant.md](assistant.md) says what it does and asks. The answer types are in `web/lib/api.ts`.

| Route | Body | Answer | Errors |
|---|---|---|---|
| `GET /api/assistant` | | everything on the page; `voice_seconds` is the longest recording, or null when voice is off; `budget.spent_usd` and `budget.limit_usd` are decimal text in dollars, made from the billionths without floats | |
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
| `GET /api/assistant/browser` | | `{on, running, sites: [{host, created_at}]}`; `on` when `ASSISTANT_BROWSER_URL` is set, `running` when Chrome answers at that address | 404 |
| `POST /api/assistant/browser/sites` | `{address}`, a web address or a bare name | 201 `{host, created_at}`, the host in lower case without `www.` | 404, 409 already on the list or 50 sites, 422 not a public name |
| `DELETE /api/assistant/browser/sites/{host}` | | 204 | 404 |
| `GET /api/assistant/google` | | `AssistantGoogle`: `{ready, grants: [{service, connected, gone}]}`, for `mail` and `calendar`; `ready` when the client and `ASSISTANT_KEY` are set | 404 |
| `GET /api/assistant/google/start?service=mail` or `calendar` | | 303 to Google, with a cookie of 10 minutes that holds the state and the PKCE verifier | 404 no client set, 409 no `ASSISTANT_KEY`, 422 service |
| `GET /api/assistant/google/callback` | Google's `code` and `state` | 303 to `/assistant?google=mail-connected`, `calendar-connected`, `mail-not-ticked`, `calendar-not-ticked`, `cancelled` or `failed` | |
| `DELETE /api/assistant/google/{service}` | | one `AssistantGrant`, `{service, connected, gone}` with `connected` false, after revoking the grant at Google when it answers | 404, 422 service |

The refresh token is sealed with `ASSISTANT_KEY` and is never logged or sent to the model.
Google's refusal of a grant marks it `gone`; the tools then say to connect again.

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

### Describe, change and undo

Needs `TABLES_ENABLED=true` and AI on (see "AI for the app"); each AI call takes a daily request.

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/teams/{id}/describe` | member | `{text, colour?}` | `text/event-stream`: `title`, `table`, `column`, `view`, `form` and `rows` as each is saved, then `done` with `{book, left_out}` | 401, 403, 404 AI off or unknown team, 409 100 books, 422, 429, 502 |
| `POST /api/books/{id}/change` | member | `{text}` | 200 `ChangeOut`: what was made at once, and the removals waiting for a second call | 401, 403, 404, 422, 429, 502 |
| `POST /api/books/{id}/change` | member | `{plan}` | 200 `ChangeOut` with the removals done | 401, 403, 404 unknown or not waiting, 409 a removal is blocked, 422 |
| `POST /api/books/{id}/undo` | member | | 204 | 401, 403, 404, 409 nothing to undo, a removal, or changed since |
| `DELETE /api/books/{id}/samples` | member | | 204, removes the sample rows only | 401, 403, 404 |

```ts
type ChangeOut = { done: string | null; left_out: string[]; plan: string | null; remove: string[] }
type DescribeEvent = { event: 'title' | 'table' | 'form'; data: { id: string; title: string } } | { event: 'view'; data: { id: string; table: string; title: string; kind: string } } | { event: 'column'; data: { id: string; ids: string[]; table: string; title: string; kind: string } } | { event: 'rows'; data: { table: string; count: number; ids: string[] } } | { event: 'done'; data: { book: string; left_out: string[] } }
```

- The model answers a whole plan. The plan is first tried in a savepoint that is rolled back. If a part fails, the model is sent the reasons once. A part that still fails is left out and named in `left_out`.
- A plan has at most 8 tables, 20 columns and 8 views a table, up to 5 sample rows a table, and 4 forms. A column kind or view kind outside the list is refused by the shape.
- Each piece is saved in its own commit as it is streamed. A stopped stream keeps what was saved, and the book's last change records it, so Undo can take it back.
- Sample rows have `sample: true`, shown in a row as `sample`. Forms are never public.
- A change adds at once. A removal (a table, a column that is not the name, or the rows that match a filter in the query's shape) and a change of a column's kind are answered first with their counts: rows, or values lost. They run only on the second call with `{plan}`, all together in one transaction, so all of them or none are made, using the same checks as doing them by hand.
- Undo takes back the last AI change in the book, once. It is refused with a sentence when a removal or a changed kind is part of it (those cannot be put back), when a row it made was edited, when a table, column, view or form it made was renamed or is gone, or when the book's tables, columns, views, forms or rows count differently from when it finished.
- Undo of a describe deletes the book it made.
- A sample row that does not fit its columns is left out alone and named in `left_out`. A link to a name that no row has is left out of that row and named.
- Each change is kept in `book_actions`. A removal waits there, with state `waiting`, until its second call.
- The second call counts the removals again. When one now takes more rows or values than its list said, or is gone, nothing is removed: the answer is the list again, with the new counts and the same `plan` id, and the person says yes again.

## AI for the app

Every AI route calls `ai_for`. AI is on only while `AI_TEXT_PROVIDER` names a platform in `app/platforms/ai_text/`. Otherwise the AI routes do not exist and `GET /api/config` says `"ai": false`.

| Route | Body | Success | Errors |
|---|---|---|---|
| `GET /api/ai/usage?team={id}` | | `AiLeft` for the team, or for the person without `team`; `left` is the lower of the team's and the person's own | 401, 404 unknown team or not a member |
| `GET /api/account/ai-limits` | | `AiStatus` | 401 |
| `POST /api/account/ai-limits` | `AiLimits`; a field left out goes back to its default | `AiStatus` | 401, 422 a value out of range or an unknown field |

Mounted when `AI_TEXT_PROVIDER` or the assistant is on.

```ts
type AiLeft = { limit: number; left: number }
type AiLimits = { requests_a_day: number | null; dollars_a_day: string | null }
type AiStatus = AiLimits & {
  requests_used_today: number;
  dollars_used_today: string;
  dollars_allowed_today: string;
  requests_default: number;
  dollars_default: string;
};
```

- Requests: a person's own `requests_a_day` counts every AI request they make, in a team too, and the lower of their cap and the team's stops a call. Null means no cap of their own.
- Dollars are decimal strings with up to 9 places; they are stored in billionths of a US dollar. `dollars_allowed_today` is what the assistant may spend today after `ASSISTANT_MAX_LIMIT_USD`.
- `requests_default` is what an empty request limit means: the person's plan's requests a day (`PRO_TEAM_AI_REQUESTS` on the pro plan, else `FREE_TEAM_AI_REQUESTS`). `dollars_default` is what an empty dollar limit means: `ASSISTANT_DAILY_LIMIT_USD`, after `ASSISTANT_MAX_LIMIT_USD`.

- `claude_cli` runs `claude -p` on this computer and is for the owner only. `CLAUDE_CLI_OWNER_EMAIL` is required with it (a blank one stops the server from starting), it counts only as the account's present email, and any other user gets 403 "AI is set up for its owner only here." The check is in `ai_for`, so no route can skip it. Other platforms have no such check.
- A request is counted per team, or per person outside any team: 10 a day free and 200 pro (`FREE_TEAM_AI_REQUESTS`, `PRO_TEAM_AI_REQUESTS`). A team is pro while one of its owners is. Days are UTC.
- The count is taken before the call. A request the platform fails to answer is given back. A day used up gives 429 with the limit in the sentence.
- `ask_json` reads an answer into the shape it is given. An answer that does not fit gets one more try with the reasons. If that fails too, the answer is 502 "The AI did not give an answer the app can use. Try again." That request stays counted, as the model answered.
- A platform that fails gives 502 "The AI service did not answer. Try again."
- Text from rows, meetings and files goes into a prompt inside `<content label="...">`, and the rules say it is data. An answer chooses only from the shape it is given. The app checks every id, team and query it names.
- Prompts and answers are never logged and never put in an error.

## Talk

Talk turns speech into text in any box for prose. It is on only while `TALK_ENABLED` is true and `TRANSCRIBE_PROVIDER` names a platform; then `GET /api/config` says `"talk": true`. Otherwise the route does not exist and the page shows no Talk button.

| Route | Body | Success | Errors |
|---|---|---|---|
| `POST /api/talk` | the recording, with its `audio/...` content type | `Talked` | 404 no transcriber, 413 over 4 MB, 415 not audio, 422 no words or the platform's own sentence, 429 over `TALK_RECORDINGS_AN_HOUR` in the hour (60), 502 the recording could not be turned into text |

```ts
type Talked = { exact: string; tidy: string; note: string | null }
```

- The recording is held in memory and is never stored or logged. It is at most 2 minutes, and the page stops it there.
- The transcript is `exact`. A model then removes filler such as "um" and keeps only a correction ("Friday, no, Monday" is "Monday"), and that is `tidy`. The prompt marks the speech as content, so a request in it is not followed.
- A tidy that fails (the AI is off, not allowed for this person, out of its day's requests, unavailable, not in the shape, empty, or more than twice the exact length plus 100 characters) gives `tidy` equal to `exact`, with `note` saying "Tidying did not run." and why. A tidy takes one of the person's AI requests, as the other AI routes do.
- The page puts `tidy` in at the cursor, offers "Use my exact words" to put back `exact`, and "Undo" to remove what Talk put in.
- The person's own requests are counted, not a team's: a recording is not tied to a team.
- A person may make `TALK_RECORDINGS_AN_HOUR` recordings in any hour (60). The count is kept by each server process, so with several processes each lets through its own share.

## Automations

Only when `AUTOMATIONS_ENABLED=true`, and it needs `FORM_KEY`, `QUEUE_PROVIDER` and `SCHEDULE_PROVIDER`; the server does not start without them. The worker does the steps. Email steps send mail only when `AUTOMATION_EMAIL=true`.

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `GET /api/books/{id}/automations` | viewer | | `Automation[]`, oldest first | 401, 404 |
| `POST /api/books/{id}/automations` | member | `NewAutomation` | 201 `MadeAutomation` | 401, 403 (an email or web step by a member), 404, 409 50 a book, 422 |
| `GET /api/boards/{id}/automations` | viewer | | `Automation[]` | 401, 404 |
| `POST /api/boards/{id}/automations` | member | `NewAutomation` | 201 `MadeAutomation` | 401, 403, 404, 409 50 a board, 422 |
| `POST /api/books/{id}/automations/describe` | member | `{text}` | 201 `MadeAutomation` | 401, 403, 404 AI off, 422 the draft, 429 |
| `POST /api/boards/{id}/automations/describe` | member | `{text}` | 201 `MadeAutomation` | 401, 403, 404 AI off, 422 the draft, 429 |
| `POST /api/automations/{id}` | member (an owner for an email or web step) | `NewAutomation` | 200 `MadeAutomation`, `secret` only when a web step got one now | 401, 403, 404, 422 |
| `POST /api/automations/{id}/switch` | member (an owner to turn on email or web steps) | `{turned_on, test}` | 200 `Automation` | 401, 403, 404 |
| `DELETE /api/automations/{id}` | member | | 204 | 401, 403, 404 |
| `GET /api/automations/{id}/runs` | viewer | | `AutomationRun[]`, the 50 newest | 401, 404 |
| `POST /api/automation-stops` | nobody (the link's token) | `{token}` | 204 | 404 |
| `GET /api/notices` | signed in | | `Notice[]`, the 50 newest | 401 |
| `POST /api/notices/{id}/read` | the person | | 204 | 401, 404 |

The types are in `web/lib/api.ts`: `Automation`, `MadeAutomation`, `AutomationTrigger`, `AutomationStep`, `AutomationRun` and `Notice`.

- A book takes row triggers (`row_made`, `row_changed`, `row_matches`, `date_arrives`, `form_answer`) and `every`. A board takes `card_made`, `card_moved` and `every`.
- `every` is `{time: "HH:MM", weekday: 0-6 or null, zone}`, checked every 5 minutes. Weekday 0 is Monday, 6 is Sunday, and null is every day. `date_arrives` is a date column without a time, when its value is today in the zone.
- An automation keeps when it was last turned on. A timed one turned on after its time today starts at its next time; a `date_arrives` one turned on today starts tomorrow. Turning on an automation that is already on changes nothing.
- `row_matches` fires when a row comes to match its filter: it did not match before the change and matches after. `conditions` (a book only) must hold when a run starts. It is a filter in the query's shape: `{all: [...]}` or `{any: [...]}`, whose items are `{column, op, value}` or a nested group, as the filter of a view. It is refused for a time trigger and for a board.
- Steps run in order, up to 10. `change` and `give` need a row or card to act on, so they are not allowed with `every`. A step's value may hold `{Column}` (its title in braces), put in as text; a time trigger has no row, so it may not.
- A book's steps: `change`, `make_row`, `make_card`, `give` (a person column of the row), `notify`, `email`, `web`. A board's: `make_card`, `give` (the card's people), `notify`, `email`, `web`.
- A new automation is turned off and in test mode. A test run's `what` says what each step would do and changes nothing. Turning it on takes a member; an email or web step needs an owner to make it and to turn it on.
- `POST /api/books/{id}/automations` and `POST /api/boards/{id}/automations` return the secret of a web step once, in `secret`. It is kept sealed and never shown again.
- Each run is a job with a key `automation:target:event`, queued in the same transaction as the change that set it off. A repeated job does nothing. A run's `depth` counts the automations in its chain; a chain stops at 5, and the run says so. An automation never sets off itself.
- A team has `AUTOMATION_RUNS_A_DAY` runs a day (1000), and `FREE_TEAM_AUTOMATION_EMAILS` (20) or `PRO_TEAM_AUTOMATION_EMAILS` (50) emails. A run over the limit is skipped with a sentence.
- After 10 failed runs in a row an automation is turned off and its maker is told in a note. A step that fails stops the run; the steps before it stay done.
- A run keeps `steps_done`, the steps that are done. A step that writes does it in the same transaction as its change. A run left `queued` or `running` for 15 minutes is queued again by the tick, and goes on after the last step done.
- Each step's transaction first checks that `steps_done` is the step before it. A job that finds another one has gone on with the run ends without doing anything. Saving a step's progress also refreshes the run's `started_at`, so a run still going is not queued again.
- Before each step its maker must still be in the team with a role that may change things (a member or an owner), and an email or web step needs an owner. Otherwise the run fails with a sentence.
- An email or web step is marked before it is sent. If the job stops after that, the run says the step may not have been sent, and the step is not sent again. An unexpected error in a step ends the run as failed with a plain sentence, without the text of the error.
- Runs and their `what` are deleted after 30 days, by the job that runs every 5 minutes.
- `POST /api/automations/{id}` changes the title, trigger, conditions or steps, with the same checks and roles as making one. A new trigger, condition or step sets test mode and drops the runs still queued; a run that is running is not touched. A title alone changes nothing else. The secret stays, and a web step added to an automation without one gets a new secret, shown once in `secret`.
- An automated change tells the open pages of its book or board, as a person's change does, once it is saved. Notices are deleted 30 days after they were made, by the same job.
- Email: from `EMAIL_FROM`, the subject starts with the team's name, the text names the automation and the team, and it ends with a link `WEB_ORIGIN/stop#token=...`. It is plain text only: there is no html part. The link posts to `POST /api/automation-stops`, which stops that automation's emails to that address. The address is kept as a keyed hash.
- Web address: https, no user or password, port 443 only. The name is resolved once and every address it gives must be public (no private, loopback, link-local, multicast, reserved, or cloud metadata address, IPv4 inside IPv6 included). The request goes to the checked address with the name as host and certificate, with no redirect and no proxy from the environment, 10 seconds for the whole call, at most 64 KB sent. The body of the answer is not read; only its status is kept. It is signed: `X-Signature` is HMAC-SHA256 over `X-Timestamp`, a dot and the body. Only the chosen columns are sent, by column id.
- `describe` drafts an automation from a sentence. The model may name only the ids listed for the book or board, and the draft gets the same checks as a body.

## Money

Only when `MONEY_ENABLED=true`; it uses teams, so `config.money` is then true and the team routes are on. Every id in a body belongs to the ledger's team, else 422. Amounts are integers in the smallest unit of the ledger's currency (`decimals` is its places: JPY 0, INR 2, KWD 3, and 2 for any other currency). An amount is never a float.

### Ledgers

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/teams/{id}/ledgers` | member | `{title, currency}` | 201 `LedgerSummary` | 401, 403, 404, 409 a free team holds 10 ledgers, 422 |
| `GET /api/teams/{id}/ledgers` | viewer | | `LedgerSummary[]`, oldest first | 401, 404 |
| `GET /api/ledgers/{id}` | viewer | | `LedgerOut` | 401, 404 |
| `POST /api/ledgers/{id}` | member | `{title?, currency?, archived?}` | 200 `LedgerOut` | 401, 403, 404, 409 archived, currency fixed, a free team's ledgers, 422 |
| `DELETE /api/ledgers/{id}` | owner | | 204, with its categories, entries and rules | 401, 403, 404 |

```ts
type LedgerSummary = { id: string; title: string; currency: string; decimals: number; archived: boolean }
type LedgerOut = LedgerSummary & { has_entries: boolean; team_id: string; role: Role }
```

- `currency` is three capital letters (ISO 4217), such as `INR`. It cannot change once the ledger has an entry (409); the same currency sent again is no change.
- A new ledger gets the categories Food, Home, Transport, Health, Fun, Work, Other (spending) and Income (income), in that order.
- A free team (no owner on the pro plan) holds `FREE_TEAM_LEDGERS` (10) ledgers that are not archived. Restoring an archived ledger counts too (409). A pro team has no limit.
- An archived ledger can only be restored: a title or currency change is 409 until `archived` is false. Archiving an archived ledger changes nothing.
- A viewer reads; a member changes the title, currency and archive; an owner deletes. An outsider and an unknown id both answer 404.

### Categories

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/ledgers/{id}/categories` | member | `{title, colour, kind}` | 201 `Category` | 401, 403, 404, 409 archived ledger or a name taken, 422 |
| `POST /api/categories/{id}` | member | `{title?, colour?, archived?}` | 200 `Category` | 401, 403, 404, 409 archived ledger or a name taken, 422 |
| `POST /api/categories/{id}/place` | member | `{before}` (null: the end) | 204 | 401, 403, 404, 409 archived ledger, 422 |
| `POST /api/categories/{id}/merge` | member | `{into}` | 204 | 401, 403, 404, 409 archived ledger, 422 |
| `DELETE /api/categories/{id}` | member | | 204 | 401, 403, 404, 409 in use, archived ledger |

```ts
type Category = { id: string; title: string; colour: BoardColour; kind: "spending" | "income"; archived: boolean }
```

- A name is unique in the ledger whatever its case, archived categories included (409).
- `kind` is set once: `spending` or `income`. An entry's kind must be the kind of its category.
- A category in use (by an entry or a repeating entry) cannot be deleted (409). Archive it, or merge it: `merge` moves its entries and repeating rules to `into`, a category of the same kind, in this ledger, not archived (422 otherwise), then removes it. Its budgets go with it.
- An archived category keeps its place and its entries; it cannot get new entries.
- The ledger's `categories` (in `GET /api/ledgers/{id}`) are in their order, archived ones included.

### Entries

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/ledgers/{id}/entries` | member | `EntryIn` | 201 `Entry` | 401, 403, 404, 409 archived or 100,000 entries, 422 |
| `GET /api/ledgers/{id}/entries` | viewer | query: `month`, `category`, `person`, `text`, `kind`, `offset`, `limit` | `EntryPage` | 401, 404, 422 |
| `POST /api/entries/{id}` | member | `EntryChange` (any of the fields) | 200 `Entry` | 401, 403, 404, 409 archived, paid back or claim, 422 |
| `DELETE /api/entries/{id}` | member | | 204 | 401, 403, 404, 409 archived |
| `GET /api/entries/{id}/receipt/download` | viewer | | `{url}`, a download address for the receipt, good for 5 minutes | 401, 404 no receipt, not ready, or not the ledger's reader |

```ts
type EntryIn = { kind: "spending" | "income"; amount: number; day: string; category: string; what: string; note?: string | null; paid_by?: string | null; receipt?: string | null };
type Entry = { id: string; kind: "spending" | "income"; amount: number; day: string; category_id: string; what: string; note: string | null; paid_by: string | null; made_by: string | null; receipt_id: string | null; source: "hand" | "csv" | "repeat"; state: "ok" | "waiting" | "approved" | "refused" | "paid"; claim_reason: string | null; claimed_by: string | null; shares: Share[] };
type EntryPage = { entries: Entry[]; count: number; totals: { income: number; spending: number } };
```

- `amount` is a whole number of smallest units, above zero and at most 10^15 (422). `day` is `YYYY-MM-DD`. `what` is a readable line of up to 200 characters; `note` up to 20,000.
- The category is open (not archived) and of the entry's kind (422). `paid_by` is a member of the team (422). `receipt` is a ready file of the person who sends it (422).
- A ledger holds 100,000 entries (409). Counted on the ledger's lock.
- The list is newest day first, then newest made first. `limit` is 1 to 200, 50 by default. `month` is `YYYY-MM` (422 otherwise). `person` is the person who paid. `text` is a case-insensitive part of `what`; `%` and `_` are plain characters. `count` and `totals` are counted by the server over the whole filter, not the page.
- An entry that is `approved` or `paid` (see claims) is changed or deleted by owners only (403). An owner's change to an approved entry sets it back to `waiting`; a paid entry stays `paid`.
- A change sends only the fields it changes. `note`, `paid_by` and `receipt` may be sent as `null` to clear them; the other fields cannot be `null`.
- A paid back entry keeps its `kind`, `amount`, `day` and `paid_by`, even for an owner (409 when one of them changes; a value sent as it is, is no change). `category`, `note` and `receipt` can change.
- The `paid_by` of a waiting or approved claim cannot change (409).
- `GET .../receipt/download` is for anyone who reads the ledger. It gives the receipt of the entry as a download address through the storage platform, as files of tables do; the receipt must still be a ready file of its maker's account.

### Budgets

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `GET /api/ledgers/{id}/budgets?month=YYYY-MM` | viewer | | `BudgetMonth` | 401, 404, 422 |
| `POST /api/ledgers/{id}/budgets` | member | `{category, month, amount, carry_over?}` | 200 `Budget` (made or changed) | 401, 403, 404, 409 archived, 422 |
| `DELETE /api/budgets/{id}` | member | | 204 | 401, 403, 404, 409 archived |

```ts
type Budget = { id: string; category_id: string; month: string; amount: number; carry_over: boolean };
type BudgetRow = { category_id: string; title: string; colour: string; archived: boolean; budget: number | null; carried: number; spent: number; left: number | null; near: boolean; over: boolean; budget_id: string | null; carry_over: boolean | null; from: string | null };
type BudgetMonth = { month: string; rows: BudgetRow[] };
```

- A budget is for an open spending category, from its `month` (the first day) until the next budget of that category. One budget per category and month: sending the same month again changes it.
- The month answer has every spending category, in the ledger's order, archived ones too. With no budget in force, `budget`, `left`, `budget_id`, `carry_over` and `from` are `null`, and `near` and `over` are false.
- `budget_id`, `carry_over` and `from` are the budget in force and its carry-over; `from` is the month it was set for (`YYYY-MM`).
- `spent` is what was spent in the category in that month. `available` is `budget + carried`, and `left` is `available - spent`.
- With `carry_over`, `carried` is, for each month from the budget's month up to the month asked (not including it), its amount minus what was spent that month, added up. Money from before the budget's month is not carried. Nothing is stored: it is counted from the entries.
- `near` means spent is more than 80 per cent of what is available; `over` means spent is more than all of it.

### Shared costs

An entry may carry `split: {mode, people: [{user, value?}]}` (add and change; `null` takes the split away). Each person is a member of the team (422) and is listed once (422), one to 50 people. The entry's `shares` are `{user_id, amount}` in the order listed; they always add up to `amount`.

| `mode` | `value` | Each person's share |
|---|---|---|
| `equal` | none | the amount divided by the people; the units left over go to the first people listed |
| `parts` | at least 1 | in proportion to the parts, rounded down; the units left over go to the first people listed |
| `exact` | required, at least 0 | the value sent; they must add up to `amount` (422 otherwise) |

- Changing the `amount` of an entry that has shares needs its split sent again in the same change (422 otherwise). A change that sends only other fields keeps the shares.
- A person who left the team keeps their shares: `user_id` is `null` there.
- Only a spending can be split (422 "Only a spending can be split."), and a split needs `paid_by` (422 "Say who paid."). Clearing `paid_by` of a split entry, or changing its kind to income, is refused the same way. Without the payer the credit would go to "Someone who left".
- A split cannot be added or changed while the entry is `waiting`, `approved` or `paid` (409): it would be paid twice. A split entry cannot be claimed (409).

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `GET /api/ledgers/{id}/balances` | viewer | | `Balances` | 401, 404 |
| `POST /api/ledgers/{id}/settle` | member | `{from_user, to_user, amount, day}` | 201 `Settlement` | 401, 403, 404, 409 archived, 422 |
| `GET /api/ledgers/{id}/settlements` | viewer | | `Settlement[]`, newest day first, then newest made first | 401, 404 |
| `DELETE /api/settlements/{id}` | the person who recorded it, or an owner | | 204 | 401, 403, 404, 409 archived |

```ts
type Share = { user_id: string | null; amount: number };
type Balances = { people: { user_id: string | null; name: string; net: number }[]; payments: { from_user: string | null; from_name: string; to_user: string | null; to_name: string; amount: number }[] };
type Settlement = { id: string; from_user: string | null; from_name: string; to_user: string | null; to_name: string; amount: number; day: string; made_by: string | null };
```

- `net` is what a person is owed (above zero) or owes (below zero), from the shared entries (what they paid, less their shares) and the settlements. The nets add up to nothing.
- `payments` settle everything. They are the fewest that can do it: up to 12 people with a balance are split into the largest groups that each add up to nothing, and a group is settled by matching largest debts with largest credits. With more people, the whole balance is settled that way, which may take one payment more than the fewest.
- A name is the person's name, or `Team member` when they have none. Everyone who is not in the team any more, and a payer who left, is `Someone who left` with `user_id` `null`.
- A settlement is a payment between two different members (422). It is not spending and not an entry; it changes the balances only.
- A settlement's names follow the same rule as balances: `Someone who left` for a person no longer in the team. Its maker, or an owner, may remove it, for one recorded by mistake.

### Repeating entries

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/ledgers/{id}/repeats` | member | `{every, from, until?, kind, amount, category, what, note?, paid_by?, split?}` | 201 `Repeat` | 401, 403, 404, 409 archived, 422 |
| `GET /api/ledgers/{id}/repeats` | viewer | | `Repeat[]`, oldest first | 401, 404 |
| `POST /api/ledgers/{id}/months/{YYYY-MM}/open` | member | | 200 `{made}` | 401, 403, 404, 422 |
| `DELETE /api/repeats/{id}` | member | | 204 | 401, 403, 404, 409 archived |

```ts
type Repeat = { id: string; every: "week" | "month" | "year"; from: string; until: string | null; kind: "spending" | "income"; amount: number; category_id: string; what: string; note: string | null; paid_by: string | null; split: Split | null };
```

- `every` is `week`, `month` or `year`. `from` is the first day and `until`, when set, the last day, both included (422 when `until` is before `from`). The other fields are checked as an entry's are, and `split` as an entry's split (its shares are checked when the rule is made; an exact split must add up to `amount`).
- A rule makes its entry (`source` `repeat`) on its day. The daily job at 00:07 UTC makes the entries of the last 31 days, today included, that are not made yet, so a missed run is caught up. Opening a month makes the days of it that have come (up to today, UTC) and `made` is how many were made now; opening again makes none. Reading a month (the entries or the budgets) changes nothing.
- Each day a rule has made is kept, so an entry that is deleted or moved to another day is not made again. A rule's split needs a spending and `paid_by`, as an entry's does.
- A monthly rule from the 31st falls on the last day of a short month; a yearly rule from 29 February falls on 28 February in other years.
- A rule makes nothing in an archived ledger. Deleting a rule keeps the entries it made; it makes no more.
- A ledger holds 100,000 entries. Past that, a rule's days are not made, even when there is room later.

### Claims

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/entries/{id}/claim` | the person who paid (or made the entry when nobody paid) | | 200 `Entry` | 401, 403, 404, 409 already waiting, approved or paid, split, or archived, 422 not a spending |
| `POST /api/entries/{id}/decide` | owner | `{decision, reason?}` | 200 `Entry` | 401, 403, 404, 409 wrong state, archived, 422 no reason for a refusal |

- `decision` is `approve`, `refuse` or `paid`. Only a `waiting` claim is approved or refused; only an `approved` one is marked `paid`; anything else is 409.
- A refusal needs a `reason` (422), kept as `claim_reason`. A new claim clears it.
- Nobody approves their own claim (403) unless they are the only owner of the team.
- A refused entry can be claimed again. A claim does not change what the money counts as: it is still spending.
- `GET /api/ledgers/{id}/entries?state=waiting` (or `approved`, `refused`, `paid`) lists the claims in that state, with the same totals and paging.

### Bank files

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/ledgers/{id}/csv/look` | member | the plan and the file in one body (see below); the plan is optional | `BankLook` | 401, 403, 404, 413, 422 |
| `POST /api/ledgers/{id}/csv/import` | member | the plan and the file in one body (see below); the plan is required | 201 `BankImported` | 401, 403, 404, 409 archived or a ledger's 100,000 entries, 413, 422 |

```ts
type Plan = { day: number; text: number; amount?: number | null; in?: number | null; out?: number | null; order?: "dmy" | "mdy" | null; also?: number[]; categories?: Record<string, string>; spending_category?: string | null; income_category?: string | null };
type BankLook = { columns: { title: string; samples: string[] }[]; rows: number; plan: Plan | null; needs_order: boolean; counts: { new: number; already_here: number; invalid: number }; lines: { row: number; day: string | null; what: string; kind: "spending" | "income" | null; amount: string | null; category: string | null; status: "new" | "already_here" | "invalid"; problem: string | null }[] };
type BankImported = { imported: number; left_out: { already_here: number; invalid: number } };
```

- The body is the plan, then the file: four bytes give the plan's length (unsigned, big-endian), then the plan as JSON (no bytes when there is no plan, so `look` guesses it), then the file. A body too short for its length, or a plan that is not UTF-8 or not a plan, is 422 "The plan is not readable.".
- The file is read as the CSV import of tables is (separator, text encoding, titles, blank lines), and refused above 20 MB. Columns are counted from 0. A row is counted from 0 after the titles; a blank line is not a row.
- The amount is one column, where a minus sign (or brackets) is spending and a plain amount is income; or an `in` and an `out` column, each a positive amount with one of the two filled. A plan that names a missing column, or mixes the two ways, is 422.
- A day is `YYYY-MM-DD`, or `dd/mm/yyyy`, `mm/dd/yyyy`, with `/`, `.` or `-` as the separator. When a first or second part is above 12 the order is clear; otherwise `needs_order` is true and the import is 422 until `order` is sent.
- An amount has at most the ledger's places (for JPY 0, for INR 2) (invalid otherwise).
- A line with no day, no text or no amount is `invalid`, with the reason in `problem`.
- A line is `already_here` when an entry of the ledger has the same day, kind, amount and text. Each entry matches one line, so two equal lines stay two. Already-here lines are left out, unless their row is in `also`.
- A category is proposed from how the same text (in any case) was filed before, for the same kind, in an open category. Otherwise the row takes the plan's `spending_category` (for a spending) or `income_category` (for an income). A row's own choice in `categories` (row to category id) comes first. Without any of these the import is 422 for that row. A category must be of the line's kind and open.
- `look` and `import` both fill `spending_category` and `income_category` with the ledger's open `Other` and `Income` when the plan does not name them, and `look` returns them in `plan`.
- `look` writes nothing and shows the first 200 lines, with the counts over all of them. With no plan, the plan is guessed: the first column of days, the first text column after it, the in and out columns by their titles (`in`, `credit`, `deposit`; `out`, `debit`, `withdrawal`) or else the first number column. No guess is `plan: null`.
- `import` makes one entry per line taken, with source `csv`, in one transaction, and the person as its maker. It is refused (409) when it would pass 100,000 entries in the ledger, or when the ledger is archived.

### Summary and export

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `GET /api/ledgers/{id}/summary` | viewer | query: `from`, `to` (`YYYY-MM`), `category`, `person`, `text`, `kind`, `state` | `Summary` | 401, 404, 422 |
| `POST /api/ledgers/{id}/export` | viewer | `{from?, to?, category?, person?, text?, kind?, state?}` | `text/csv`, with a byte order mark | 401, 404, 422 |

```ts
type Summary = { by_month: { month: string; income: number; spending: number }[]; by_category: { category_id: string; title: string; colour: string; kind: "spending" | "income"; total: number }[]; by_person: { user_id: string | null; name: string; income: number; spending: number }[] };
```

- Both count over the same filter as the entries list, with `from` and `to` as months (the first day of `from` to the last day of `to`; 422 when `to` is before `from`).
- `by_month` is in month order, `by_category` from the largest total, `by_person` by name. A person is a member by name; `Not recorded` is an entry with nobody paying; `Someone who left` is a payer who is no longer in the team.
- The export has the columns Day, Kind, Category, What, Note, Amount (in the ledger's places), Paid by, Made by, State, and is named after the ledger's title. Text that starts with `=`, `+`, `-`, `@`, a tab or a line break is written with an apostrophe in front, as in the table export. At most 100,000 rows.

### Reading a note

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/ledgers/{id}/read` | member | `{text}`, 1 to 2,000 characters | 200 `Draft` | 401, 403, 404 (AI off, or not in the team), 409 archived, 422, 429 the AI limit, 502 |

```ts
type Draft = { kind: "spending" | "income"; amount: number | null; day: string | null; category: string | null; what: string; paid_by: string | null; split: Split | null };
```

- Nothing is saved. The person looks at the draft and sends it to `POST /api/ledgers/{id}/entries`.
- The model is given the open categories and the team's people, as id, kind and title, and the note as content, with today's date so that "yesterday" can be worked out.
- It may name only the ids listed. An id it did not list, a category of the other kind, or a person not in the team is dropped (`null`). An amount that is not a number with the ledger's places, or a day that is not `YYYY-MM-DD`, is `null`. `split` is an equal split between the people it names (or `null`).
- The AI limit is the same as for the other AI routes, counted for the team.

## Form apps

Only when `FORMS_ENABLED=true`, and it needs `TABLES_ENABLED`; the server does not start without it. `config.forms_app` is then true.
A form app is a form with pages, questions and settings. Its answers are the rows of its own table, so filters, charts, CSV, history and automations work on them.

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `GET /api/teams/{id}/form-apps` | viewer | | `FormAppSummary[]`, oldest first | 401, 404 |
| `POST /api/teams/{id}/form-apps` | member | `{title, template?, design?}` | 201 `FormAppSummary` | 401, 403, 404, 409 100 books or 50 tables in the book, 422 a template that does not exist, a template and a design together, a design that does not fit, a file question with files off, or one answer an email with email off |
| `GET /api/form-apps/{id}` | viewer | | `FormApp` | 401, 403, 404 |
| `GET /api/teams/{id}/form-app-templates` | viewer | | `FormTemplate[]` | 401, 404 |
| `POST /api/teams/{id}/form-apps/describe` | member | `{text}` | 201 `FormDraft`, not saved | 401, 403, 404 AI off, 422 the text or the draft's file questions, 429, 502 the draft does not fit after one more try |
| `POST /api/form-apps/{id}/design` | member | `{design, confirm?, delete_columns?}` | 204 | 401, 403, 404, 409 a removed question has answers, or 100 columns, 422 |
| `POST /api/form-apps/{id}/open` | member | `{open}` | 204 | 401, 403, 404, 422 |
| `POST /api/form-apps/{id}/copy` | member | | 201 `FormAppSummary` | 401, 403, 404, 409 50 tables in the book |
| `GET /api/form-apps/{id}/results` | viewer | | `FormResults` | 401, 403, 404 |

```ts
type FormAppSummary = { id: string; table_id: string; book_id: string; title: string; open: boolean; closed_by: "hand" | "time" | "number" | null; shared: boolean; answers: number; last_answer: string | null; role: "owner" | "member" | "viewer" }
type FormApp = FormAppSummary & { design: FormDesign }
type FormDesign = { pages: { key: string; title: string; text: string; questions: FormQuestion[] }[]; step: "question" | "page"; colour: string; cover: string; button: string; end: { title: string; text: string }; go_to: string | null; opens_at: string | null; closes_at: string | null; most_answers: number | null; one_answer_an_email: boolean; closed_text: string }
type FormQuestion = { key: string; kind: string; label: string; help: string; required: boolean; column: string | null; choices: { id?: string; name: string; colour: string }[]; rows: { label: string; column?: string }[]; show_when: { question: string; op: string; value: string | number | boolean } | null; logic: { op: string; value: string | number | boolean; goto: string }[] }
```

- A form app is a form whose `design` has pages. A plain form is never listed here, and its id answers 404.
- Each form app makes its own table, with one first column "Answer" that is not asked, filled on each answer with its first text answer (a text, long text or email question), or else with the day, in the team's book "Form answers". The book is made when it is missing and counts as a book.
- `book_id` is the book the table is in, and `role` is the caller's role in the team that holds it.
- `answers` counts the rows of the table, and `last_answer` is the newest one's time. The list counts only the tables of the team's books that are not archived.
- `open` is false when a form takes no answers now, and `closed_by` says why: `hand` (closed with the open route), `time` (before `opens_at` or from `closes_at`) or `number` (`most_answers` reached). `closed_by` is null while it is open.
- `POST /api/form-apps/{id}/open` closes or opens a form app by hand. A closed form takes no answers and its link answers 404.
- `POST /api/form-apps/{id}/copy` makes a table in the same book, with the columns and the design of the form app (its ids mapped to the copy's). The copy has no answers and no public link. The plain form routes (`POST /api/forms/{id}` and its copy) answer 409 for a form app.
- A book copy, and a template kept from a book, copy a form app's design with its ids mapped. A template's form apps are not listed as form apps.
- A design has 1 to 30 pages and at most 100 questions. Each page and question has a key of 1 to 40 characters: lower case letters, digits and hyphens, starting with a letter or digit. A key is used once. `go_to` is an https address with a name and no user or password.
- The design's `step` is `question` (one question at a time) or `page`. `colour` is a board colour. `button` is 1 to 200 characters, and `end` has the title and text of the last page.
- Only a choice question has choices, and it needs at least one. Choice names are unique whatever the case, and a choice keeps its id when it is sent with its id.
- Each question has a column. A new question makes a column titled with its label; a title a column has is numbered ("Name 2", "Name 3"), never refused. A question whose key is already in the design keeps its column. Changing its words changes only the label. Its kind does not change (422). Each column is asked once (422). A column of another table answers 422.
- A removed question that has answers answers 409 `The question "{label}" has {n} answers. ...` unless `confirm` is true. Its column and its answers stay unless `delete_columns` is true.
- `GET /api/form-apps/{id}` lists the choices of each choice question with their ids, from its column.
- Question kinds: `text`, `long_text`, `url`, `email`, `phone`, `number`, `checkbox`, `date`, `choice`, `choices`, `rating` (as a form asks them), and `yes_no`, `scale`, `ranking`, `matrix`, `section`, `file`. Each is stored as follows:

| Kind | Column | Notes |
|---|---|---|
| `yes_no` | `choice` with choices Yes and No | takes no `choices` |
| `scale` | `number` | a whole number from 0 to 10 |
| `ranking` | `choices` | needs `choices`; an answer puts each choice in order, once each |
| `matrix` | one `choice` column per row, titled "label: row" | needs `choices` and `rows` (1 to 20); a row keeps its column when its label stays |
| `section` | none | title in `label`, text in `help`; cannot be required |
| `file` | `file` | only with `STORAGE_PROVIDER`, else 422 "Files are off, so there are no file questions."; a visitor sends a file with the file routes, and names it in the answer |

- Only a choice, ranking or matrix question has choices, and only a matrix has rows. A section is never required.
- A removed question's column, or a removed matrix row's column, is asked about like a removed question's: 409 with answers unless `confirm`, and kept unless `delete_columns`.
- A visitor's answer is checked per column, as a member's cell is. A scale answer is a whole number from 0 to 10; a ranking lists every choice once; a file cannot be sent. An empty required column answers 422 "{title} is required.".
- `POST /api/forms/show` answers the plain `PublicForm`, plus `design` for a form app (its pages with choices and ids; none for a plain form). `POST /api/forms/send` checks a form app's answer per column.
- A show rule (`show_when`) names a question before it. A logic rule (`logic`) goes after a question to a later page, or to `end`. Both use `op` and `value`:
- A rule or a right answer on a choice, yes/no or list question names its choice by its word when it is sent. It is stored by the choice's id, so renaming a choice keeps its rules. A word is looked up among the choices as they were, then among the ones sent. A choice that a rule or a right answer uses cannot be removed (422 `The choice "{name}" is used by a rule or a right answer of "{label}".`). `GET /api/form-apps/{id}` shows the words again. A yes/no question keeps its choices' ids when it is saved again.

| Question kind | Ops | Value |
|---|---|---|
| `checkbox` | `is` | true or false |
| `choice`, `yes_no` | `is`, `is_not` | one of its choice names (Yes or No for yes/no) |
| `choices` | `contains` | one of its choice names |
| `scale`, `number`, `rating` | `is`, `is_not`, `more`, `less` | a number |
| `text`, `long_text`, `url`, `email`, `phone` | `is`, `is_not`, `contains` | text |

- A logic rule is only on a question with one answer (not a date, ranking, matrix, file or section). A page cannot be called `end`, and a logic rule goes to a later page or to `end`; otherwise 422.
- A rule that cannot hold for its question is refused with 422 when saved, with the sentence that says why.
- The walk runs in order. A question whose show rule does not hold is not reached, and neither is one whose rule names a question that is not reached. After a question, the first logic rule that holds sends the walk on. Answers to a question not reached are dropped, and a required question that is not reached is not asked.
- Names match without case. A choice's name is kept in the rule, not its id.
- Opening and closing: `opens_at` and `closes_at` are times (with a zone); `closes_at` must be after `opens_at` (422). `most_answers` caps the answers of the whole form (1 to 1,000,000; none when null). `closed_text` is what a visitor reads when the form is not open: before it opens, once it is closed, or once `most_answers` is reached. Answers in all are counted a day at a time, for form apps only.
- `POST /api/forms/show` of a form that takes no answers now answers 200 with `closed` set to that word; a form that is open has no `closed`. `POST /api/forms/send` of such a form answers 409 with the word.
- A form app's `FormLink.embed` is `{web origin}/form/embed/{form id}`, the address a page frames the form at; a plain form's is null. `GET /api/forms/{id}/frame` answers the form's `frame-ancestors` policy (its listed https sites, or `'none'`) only for an open form app with a link; the web proxy calls it for `/form/embed/{id}`.
- A visitor's file: `POST /api/forms/file` gives an upload address (`upload`, as a member's upload does) and a `secret`, shown once. The file is sent to it as the bytes of its type, then `POST /api/forms/file/finish` checks its size and type against the upload and its first bytes against its kind. A file is one of pdf, png, jpg, webp, txt, csv, docx or xlsx (by its type), at most 10 MB; never html or svg. Its first bytes must fit its kind, else it is removed (400).
- The files count toward the storage limit of the team's oldest owner (409 "This form takes no more files." when full). A form takes 200 uploads a day (409), and each address 10 uploads a minute (429). Each question takes at most 5 files.
- An answer names a file as `{id, secret}` in a file question's cell. Each must be a finished upload of this question of this form, with its secret, and not taken by another answer (422); the cell then holds the file ids, and members download them through the route of Tables, always as an attachment. A file that no answer takes is removed a day after it was sent, by the clean-up of files.
- `one_answer_an_email` needs an email question (422) and `EMAIL_PROVIDER` (422 "Email is off here, so this form cannot take one answer an email."). An answer to it with no email answers 422 "Give an email address, so that the answer can be confirmed.". Otherwise the answer is not kept: the visitor is emailed a link `WEB_ORIGIN/form/confirm#token=...` and `send` answers 201 with the words "Check your email. Open the link in it to send your answer.". The answer is kept for a day.
- At most 3 links wait for one email address for a form, and 10 over all forms (a link waits for a day, until it is opened). Over that, `send` answers the same 201 with the same words, and no email is sent and nothing is kept.
- `POST /api/forms/confirm` writes the answer once, checked against the form as it is now, and the link works once. An email that has already answered the form gets the thanks and no second answer. A link that is unknown, expired or for a form that is not open answers 404. Confirmation emails a form sends a day are capped at its `daily_limit`; the cap answers 409 with "This form takes no more answers today.".
- A failed email keeps nothing and answers 502 "The email could not be sent. Try again.".
- Half-finished answers are kept in the visitor's browser only. The API keeps no draft of any answer.
- The visitor's routes `POST /api/forms/confirm` and `POST /api/forms/progress` are under "Forms" above.
- `POST /api/forms/progress` counts one visit step for a form app: `start`, `finish`, or `left` at a `question` of the form (the key of a question; `left` needs it, the others refuse it). Counts are per UTC day, and nothing identifies a visitor. Each address (a keyed hash of it, in this process only) counts at most one `start`, one `finish` and 50 `left` a minute; the rest are dropped with the same 204.
- The results of a form app, for its viewers:

```ts
type FormResults = { counts: { started: number; finished: number; answers: number; left: Record<string, number> }; days: { day: string; started: number; finished: number; answers: number; left: Record<string, number> }[]; questions: { key: string; label: string; kind: string; column: string; answered: number; groups: { key: unknown; split: unknown; values: unknown[]; count: number }[] }[] }
```

- `counts` are in all. `days` are the last 90 days, oldest first. `left` counts the visitors who left at each question.
- `questions` has one entry for each column that answers a question (a matrix has one for each row; a section has none). `groups` come from the summary code: the key of a choice question is its choice id, and a group with no key is the cells left empty. `answered` counts the answers that are not empty. A question whose answers are the visitors' own words or files (`text`, `long_text`, `url`, `email`, `phone`, `file`) has its count and no `groups`. A date is grouped by day.
- Results show counts only. Answers are read in the table, as any rows are.
- `template` is one of our keys: `contact`, `event` (sign up for an event), `feedback` (a score from 0 to 10), `job` (job application), `order` and `quiz`. `design` is a design of the team's own, checked as a saved design is. Without either, the form app starts with one empty page.
- `GET /api/teams/{id}/form-app-templates` lists ours: `{key, title, about}`.

```ts
type FormTemplate = { key: string; title: string; about: string }
```

- A question's `correct` is the name of its right choice (a choice or yes/no question only). `quiz` scores the right answers among the questions a visitor reaches, and `quiz_answers` shows them too (it needs `quiz`, else 422).
- `POST /api/forms/send` of a quiz answers `{thanks, score, out_of}`, and `right` (question key to the right choice's name) when `quiz_answers` is on. A form that is not a quiz answers `{thanks}` only. A quiz's pending answer (one answer an email) answers the check-email words, with no score.
- `POST /api/forms/show` keeps each `correct` back: a visitor never sees the right answers before the end.
- `describe` drafts a form from a sentence with the AI. The draft is shown and not saved: the person makes the form by sending its `design` and `title` to `POST /api/teams/{id}/form-apps`. A draft names no column and no choice id, whatever the model answers. Each draft takes one of the day's AI requests.

```ts
type FormDraft = { title: string; design: FormDesign }
```
- `embed_sites` lists the https sites that may show the form in a frame: each is `https://name` or `https://name:port`, with no path, user, query or fragment (422 otherwise), at most 20. A form app's `show` answers `frame_ancestors`, the policy those sites make (`frame-ancestors https://a.example ...`), or `frame-ancestors 'none'` when none are listed. A plain form's `show` has no `frame_ancestors`.
- The public page `/form` is a web page and takes its headers from the web app. Its token is in the fragment, which no server sees, so a per-form header on that page needs a web change that this API does not make.

## CRM

Only when `CRM_ENABLED=true`, which needs `TABLES_ENABLED=true` (the server does not start without it); `config.crm` is then true.
A CRM is a book with three tables, People, Companies and Deals, made by the code of our templates, so its views, filters, CSV, history and automations work on them.
Its roles name the tables and columns that have a meaning. They are stored with the CRM and answered as `roles`, by name: `people`, `companies`, `deals`, `people.name`, `people.email`, `people.phone`, `people.company`, `people.owner`, `companies.name`, `companies.site`, `companies.owner`, `deals.title`, `deals.company`, `deals.people`, `deals.stage`, `deals.value`, `deals.close_day`, `deals.owner`, `deals.lost_because`, `deals.won` and `deals.lost`. `deals.won` and `deals.lost` hold the ids of the Won and Lost choices of the stage column.

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/teams/{id}/crm` | member | `{title, currency}` | 201 `Crm` | 401, 403, 404, 409 a team holds 100 books, 422 |
| `GET /api/teams/{id}/crm` | viewer | | `Crm[]`, oldest first | 401, 404 |
| `GET /api/crm/{id}` | viewer | | `Crm` | 401, 404 |

```ts
type Crm = { id: string; book_id: string; team_id: string; title: string; currency: string; role: Role; roles: Record<string, string>; chances: Record<string, number>; stale_days: number }
```

- `currency` is a three letter code in capitals (422 otherwise). It sets the decimals and the sign of `deals.value`: JPY has 0 decimals, KWD 3, any other 2; USD shows `$`, EUR `€`, GBP `£` and INR `₹`.
- The book has the stages New, Talking, Offer, Won and Lost. `chances` is keyed by the id of each stage choice and starts at New 10, Talking 30, Offer 60, Won 100 and Lost 0 (per cent), and `stale_days` at 14.
- Won and Lost cannot be removed from the stage column (409 "Won and Lost stay in the pipeline, so their stage cannot be removed."); every stage can be renamed, and a stage added later is open with chance 0.
- A CRM is deleted with its book (`DELETE /api/books/{id}`, owner).
- A table or column with a role cannot be removed, and a role column cannot change its kind (409 with a sentence, dry runs too). It can be renamed. Its partner column, the other side of a link, is kept the same way.
- Without `CRM_ENABLED` the routes do not exist (404), and `/api/config` says `crm: false`.

### Timeline

A timeline is kept on each person, company and deal. Each line is a note, call, email, meeting, a stage move or a joined row (`kind`).

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/crm/{id}/rows/{row_id}/entries` | member | `{kind, text?, when?, meeting?}` | 201 `Entry` | 401, 403, 404, 422 |
| `GET /api/crm/{id}/rows/{row_id}/timeline` | viewer | | `Entry[]`, newest first, at most 200 | 401, 404, 422 |
| `POST /api/crm/{id}/entries/{entry_id}` | member | `{text?, when?}` | 200 `Entry` | 401, 403, 404, 409 |
| `DELETE /api/crm/{id}/entries/{entry_id}` | member | | 204 | 401, 403, 404, 409 |

```ts
type Named = { id: string; name: string }
type Entry = { id: string; kind: "note" | "call" | "email" | "meeting" | "stage" | "joined"; text: string; days: number | null; at: string; by: string; mine: boolean; row: Named; meeting: Named | null }
```

- `kind` is `note`, `call`, `email` or `meeting` when it is written. `text` is required for the first three (422 "Write what happened."), and `meeting` is required for `meeting` (422). A `meeting` names a meeting of its team (`app/meetings`) that the person can see and that is shared with this CRM's team; another team's answers 422, a meeting the person cannot see 404. Its text is the meeting's title at the time.
- `when` is a time with a zone, default now (for a meeting, its start). It is stored and answered in UTC.
- `row` must be a person, company or deal of this CRM (422 "Pick a person, company or deal of this CRM.").
- A note, call, email or meeting can be corrected (`text`, `when`) and removed by the person who wrote it, or by an owner (403 otherwise). A stage move or a joined line cannot be changed or removed (409 "Only notes, calls, emails and meetings can be changed or removed.").
- A row's timeline holds its own entries and those of the rows it links to through any link column of its table. So a deal shows its people and company, and a person or a company shows the deals it links to.
- `by` is the person's name, "Team member" when they have none, or "Former member" when they left the team. No email address is ever shown.
- `mine` is true when the person asking wrote the line.
- A move of a deal to another stage writes a `stage` line by itself, in the same change: its text is "Moved to {stage}", and `days` is how many days the deal stood in the stage it left (from its last move, or from when it was made). A change that keeps the stage, or clears it, writes nothing.
- Stage moves by an automation are written with the automation's maker as `by`.

### Tasks

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/crm/{id}/tasks` | member | `{text, day, row?, person?}` | 201 `Task` | 401, 403, 404, 422 |
| `GET /api/crm/{id}/tasks?everyone=false` | viewer | | `Today` | 401, 404 |
| `POST /api/crm-tasks/{id}` | member | `{text?, day?, done?, row?, person?}` | 204 | 401, 403, 404, 422 |
| `DELETE /api/crm-tasks/{id}` | member | | 204 | 401, 403, 404 |

```ts
type Task = { id: string; text: string; day: string; done: boolean; row: Named | null; person: Named | null }
type Today = { late: Task[]; today: Task[]; next: Task[] }
```

- `person` is a team member. It defaults to the person who makes the task; `null` makes it everybody's (a task that is no one's in particular). Someone outside the team answers 422 "Pick someone in the team.".
- `row` is a person, company or deal of this CRM (422 otherwise), or `null` for none.
- `text` is 1 to 200 readable characters; `day` is a date (`2026-12-31`), in UTC for "today".
- `GET .../tasks` lists the open tasks only: `late` before today, `today`, and `next` for the seven days after today. With `everyone=false` (the default) only the person's own tasks are listed; `everyone=true` lists every task of the CRM. Each list is in day order.
- A task with `done: true` is not listed any more, and is kept until it is deleted.

### Pipeline

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `GET /api/crm/{id}/pipeline` | viewer | | `Pipeline` | 401, 404 |
| `POST /api/crm/{id}/pipeline` | owner | `{chances?, stale_days?}` | 204 | 401, 403, 404, 422 |

```ts
type StaleDeal = { id: string; name: string; days: number }
type StageLine = { id: string; stage: string; count: number; total: string; expected: string; stale: StaleDeal[]; stale_count: number }
type Pipeline = { stages: StageLine[]; chances: Record<string, number>; stale_days: number }
```

- `stages` are the choices of the stage column in their order, each with its `id`, its name as `stage`, its count, its total value and its expected value as decimal text in units of the currency (`"1099"`, `"50.5"`), never in smallest units, and without an exponent.
- `expected` is each deal's value times its stage's chance, in per cent, added up.
- `stale` lists at most 50 of the open deals that stood longer than `stale_days` in their stage, the longest standing first, with the days; `stale_count` is the count of all of them. A deal's days run from its last stage move, or from when it was made. Won and Lost have none.
- Deals without a stage are counted nowhere.
- `POST` sets the chances of the stages it names by their ids (each 0 to 100, any other id else 422 "Pick a stage of this pipeline.") and `stale_days` (1 to 365). Only an owner may set them.
- Moving a deal to **Lost** needs its reason, `deals.lost_because`: in the same change, or already kept. Without it the whole change is refused with 422 "Say why the deal was lost.".
- A deal made or imported without a stage gets the first stage of the pipeline. A deal made by hand as Lost needs its reason too, in the same request (422 "Say why the deal was lost."); a file imported into the deals table does not.
- Moving a deal to **Won** sets its close day (`deals.close_day`) to today in UTC, when the close day is empty.
- The rules find the stages by their names, so a stage that is renamed loses them; keep Won and Lost as they are.

### Duplicates

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `GET /api/crm/{id}/duplicates?table=people` | viewer | | `Duplicates` | 401, 404, 422 |
| `POST /api/crm/{id}/merge` | member | `{keep, drop, take?}` | 204 | 401, 403, 404, 422 |

```ts
type Duplicates = { groups: { why: string; rows: Row[] }[]; more: number }
```

- `table` is `people` (the default) or `companies`.
- People are likely duplicates when they share an email (in any letter case), a phone with the same digits, or a name (in any letter case) at the same company. Companies are likely duplicates when their websites match, without the scheme, a leading `www.` or a final slash, in any letter case.
- A row may be in several groups. At most 100 groups are listed; `more` counts the rest.
- Nothing is joined by itself. `merge` joins `drop` into `keep`, both of one table of this CRM (422 otherwise).
- Only people and companies can be joined (422 "Only people and companies can be joined."). A plain cell of `keep` keeps its value, unless `take` says `drop`; an empty cell of `keep` takes the value of `drop`, unless `take` says `keep`. `take` cannot name a link or a file column (422).
- The values that are not kept are written in the "Joined with" line of the timeline, as "Lost: Title: value; ...".
- Links and files of both rows move to `keep`, with their comments, timeline lines and tasks. A cell would hold more than 100 rows or more than 20 files after the join: 409, and nothing is changed.
- `take` names, for a column that is not a link, `keep` (the default) or `drop`: the value of that cell is the dropped row's, or empty when it has none. Links are always joined: every link of both rows stays, once each.
- The kept row gets every link, file, comment, timeline line and task of the dropped row, and a timeline line "Joined with {name}". Its history gets the cells that changed. The dropped row is then deleted, in one transaction, under the book's lock.
- A pair of one row is 422. Rows of two tables are 422. A link column in `take` is 422 "Pick a column that is not a link, to keep its value.".

### Email log

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/crm/{id}/emails` | member | `{text, rows?}`, a pasted email | 201 `{people}` | 401, 403, 404, 413, 422 |
| `POST /api/crm/{id}/emails/eml` | member | the .eml file, as the raw body | 201 `{people}` | 401, 403, 404, 413, 422 |

```ts
type Logged = { people: Named[] }
```

- The email goes on the timeline of each person whose address is in its From, To or Cc (`kind` `email`), in any letter case. Nothing else is kept: no attachment, and no address of anyone else.
- The text is the subject, a blank line, then the plain text of the email, or else its HTML read as text without scripts and styles. It is kept up to 20,000 characters. An email with neither is kept as "Email with no text".
- An email of more than 5 MB answers 413, and the file is refused while it is read. An email with no address of a person in this CRM answers 422 "No person in this CRM has an address in this email.". A file that cannot be read answers 422 "That email cannot be read.". Any other broken email is read as far as it can be; it never answers 500.
- `rows` (at most 100 people of this CRM) names the people for a pasted text with no headers; then no address is needed. Each row must be a person of this CRM (422 otherwise).
- The entry is dated by the email's Date header, and by now when that is missing, unreadable or in the future.
- The text of an HTML email is read as the assistant reads mail (`app/html_text.py`): hidden parts and scripts are left out.
- Nothing is read from a mailbox.

### AI

Needs AI to be on (`config.ai`); without it, 404. Nothing is saved by the model: the answers are suggestions, and the person saves what they tick with the routes above. The model never picks an id.

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/crm/{id}/suggest` | member | `{text}` | 200 `Proposal` | 401, 403, 404, 422, 429, 502 |
| `POST /api/crm/{id}/rows/{row_id}/briefing` | viewer | | 200 `Briefing` | 401, 403, 404, 422, 429, 502 |

```ts
type Proposal = { people: { name: string; email: string | null; phone: string | null; company: string | null }[]; company: { name: string; site: string | null } | null; task: { text: string; day: string | null } | null; stage: "New" | "Talking" | "Offer" | "Won" | "Lost" | null }
type Briefing = { summary: string }
```

- `suggest` reads a pasted signature, email or note, and proposes the people, company, task and stage it names. The text is at most 20,000 characters. An answer that does not fit the shape is asked again once, then 502.
- `briefing` sums up a row's timeline, with the timeline of the rows it links to, for "What should I know before the call?". It answers 403 "The team's owner has not let the AI read its rows." unless the team's owner has turned on `ai_reads_rows` (`POST /api/teams/{id}/ai-reads-rows`). A row with nothing written on it answers "Nothing is written on this yet." without asking the model. At most the newest 60,000 characters of the timeline go to the model; the older lines are left out.
- Each request counts against the person's daily AI limit, as every AI route does.

### Numbers

| Route | Who | Answer | Errors |
|---|---|---|---|
| `GET /api/crm/{id}/numbers` | viewer | `Numbers` | 401, 404 |

```ts
type Numbers = { months: { month: string; won: number; lost: number; won_total: string; lost_total: string }[]; share_won: number | null; mean_days_to_win: number | null; by_person: { name: string; won: number; lost: number }[] }
```

- A deal counts when it is in Won or Lost. Its month is the UTC month of its last stage move, or of the day it was made when it never moved (`month` is `YYYY-MM`).
- `share_won` is the won deals over the won and lost ones: a fraction from 0 to 1 (0.5 is half), or `null` when none is decided.
- `mean_days_to_win` is the mean of the days from when each won deal was made to its win, to one decimal; `null` when none is won.
- `months[].won_total` and `lost_total` are decimal text in units of the currency, as the pipeline's totals are (`"1099"`, never smallest units).
- `by_person` counts by each deal's owner, by name ("Team member" when they have none); deals with no owner are "No owner". Nobody's email is shown.
- Open deals count nowhere.

### CSV of people or companies

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `POST /api/crm/{id}/import?into=...` | member | the file, as the raw body; `into` as JSON in the query | 201 `{imported, duplicates}` | 401, 403, 404, 413, 422 |

- `into` is the Tables import's `existing` form (`{"into":"existing","table":"<id>","columns":[{"from":"Name","to":"<column id>"}]}`), and its `table` must be the People or the Companies table of this CRM (422 otherwise, as for a file of another kind). The rules, limits and answers are those of `POST /api/teams/{id}/import/csv`, and `imported` is its answer.
- `duplicates` is the listing of `GET /api/crm/{id}/duplicates` for that table, taken after the import. Nothing is joined by the import.

### Row page

| Route | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `GET /api/crm/{id}/rows/{row_id}` | viewer | | `RowPage` | 401, 404, 422 |

```ts
type CellOut = { column_id: string; title: string; kind: string; meaning: string | null; value: unknown }
type Linked = { id: string; name: string; table: "people" | "companies" | "deals" }
type RowPage = { id: string; table: "people" | "companies" | "deals"; name: string; cells: CellOut[]; links: Linked[]; tasks: Task[] }
```

- `row_id` is a person, company or deal of this CRM (422 otherwise). `cells` has every column of its table in order, with its value as the table gives it and `meaning` as the role name of the column (`people.email`, `deals.stage` and so on), or null.
- `links` are the people, companies and deals it links to, in either direction, with their names. `tasks` are its open tasks, in day order, as `GET .../tasks` gives them.
- A row's name is the text of the first column of its table that is not a link.
