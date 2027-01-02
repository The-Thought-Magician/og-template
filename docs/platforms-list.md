# Backend platforms: the list without duplicates

Count: 191 rows.
Rule: one platform per vendor product.
Several rows for the same product are one platform, and their extra calls are operations, not new platforms.

Status keys:

- `have` means a file already exists in `api/app/platforms/<feature>/`.
- `add` means the feature interface exists and the docs page can be read, so a file can be written.
- `no-fit` means the interface cannot carry the call, so it is not written.
- `no-interface` means the feature has no interface in `api/app/platforms/`.
- `not-readable` means the docs page is gone, blocked, or needs login (CSV status `gone`, `blocked`, or `login needed`).

## Rows merged into another row (17)

- `deepgram_listen` into `deepgram_listen_v2`
- `plivo_sms` into `plivo_sms_v2`
- `auth0_token` into `auth0`
- `cognito_token` into `amazon_cognito`
- `neon_api` into `neon_projects`
- `vonage_messages` into `vonage_sms`
- `weaviate_objects` into `weaviate`
- `gotenberg_chromium_html` into `gotenberg`
- `okta_oidc` into `okta`
- `gitlab_oauth` into `gitlab`
- `github_oauth` into `github`
- `discord_oauth` into `discord`
- `twitch_oauth` into `twitch`
- `yahoo_oauth` into `yahoo`
- `linkedin_oauth` into `linkedin`
- `dropbox_oauth` into `dropbox`
- `supabase_auth` into `supabase`

## Unique platforms (174)

### email

- `resend`, `postmark` (mismatch), `sendgrid`, `mailgun`, `amazon_ses`, `brevo`, `sparkpost`, `mailjet`, `mailersend`, `mailtrap`, `smtp2go`, `zeptomail`: have.
- `smtp2go` has a file, but its CSV status is `gone`; recheck its docs.
- `gmail_api`, `microsoft_graph_mail`, `elastic_email` (mismatch), `customer_io` (mismatch), `sendpulse_smtp`, `loops_transactional`: add.
- `mailchimp_transactional`, `plunk`, `azure_communication_email`: not-readable (gone).
- `scaleway_tem`: not-readable (blocked).

### sms

- `twilio_sms`, `vonage_sms` (mismatch), `telnyx_sms`, `46elks_sms`, `smsapi_sms`: have.
- `sinch_sms`, `messagebird_sms`, `clicksend_sms` (mismatch), `messagemedia_sms` (mismatch): add.
- `plivo_sms_v2`, `infobip_sms`, `telesign_messaging`: not-readable (gone).

### payments

- `stripe`, `razorpay`: have.
- `paypal_orders`, `lemon_squeezy`, `paddle`, `square_payments`, `mollie_payments`, `mercadopago_payments`, `adyen_checkout`, `checkout_com`, `polar_checkout`, `authorize_net`, `sumup_checkouts`, `klarna_sessions`, `midtrans_charge` (mismatch), `recurly_purchase` (mismatch), `xendit_invoice` (mismatch): add, but the interface needs subscription, refund and webhook parts for each provider, so they are not written in this pass.
- `cashfree_orders`, `flutterwave_payments`, `paymongo_intents`, `dlocal_payins`: not-readable (gone).
- `paystack_transaction`: not-readable (blocked).

### storage

- `cloudflare_r2`, `aws_s3`, `backblaze_b2`, `google_cloud_storage`, `supabase_storage`: have.
- `google_drive_files`, `dropbox_upload` (mismatch), `box_upload`, `cloudinary_upload`, `imagekit_upload` (mismatch), `cloudflare_images`, `pinata_files`, `transloadit_assemblies`, `bytescale_upload` (mismatch), `onedrive_put_content`, `mux_assets`, `cloudflare_stream`: no-fit. Each is an upload through the provider's own form or API, and the storage interface expects presigned addresses.
- `vercel_blob`: not-readable (gone).

### signin

- `auth0`, `github`, `gitlab`, `discord`, `twitch`, `yahoo`, `linkedin`, `dropbox`, `okta` (mismatch), `supabase`: have.
- `slack_oauth`, `spotify_oauth`, `atlassian_oauth`, `microsoft_entra`, `keycloak_token` (mismatch), `amazon_cognito` (mismatch), `workos` (mismatch): add.
- `google_identity_platform`, `firebase_auth`: no-fit. Their sign-in takes a provider token, not the redirect and profile pair of the interface.
- `clerk`, `apple_sign_in`: not-readable (gone).
- `stytch_sessions`, `facebook_login`: not-readable (login needed).

