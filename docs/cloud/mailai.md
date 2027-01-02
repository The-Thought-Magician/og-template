# Mail and AI calls of the cloud

Status: written on 2027-01-01. Only the Amazon live check has been run (see [mailai-amazon.md](mailai-amazon.md)); the other clouds are tested with a fake, not live.

## What it does

- Email: the cloud's send calls go through the app's own mail sender (`EMAIL_PROVIDER`).
- AI text: the cloud's text calls go through the app's own AI provider (`AI_TEXT_PROVIDER`).
- Both are off until their switch is set, and a call with its switch off is refused in the cloud's own error shape.
- Each part has its own page: `mailai-amazon.md`, `mailai-azure.md`, `mailai-google.md` and `mailai-oracle.md`.

## The parts

| Cloud | Email | AI text |
| --- | --- | --- |
| Amazon | SES v2 and v1 | Bedrock Runtime Converse and InvokeModel, with streams |
| Azure | Communication Services Email | Azure OpenAI chat and responses |
| Google | none (Google has no email service here) | Gemini API on Vertex AI |
| Oracle | Email Data Plane SubmitEmail | Generative AI chat (ON_DEMAND, GENERIC) |

## Switches

- Amazon: `CLOUD_MAIL_SEND`, `CLOUD_MAIL_A_DAY` (100), `CLOUD_AI`, `CLOUD_AI_A_DAY` (100).
- Azure: `CLOUD_MAILAI_AZURE_MAIL_ENABLED`, `CLOUD_MAILAI_AZURE_MAIL_A_DAY`, `CLOUD_MAILAI_AZURE_AI_ENABLED`, `CLOUD_MAILAI_AZURE_MAX_OUTPUT_TOKENS`.
- Google: `CLOUD_MAILAI_GOOGLE_ENABLED`, `CLOUD_MAILAI_GOOGLE_MAX_OUTPUT_TOKENS`.
- Oracle: `CLOUD_MAILAI_ORACLE_SEND_ENABLED`, `CLOUD_MAILAI_ORACLE_SEND_A_DAY`, `CLOUD_MAILAI_ORACLE_AI_ENABLED`, `CLOUD_MAILAI_ORACLE_MAX_OUTPUT_TOKENS`.

## Keys

- `--mail PREFIX`: the key may send email only from a From address that starts with the prefix.
- `--ai PREFIX`: the key may use only a model name that starts with the prefix (Amazon Bedrock, Google, Azure AI, Oracle).
- `--ai-user EMAIL`: the app user whose daily AI limit pays for the key's requests.
  Amazon keys without it keep their own daily count.
- Every option of `key add` is in [keys.md](keys.md).
- A key made without an option cannot use that option's calls.
- Azure's mail and AI keys are made with `--cloud azure-mail` (`--mail` only) and `--cloud azure-ai` (`--ai` and `--ai-user`).
- A key that is given an option its kind does not take is refused by `key add`, with the flag named.

## Limits

- Email is counted per key in the last 24 hours, in `cloud_mail_sent` (Amazon, Oracle) or `cloud_mail_operations` (Azure).
- AI text is counted per key in its own table `cloud_ai_uses` (Amazon), or in the app's daily limits of the key's app user (Google, Azure AI, Oracle).
- A refused call is not counted. A stream that fails after it started gives its request back.

## What is refused

- Copies (cc and bcc), HTML bodies, raw MIME, templates, attachments and custom headers, because the app's mail sender takes one recipient and plain text.
- A subject, an address or a display name with a line break, which a mail header cannot carry.
- Tools, sampling settings, guardrails, images and other non-text parts of AI calls.
- Streaming of Oracle chat, and Google's and Azure's calls that this server does not build.
- Every refusal is one plain sentence, with the cloud's own error name.

## Answers name the model that answered

- The model name is the app's AI provider's own setting (`<provider>_model`).
- A provider whose model name setting is empty gets no answer: the call is refused, and no name is made up from the provider's name.
- No answer names a model that did not answer.

## Not confirmed

- The error names and HTTP codes for a used-up quota are marked in each part's page.
- Azure's Entra sign-in for the mail and AI audiences needs a scope change that is not written yet.
- The Oracle and Google wire shapes are written from the official clients' code as the part's facts file says.

## Where the code is

- `api/app/cloud/mailai/`: the package.
- `api/tests/cloud/test_mailai_*.py` and `api/tests/live/cloud_mailai_*.py` (the live files run only when the owner asks).
