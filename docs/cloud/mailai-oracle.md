# Oracle mail and AI calls

Tested with a fake. The live check passed with the official client (oci 2.195.1) on 2027-01-02, using the server's file outbox and a fake AI command, so no real mail or AI was used. Written on 2027-01-01.

Our cloud answers two Oracle calls: sending an email (Email Delivery's SubmitEmail) and chat text (Generative AI's chat).
Oracle's official Python SDK works against our server when its service address and its keys are changed.
Nothing here calls a real Oracle service.

## Switches

Both are off by default, and a call with its switch off is refused with a sentence.

- `CLOUD_MAILAI_ORACLE_SEND_ENABLED` (default `false`): email through the app's mail sender.
- `CLOUD_MAILAI_ORACLE_SEND_A_DAY` (default `100`): the most emails one key may send in 24 hours.
- `CLOUD_MAILAI_ORACLE_AI_ENABLED` (default `false`): chat through the app's AI provider.
- `CLOUD_MAILAI_ORACLE_MAX_OUTPUT_TOKENS` (default `4096`, at most `4096`): the most output tokens one chat call may ask for.

The settings class is `OracleMailaiSettings` in `api/app/cloud/mailai/settings_oracle.py`.
Email needs the app's `EMAIL_PROVIDER`.
Chat needs the app's `AI_TEXT_PROVIDER`.

## Keys

Make the key with these options:

- `--mail PREFIX`: the From address of an email must start with this prefix (the same option as the Amazon mail calls).
- `--ai PREFIX`: the model ids the key may ask for must start with this prefix. Without it, every chat call is refused.
- `--ai-user EMAIL`: the app user whose daily AI limit pays for the key's chat calls. Without it, every chat call is refused.

## Email: SubmitEmail

`POST /20220926/actions/submitEmail`, the same path and body as Oracle's Email Data Plane.

Carried, as one email through the app's mail sender:

- `sender.senderAddress` (`email`, and an optional `name`), and `sender.compartmentId` (an OCID).
- `recipients.to`, with exactly one address.
- `subject` and `bodyText`.

Refused with a sentence when set (the app's mail sender cannot carry them):

- `recipients.cc` and `recipients.bcc`.
- `bodyHtml`.
- `replyTo`.
- `headerFields`.
- `messageId`: this server does not set the Message-ID header, so the id in the answer is the server's own record id.

The answer is `messageId`, `envelopeId` and `suppressedRecipients` (always empty: no suppression list is kept).
Each sent email counts toward the key's 24-hour limit, in the table shared with the Amazon mail calls.

`submitRawEmail` is refused: a raw MIME message is not split here.

## AI text: chat

`POST /20231130/actions/chat`, with `servingMode` of type `ON_DEMAND` and `chatRequest` of the `GENERIC` format.

Carried, through the app's AI provider and the daily AI limit of the key's app user:

- `messages`: roles `SYSTEM` (first only), `USER` and `ASSISTANT`, with `TEXT` parts. Several text parts of one message are joined with a new line.
- `maxTokens`: from 1 up to `CLOUD_MAILAI_ORACLE_MAX_OUTPUT_TOKENS`. A larger value is refused; an absent value means the cap.
- `isStream` set to `false`.

Refused with a sentence when set: `isStream: true`, every other sampling or tool field (temperature, topP, topK, stop, seed, tools and the rest), `apiFormat` other than `GENERIC`, `servingType` other than `ON_DEMAND`, roles `TOOL` and `DEVELOPER`, and non-text parts.

The answer's `modelId` and `modelVersion` are the model the app's provider is set to, not the name the client asked for.
If the provider's model name setting is empty, the call is refused with `ServiceUnavailable` (503), and its count is undone.
A request the provider does not answer is given back to the daily limit.

Other Generative AI calls (`generateText`, `summarizeText`, `embedText`, `rerankText`, `applyGuardrails`) are refused with a sentence.

## Sign-in and errors

Each call is signed with Oracle's HTTP signature, checked by the same sign-in as the other Oracle calls of this cloud.
A refusal is Oracle's error shape: `{"code": ..., "message": ...}` with the `opc-request-id` header.
The error names are our reading of Oracle's, not copied from its documents (see below).

## Not confirmed

- The stream shape of a chat reply, so streaming is refused.
  The SDK says only that the reply is sent as server-sent events.
- The values of `finishReason`. Served as `stop`, `length` and `other`.
- The error codes and statuses of Oracle's own refusals (`NotAuthorizedOrNotFound`, `LimitExceeded`, `ServiceUnavailable` and the rest).
- The meaning of `modelVersion` in the answer. It is set to the provider's model name.
- The Message-ID of the email: the answer's `messageId` is our record id, not a header of the mail.

## Trying it

`api/tests/live/cloud_mailai_oracle.py` runs the official SDK against a server started with the switches on. It is not part of the normal run.
