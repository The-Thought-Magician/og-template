# AI text, contacts, push, search and vectors

Each feature is off until its `<FEATURE>_PROVIDER` is set.
A platform's own setting names are at the top of its file in `api/app/platforms/<feature>/`.
The list of platforms is in [platforms.md](platforms.md).
An address in a setting must be https, except on `localhost` and `127.0.0.1`.
Every platform here was tested with made-up answers only.

## AI text

`Writer.answer` takes a system text, a list of messages and a token limit, and returns the text, the tokens used and why it stopped.
`Writer.stream` gives the same in pieces.
Try a provider from `api/`: `uv run python -m app.ask --provider mistral "question"`.
Without `--provider` it uses `AI_TEXT_PROVIDER`.
Insights and the Assistant still use Anthropic with their own settings.
Prompts and answers are never logged and are not part of an error.

## Contacts

`Contacts.save` creates or updates a contact by email.
`Notes.add_note` adds a note on the platforms that have notes.

## Push

`Pusher.send` sends a title, a text and a link to one device or user.
`PUSH_PROVIDER=web_push` is our own Web Push: `to` is the browser's subscription as JSON.
`VAPID_PRIVATE_KEY` is a P-256 private key in base64url, and `VAPID_SUBJECT` is a `mailto:` or `https:` address.
The app stores no subscriptions and ships no service worker.
An endpoint that names this machine or a private address is refused, but a public name that resolves to one is not.

## Search

`Search` adds, removes and finds one owner's documents.
`SEARCH_PROVIDER=postgres` is our own full text search, with English word forms.
Its owner is a user's id, and removing the account removes the documents.
Each platform needs `owner` set up as a filterable exact-match field, as its file says.

## Vectors

`Vectors` adds, removes and finds the nearest of one owner's vectors, and returns their ids.
`VECTORS_PROVIDER=postgres` is our own exact cosine search.
It does not use pgvector, so it reads all of the owner's vectors for each question: move to a platform when that is slow.
Give a platform's collection the cosine measure.
