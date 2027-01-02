# Google AI text calls (Vertex AI Gemini)

Status: tested with the official client (see Tests below); the answers came from a local fake `claude`, not a real AI service.

## What it does

Our cloud answers Google's Vertex AI text calls, so that the official Google client works against this server.
The client needs only a new address and a key from `key add --cloud google`.
The answer comes from the app's own AI provider, the one set by `AI_TEXT_PROVIDER`.
Each answer uses one request of the daily AI limit of the app user that the key belongs to.

Google has no email sending service, so this part has no email calls.

## Calls that are served

- `POST /v1/projects/{project}/locations/{location}/publishers/google/models/{model}:generateContent`
- `POST /v1beta1/projects/{project}/locations/{location}/publishers/google/models/{model}:generateContent`
- `POST` the same two addresses with `:streamGenerateContent?alt=sse`, as the official client asks.

The request can hold `contents` (text parts only), `systemInstruction` (text only), and `generationConfig` with `maxOutputTokens` only.

## Calls that are refused

Each refusal has Google's error shape: `{"error": {"code", "message", "status"}}`.

- Fields the app cannot do, such as `tools`, `safetySettings`, `labels`, `temperature`, `topP`, `responseSchema`, and any part that is not text. These get `INVALID_ARGUMENT` (400) and a sentence that names the field.
- `countTokens`, `computeTokens`, `embedContent`, `batchEmbedContents`, the `predict` family, and the publisher configs. These get `UNIMPLEMENTED` (501) and a sentence.
- Other publishers (for example `publishers/anthropic`) get `NOT_FOUND` (404).
- Any other address of Vertex AI gets `NOT_FOUND` (404).
- A location other than the server's `CLOUD_REGION` gets `NOT_FOUND` (404).
- A model name the key may not use gets `PERMISSION_DENIED` (403).
- Express mode (an API key, no project) is not built.
- Streaming without `alt=sse` is refused with `INVALID_ARGUMENT`.

## The model name in the answer

The answer's `modelVersion` is the model the app's provider is set to, from its own setting (for example `GEMINI_MODEL`).
The name the client asked for is a label only.
So if the app answers with another provider, the answer says that provider's model, and no Gemini name is made up.
If the provider's model name setting is empty, the call is refused with `FAILED_PRECONDITION` (400), and no answer is sent.

## Limits and refusals of the app

- `FAILED_PRECONDITION` (400) when no AI provider is set.
- `RESOURCE_EXHAUSTED` (429) when the day's limit is used up, with the app's own sentence.
- `PERMISSION_DENIED` (403) when the key has no app user, the user is gone, or the provider is claude_cli and the user is not its owner.
- `UNAVAILABLE` (503) when the provider does not answer. The request is given back to the limit in this case.

## Settings

| Name | Default | What it does |
| --- | --- | --- |
| `CLOUD_MAILAI_GOOGLE_ENABLED` | `false` | Turns the Vertex AI calls on. Off means every call is refused. |
| `CLOUD_MAILAI_GOOGLE_MAX_OUTPUT_TOKENS` | `4096` | The most output tokens one call may ask for, from 1 to 4096. |

`AI_TEXT_PROVIDER` must also be set, because the answer comes from the app's provider.

## The key

- `key add --cloud google --ai PREFIX --ai-user EMAIL` makes a key.
- `--ai PREFIX` limits the model names the key may ask for. An empty prefix means every name.
- `--ai-user EMAIL` names the app user whose daily limit pays. The email must belong to an app user.
- Without `--ai-user`, every AI call of the key is refused.

## Streaming

The server sends one `data:` event for each piece of text, then one last event with `finishReason` and the token counts.
If the provider fails before the first piece, the request gets a status (503) and is given back.
If it fails after a piece was sent, the stream ends with an error object, because the status was already sent. That request is not given back.

## Not built

- Counting and computing tokens.
- Embeddings.
- Tools, function calling, grounding, and safety settings.
- Images, audio, video, and files as input.
- Thinking settings, generation settings other than `maxOutputTokens`.
- Express mode with an API key.
- Model lists, model info, tuning, and caches.
- gRPC. The official client speaks REST only.

## Not confirmed

- Whether the official client sends a `systemInstruction` with a role. The server accepts `user` and `model` there and uses only the text.
- Whether each AI provider accepts an empty system text. When the client sends no `systemInstruction`, the server passes an empty string, and a provider may refuse it.
- The exact token request that google-auth makes for Vertex calls. The sign-in accepts the audience of `aiplatform.googleapis.com` and of our own host, the same way the secrets calls do.
- Whether Google sends a stream error in this same error-object form. The server uses that form.
- How the official client reacts to `modelVersion` that is not a Gemini name. The server sends the real provider model.

## Where the code is

- `api/app/cloud/mailai/google.py`: the entry point, the refusals and the shape of the answer.
- `api/app/cloud/mailai/google_path.py`: reads the address.
- `api/app/cloud/mailai/google_values.py`: reads the JSON and builds the answer and the events.
- `api/app/cloud/mailai/google_ai.py`: takes the request from the app's limit and calls the app's provider.
- `api/app/cloud/mailai/settings_google.py`: the two settings above.
- `api/tests/cloud/test_mailai_google_*.py`: the tests, with no network and no model.
- `api/tests/live/cloud_mailai_google.py`: the official client, run against a running server.

## Tests with the official client

Tested with the official client: google-genai 3.12.0 on 2027-01-02, 6 checks passed (`cloud_mailai_google.py`). The answers came from a local fake `claude` command, not from a real AI service.
