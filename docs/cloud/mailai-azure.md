# Azure mail and AI calls of our cloud

Status: the calls passed with the official clients on 2027-01-02 (azure-communication-email 1.1.0 and openai 3.76.1), with a file outbox for the email and a fake AI provider behind our server.

Two services are served, each with its own shape:

- Communication Services Email: `POST /emails:send` and `GET /emails/operations/{id}`.
- Azure OpenAI: `POST /openai/deployments/{name}/chat/completions` (api-version `2024-10-21`), and on the v1 route `POST /openai/v1/chat/completions` and `POST /openai/v1/responses` (api-version `v1`, or none).

Both are off until their switch is set.

## Switches and limits

| Setting | Default | What it does |
| --- | --- | --- |
| `CLOUD_MAILAI_AZURE_MAIL_ENABLED` | `false` | Sends email through the app's mail sender (`EMAIL_PROVIDER`). |
| `CLOUD_MAILAI_AZURE_MAIL_A_DAY` | `100` | Most emails one key may send in 24 hours. |
| `CLOUD_MAILAI_AZURE_AI_ENABLED` | `false` | Answers AI calls through the app's AI provider (`AI_TEXT_PROVIDER`). |
| `CLOUD_MAILAI_AZURE_MAX_OUTPUT_TOKENS` | `4096` | Most output tokens one call may ask for. |

With a switch off, its calls are refused with a plain sentence.
With no mail sender or AI provider set, the call is refused with a sentence that names the setting.

## Keys

- `key add --cloud azure-mail --mail PREFIX` makes an access key.
  The text is shown once, as the `accesskey` of `endpoint=<our address>/;accesskey=<text>`.
  The sender of each email must start with `PREFIX`, or the send is refused.
- `key add --cloud azure-ai --ai PREFIX --ai-user EMAIL` makes an api-key.
  The text is shown once, as the `api-key` header.
  On the `/openai/v1/` route it may be the bearer token too, as the plain OpenAI client sends it.
  The deployment name must start with `PREFIX`.
  Every AI request counts against the daily limits of the app user `EMAIL`.
- A bearer token of our Entra address is accepted too, with the audience of each service.
  Not confirmed: the Entra address must issue tokens for those scopes before this works; today it issues them for the vault only.

## Mail

- A send answers `202 Accepted` with an `Operation-Location` header.
  The outcome is read from that address: `Succeeded`, or `Failed` with the error code `SendFailed`.
  The email goes out in the same call, so a send the app's mail sender refuses is `Failed`, not an error at the send.
- One email is sent per address in `to`, because the app's mail sender takes one recipient per email.
- `cc` and `bcc` are refused with a sentence.
- `attachments`, `replyTo`, and `content.html` are refused with a sentence.
- Only the `In-Reply-To` and `References` headers are sent.
- `userEngagementTrackingDisabled` is accepted; this server does no engagement tracking, so there is nothing to turn off.
- A sent operation keeps its id, its time, how many emails it sent, and its outcome.
  It never keeps the text.
- `Operation-Id` (a UUID) may be sent by the client; a second send with the same id is a conflict.
- Not confirmed: the status code and error code of a wrong `api-version`, a duplicate id, an unknown operation, and a quota refusal.
  This server uses `400`, `409`, `404` and `429`, with the names `BadRequest`, `Conflict`, `NotFound` and `TooManyRequests`.

## AI text

- The answer names the model the app's AI provider is set to.
- A provider with no model name set gets `ServiceUnavailable` (503), and no answer is sent.
- A subject, a display name or an In-Reply-To or References header with a line break is refused with `BadRequest` (400), before anything is sent.
  It never names the deployment the client sent.
- Each request is taken from the daily limits of the key's app user, and given back when the provider does not answer.
- Only text is taken: system, developer, user and assistant messages.
  Images, files, tools, functions, and stored responses are refused with a sentence.
- These fields are refused when set, because the app's provider cannot take them: `temperature`, `top_p`, `n`, `stop`, `seed`, `logprobs`, `tools`, `response_format`, and others listed in `azure_values.py`.
- The answer length is `max_tokens` or `max_completion_tokens` (chat), or `max_output_tokens` (responses), and never above `CLOUD_MAILAI_AZURE_MAX_OUTPUT_TOKENS`.
- A stream of chat sends a role chunk, the text in pieces, a finish chunk, the usage if `stream_options.include_usage` asked for it, and `[DONE]`.
- A stream of responses sends the named events in the order the spec lists.
- The provider reports no cached or reasoning tokens, so those counts are `0`, which means "not reported".
- Responses are never stored: `store` is `false` in each answer, and a stored response cannot be read again (`501`).
- Not confirmed: `finish_reason` `other` from a provider becomes `content_filter` here, which is a guess.
- Not confirmed: the response of a failed or cut-short responses stream uses `server_error` and `ServiceUnavailable` as codes.
- Not built: completions, embeddings, audio, images, and the other Azure OpenAI calls. They are refused with `501`.

## Errors

- Mail calls answer with `{"error": {"code", "message"}}` and the header `x-ms-error-code`.
- AI calls answer with `{"error": {"code", "message"}}`.
- The refusals of the app's own AI limits keep their sentence: a used-up day is `TooManyRequests` with the app's own words.

## Signatures

- Mail calls are signed with the access key in the HMAC-SHA256 scheme Communication Services uses.
- The server checks the body hash and the date (15 minutes, not confirmed against Azure's own window), then tries each azure-mail key.
- Each key's secret is kept encrypted with `CLOUD_SECRET`, so a key made with another secret is refused.

## Tests

- `tests/cloud/test_mailai_azure_units.py` checks addresses, refusals before a sign-in, and the reading of bodies, with no database.
- `tests/cloud/test_mailai_azure_shapes.py` checks the answers, streams, signatures, and the mail and AI helpers, with no database.
- `tests/cloud/test_mailai_azure_calls.py` checks the same calls through the server, with the database.
- `tests/live/cloud_mailai_azure.py` runs the official clients against a running server.
  It needs `AZURE_MAILAI_URL`, `AZURE_MAIL_ACCESS_KEY`, `AZURE_MAIL_SENDER`, `AZURE_MAIL_TO`, `AZURE_AI_API_KEY` and `AZURE_AI_DEPLOYMENT`, and it is run by hand.