### ai_text

- `openai_responses` (openai.py exists for chat; the Responses API is not written).
- `anthropic_messages`, `gemini_generate`, `mistral_chat`, `groq_chat`, `cohere_chat`, `xai_chat` (mismatch), `together_chat`, `fireworks_chat`, `deepseek_chat`, `openrouter_chat`, `cerebras_chat`: have.
- `perplexity_chat`, `bedrock_converse`, `azure_openai_chat`: add.

### ai_media

- `openai_images`, `stability_image` (mismatch), `google_cloud_tts`, `replicate`, `elevenlabs_tts`: no-interface. There is no ai_media feature.
- `deepgram_listen_v2` and `google_cloud_speech` are speech to text: have (`transcribe/deepgram.py`, `transcribe/google.py`).

### vector

- `pinecone`, `qdrant`, `weaviate` (mismatch), `milvus_rest`, `turbopuffer_write`, `upstash_vector_upsert`: have.

### realtime

- `pusher_channels`, `ably_rest`: have.
- `pubnub_publish` (mismatch), `supabase_realtime_broadcast`: add.
- `liveblocks`: no-fit. It is presence and storage, not publish.

### push

- `onesignal`, `fcm_v1`, `expo_push`, `novu`, `pushover_messages`: have.
- `knock_trigger` (mismatch), `airship_push` (mismatch), `pusher_beams_publish`: add.

### contacts (the CRM feature)

- `hubspot_contacts`, `attio_records`, `zoho_crm_insert`: have.
- `pipedrive_persons`, `dynamics_accounts`, `intercom_contacts`: add.
- `notion_pages`: no-fit, a page is not a contact.
- `salesforce_sobjects`: not-readable (blocked).

### queue

- `aws_sqs` (mismatch), `google_pubsub`, `cloudflare_queues_push`, `azure_service_bus_send`: have.
- `upstash_qstash`, `rabbitmq_http_publish`, `confluent_kafka_rest`: add.

### search

- `elasticsearch` (mismatch), `opensearch` (mismatch), `typesense`, `meilisearch_documents`, `algolia_query`, `azure_ai_search_index` (mismatch): have.

### database (no interface)

- `turso`, `neon_projects`, `mongodb_data_api` (mismatch), `planetscale_databases`, `cloudflare_d1_query`, `snowflake_sql_api`, `bigquery_query`: no-interface.

### cache (no interface)

- `upstash_redis`, `cloudflare_kv`: no-interface.

### documents (no interface)

- `docraptor` (mismatch), `pdfmonkey` (mismatch), `pdf_co_html_to_pdf`, `google_docs_batch_update`, `azure_document_intelligence`, `carbone_render`: no-interface.
- `gotenberg`: not-readable (gone).
- `docuseal`: not-readable (blocked).

### webhooks (no interface)

- `standard_webhooks` (mismatch), `shopify_webhooks`, `stripe_webhook_endpoints`, `discord_webhook_execute`, `slack_incoming_webhook`: no-interface.
- `svix`: not-readable (gone).

## Status after this pass

- Written with a sample (fake-tested): `microsoft_graph_mail` (POST `/users/{id}/sendMail`, docs confirmed).
- Left, docs did not give what a file needs:
  - `gmail_api`: the reference page has no raw message format or example response.
  - `elastic_email`: the docs give the base URL and key header, not the send endpoint.
  - `customer_io`: docs URL returns 404.
  - `sendpulse_smtp`: auth is not on the page.
  - `sinch_sms`: the batch endpoint is marked end of sale.
  - `messagebird_sms`: no success status on the page.
  - `clicksend_sms`: docs URL returns 404.
  - `microsoft_entra`: the tenant placeholder and the userinfo endpoint are not settled by the page.
  - `spotify_oauth`, `atlassian_oauth`: OAuth2 without OIDC, so the generic OIDC helper does not fit, and the profile call is not on the page.
  - `slack_oauth`: docs URL returned an error page.
  - `perplexity_chat`: endpoint, auth and response path are confirmed; the token-limit field and stream shape are not.
  - `rabbitmq_http_publish`: publish is confirmed; the receive side the queue interface needs is not.
  - `upstash_qstash`: publish is confirmed; the response shape is not, and the receive side does not fit.
  - `pipedrive_persons`: the endpoint is confirmed; auth and `data.id` are not on the page.
  - `pubnub_publish`: docs URL redirects to a general page.
