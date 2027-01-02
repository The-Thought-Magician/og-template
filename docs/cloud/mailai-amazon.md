# Amazon mail and AI calls

This part answers the email and AI calls of three Amazon services: SES v2, SES v1 and Bedrock Runtime.
The code is in `api/app/cloud/mailai/` (files `amazon*.py`).
The facts it follows are copied from the official models.

## Switches

Every switch is off by default.
A call that needs a switch that is off is refused with a plain sentence.

- `CLOUD_MAIL_SEND=true` turns on sending email through the app's own mail sender (`EMAIL_PROVIDER`).
- `CLOUD_MAIL_A_DAY=100` is the most emails one key may send in any 24 hours.
- SES reports this number as its quota.
- `CLOUD_AI=true` turns on AI text through the app's own AI provider (`AI_TEXT_PROVIDER`).
- `CLOUD_AI_A_DAY=100` is the most AI requests one key may make in one UTC day.

The settings are read in `api/app/cloud/mailai/settings_amazon.py`.

## Keys

A key that may send email is made with `--mail PREFIX`, for example `python -m app.cloud key add --mail ops@`.
The key may send only from a From address that starts with that prefix.
A key made without `--mail` cannot send email.
AI calls need `--ai PREFIX` (for example `key add --ai anthropic.`): the model id in the path must start with it.
A key made with `--ai-user EMAIL` pays its AI requests from that app user's daily limits, as the Google, Oracle and Azure AI keys do.
A key made without `--ai-user` keeps its own daily count.
Every option is listed in [keys.md](keys.md).
A key made without `--ai` gets `AccessDeniedException` (403) for every model id, and nothing is counted.
A model id with a region prefix, such as `us.anthropic.claude-x`, does not start with `anthropic.`, so it needs its own key with `--ai us.anthropic.`.
A key with no `--ai-user` has its own daily count of AI requests (`CLOUD_AI_A_DAY`), separate from any app user's limit.

## Calls served

- SES v2 (`/v2/email/...`):
  - `SendEmail` sends one plain text email.
  - `GetAccount` reports whether sending is on and the 24-hour quota.
- SES v1 (a form posted to `/`):
  - `SendEmail` sends one plain text email, and answers in XML.
  - `GetSendQuota` and `GetAccountSendingEnabled` report the same figures.
- Bedrock Runtime (`/model/{modelId}/...`):
  - `Converse` answers with the app's AI provider.
  - `ConverseStream` streams the answer in the AWS event stream format.
  - `InvokeModel` takes the Anthropic Messages body, and its answer has the same shape.
  - `InvokeModelWithResponseStream` streams that body in chunks.

## Refused, with the reason

- Copies (Cc and Bcc), more than one To address, HTML bodies, raw MIME, attachments, custom headers and Reply-To are refused.
- The app's mail sender takes one recipient and one plain text body.
- Templates (SES `Template` content, `SendTemplatedEmail`, `SendBulkEmail`) are refused.
- This server keeps no templates.
- Configuration sets, tags, tenants, endpoints, contact lists, identity ARNs and return paths are refused.
- This server has none of them.
- Bedrock tools, images, documents, audio, video, guardrails, temperature, top P, top K, stop sequences and extended thinking are refused.
- The app's AI takes text only, with no sampling settings.
- `CountTokens`, `ApplyGuardrail` and the asynchronous invocations are refused.
- Bedrock bodies of model families other than Anthropic are refused.
- Every other SES v2 or v1 call, and every other path, is refused with the cloud's own error name and a sentence.

## Lines in mail and headers

- A subject, a sender, a recipient or a display name with a line break (CR or LF) is refused before anything is sent.
- SES v2 answers `BadRequestException` (400) and SES v1 answers `InvalidParameterValue` (400).
- Nothing is sent and nothing is counted for a refused call.

## Answers name the model that answered

- The model name is the app's AI provider's own setting (`<provider>_model`), read as the other parts read it.
- With no provider set, no model name is known, so no answer is sent.
- With a provider set but no model name in its setting, no answer is sent either (`InternalServerException`, 500).
- A Converse answer carries the name in `additionalModelResponseFields.served_model`.
- An InvokeModel answer carries it in `model`.
- A Converse answer says `tokens_reported: false` when the provider gave no token counts.
- Then its token counts are zero.

## Limits and how they are counted

- Each email is counted per key, in the table `cloud_mail_sent`.
- Each AI request of a key with `--ai-user` is counted in that app user's daily limits, with the app's own limit for people and teams.
- Each AI request of a key without `--ai-user` is counted per key, in the table `cloud_ai_uses`.
- The email count is a rolling 24 hours.
- The AI count is per UTC day.
- The count and the send happen in one transaction with a lock per key, so two calls of one key cannot both use the last unit.
- A refused call is not counted.
- A stream that fails after it started gives its AI request back.
- `MaxSendRate` is a fixed figure of 1.0 for clients.
- It is not enforced.

## Tables and the lock

- `cloud_mail_sent` keeps the id and time of each email.
- It keeps no address and no text.
- `cloud_ai_uses` keeps a count per key and day.
- The lock is a Postgres advisory transaction lock on the key.

## Not confirmed

- The error code SES answers when the daily quota is used up is not confirmed.
- This server uses `LimitExceededException`.
- The error code SES v1 answers for a bad parameter is not confirmed.
- This server uses `InvalidParameterValue`.
- Whether the official clients read the event stream exactly as written is not confirmed.
- It is checked only by the live script.
- The token counts at the start of a stream are zero, because the provider gives them at the end.
- Bedrock's `stopReason` for an "other" stop is sent as `end_turn`, because Bedrock has no name for it.

## Checking it

`tests/live/cloud_mailai_amazon.py` runs the official boto3 clients against a running server.
It sends real email through the app's mail sender, and it asks the app's AI provider.
Run it only when the owner says so, with the switches on and a key made with `--mail`.
Passed with the official client (boto3 1.45.11) on 2027-01-02: 7 of 7 checks, with mail written to the server's file outbox and AI answered by a local fake program.