- No fit: `loops_transactional` (template send, no subject or text), `google_identity_platform`, `firebase_auth`.
- Not written, interface is too large for this pass: every payments row (subscriptions, refunds and webhooks are all part of the interface).

## Second pass (docs read, nothing added to backend)

- `intercom_contacts`: the create call is documented (`POST /contacts`, `Intercom-Version`), but the page does not say what happens to an existing email, and `save` must update by email.
- `dynamics_accounts`: `POST /api/data/v9.2/accounts` returns 204 with `OData-EntityId`; there is no update by email, so it does not fit `Contacts.save`.
- `pusher_beams_publish`: the request and `publishId` are documented, but the `apns`, `fcm` and `web` payloads are only linked to other docs.
- `supabase_realtime_broadcast`: the success status is not stated on the page.
- `confluent_kafka_rest`: the REST Proxy v2 produce call is documented, but it only sends; the queue interface needs `receive`.
- `gmail_api`: the page gives the method, URL and scopes, but no request body or example response (the `raw` encoding is not on it).
- `openai_responses`: the Responses API streams its own event format, and the writer interface needs a stream; too large for this pass.
- `messagemedia_sms`: the docs address returns 403 and the support page has no send call.
- `jenkins_build` (devops): no success status named on the page.

## Not confirmed

- Where a row is marked `mismatch`, the docs page decides the call; the file is written only when the docs match.
- The CSV's cross-list duplicates (`box_upload`, `cloudflare_stream`, `dropbox_upload`, `onedrive_put_content`, `pushover_messages`) are in the frontend or devops lists too; they are not merged here.

## Frontend platforms (browser side)

Count: 241 rows, 241 unique slugs, no duplicates.
Only captcha has an interface in `api/app/platforms/captcha/`.
Every other frontend feature has no interface there, so its rows are `no-interface`.

### captcha (12 rows)

- `have`, CSV ok: `cloudflare_turnstile` (turnstile.py), `hcaptcha` (hcaptcha.py), `recaptcha` (recaptcha.py).
- `have`, CSV mismatch: `friendly_captcha` (friendly_captcha.py).
- `have`, CSV blocked: `procaptcha` (prosopo.py, the same product).
- `mismatch`, no file: `altcha`, `cap_widget`, `friendly_challenge_github`, `arkose_labs`, `geetest`, `friendly_captcha_docs` (same product as friendly_captcha, so merged there), `mtcaptcha`.
- `yandex_smartcaptcha.py` and `prosopo.py` exist in the folder, but the CSV does not list yandex; it is not counted.

### no-interface (229 rows)

- `analytics` 20, `affiliate_or_marketing_tags` 20, `maps` 20, `video` 19, `chat_widget` 19, `cms` 18, `flags` 17, `consent` 16, `session_replay` 16, `browser_errors` 15, `images` 13, `forms` 11, `comments` 10, `site_search` 9, `scheduling` 6.
- These are browser embeds, such as a video player or a map. No backend interface can carry them, so none is written.

### Status

- The captcha folder has 6 platform files; 5 of them match CSV rows (turnstile, hcaptcha, recaptcha, friendly_captcha, prosopo), and yandex_smartcaptcha is not in the CSV.

## Payments not written in this pass (9)

Each platform needs a sample taken from its official page before a file is written.
None of these had one that could be read in full, so none is written.

- `mollie_payments`: the pages give the checkout link and the read-back address, but not the full 201 and 200 example bodies.
  Its webhook sends only a payment id, so reading the payment back with our key is the check, and that is the second common-test path still to write.
- `adyen_checkout`: the page read covered the payments call only.
  The sessions page and the webhook signing page were not read.
- `gocardless`: not in the CSV.
  The reference landing page gives only the bearer header.
  The billing request and webhook pages were not readable.
- `braintree`: not in the CSV.
  Its pages describe Drop-in and Hosted Fields, which run in the buyer's browser, with no hosted checkout redirect.
- `payu`: not in the CSV.
  The overview and REST pages give no order endpoint, auth header or notification signature.
- `flutterwave_payments`: CSV status `gone`, so the page cannot be read.
- `square_payments`: the create-payment page takes a card token for a direct payment, with no hosted checkout.
  A separate payment-links API would be needed.
- `authorize_net`: the readable page gives only the endpoints.
  The hosted payment page, the transaction-details call and webhook signing were not readable.
- `chargebee`: not in the CSV.
  The hosted pages page links to the create-checkout reference, which was not readable.
