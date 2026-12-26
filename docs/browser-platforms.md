# Browser platforms

Analytics, error reports, chat and captcha run in the visitor's browser.
Each platform is one file in `web/platforms/<feature>/`, and nothing is on until you name it.
The list of platforms, with their documentation, is in [platforms.md](platforms.md).

## Turning one on

Put these in `api/.env` and restart the API.

```
ANALYTICS_PROVIDER=umami
PUBLIC_UMAMI_HOST=http://127.0.0.1:3300
PUBLIC_UMAMI_WEBSITE_ID=your-website-id
```

The names are `ANALYTICS_PROVIDER`, `BROWSER_ERRORS_PROVIDER`, `CHAT_WIDGET_PROVIDER` and `CAPTCHA_PROVIDER`.
The value is the file name without `.ts`.
A browser downloads only the chosen files.
The web app reads the choice from `/api/config`, so changing it needs no new web build.
The security policy is kept for 30 seconds, so a change takes that long to reach it.

## Settings

Every setting that starts with `PUBLIC_` is sent to every visitor.
The API refuses to start when one of them looks like a secret.
It checks for words such as `SECRET` in the name, for documented secret key beginnings such as `sk_`, and for a password in an address.
This check cannot know every vendor's secret, so read the vendor's page before you paste a key.

| Platform | Settings |
|---|---|
| analytics/amplitude | `PUBLIC_AMPLITUDE_API_KEY` `PUBLIC_AMPLITUDE_HOST` |
| analytics/fathom | `PUBLIC_FATHOM_SITE_ID` |
| analytics/ga4 | `PUBLIC_GA4_MEASUREMENT_ID` |
| analytics/goatcounter | `PUBLIC_GOATCOUNTER_URL` |
| analytics/matomo | `PUBLIC_MATOMO_SITE_ID` `PUBLIC_MATOMO_URL` |
| analytics/mixpanel | `PUBLIC_MIXPANEL_REGION` `PUBLIC_MIXPANEL_TOKEN` |
| analytics/plausible | `PUBLIC_PLAUSIBLE_DOMAIN` `PUBLIC_PLAUSIBLE_HOST` |
| analytics/posthog | `PUBLIC_POSTHOG_HOST` `PUBLIC_POSTHOG_KEY` |
| analytics/rudderstack | `PUBLIC_RUDDERSTACK_DATA_PLANE_URL` `PUBLIC_RUDDERSTACK_WRITE_KEY` |
| analytics/segment | `PUBLIC_SEGMENT_HOST` `PUBLIC_SEGMENT_WRITE_KEY` |
| analytics/swetrix | `PUBLIC_SWETRIX_HOST` `PUBLIC_SWETRIX_PROJECT_ID` |
| analytics/umami | `PUBLIC_UMAMI_HOST` `PUBLIC_UMAMI_WEBSITE_ID` |
| analytics/woopra | `PUBLIC_WOOPRA_PROJECT` |
| browser_errors/airbrake | `PUBLIC_AIRBRAKE_PROJECT_ID` `PUBLIC_AIRBRAKE_PROJECT_KEY` |
| browser_errors/appsignal | `PUBLIC_APPSIGNAL_FRONTEND_KEY` |
| browser_errors/elastic_apm | `PUBLIC_ELASTIC_APM_SERVICE` `PUBLIC_ELASTIC_APM_URL` |
| browser_errors/exceptionless | `PUBLIC_EXCEPTIONLESS_CLIENT_TOKEN` `PUBLIC_EXCEPTIONLESS_HOST` |
| browser_errors/honeybadger | `PUBLIC_HONEYBADGER_API_KEY` |
| browser_errors/loggly | `PUBLIC_LOGGLY_CUSTOMER_TOKEN` |
| browser_errors/posthog | `PUBLIC_POSTHOG_HOST` `PUBLIC_POSTHOG_KEY` |
| browser_errors/raygun | `PUBLIC_RAYGUN_API_KEY` |
| browser_errors/rollbar | `PUBLIC_ROLLBAR_CLIENT_TOKEN` |
| browser_errors/sentry | `PUBLIC_SENTRY_DSN` |
| captcha/friendly_captcha | `PUBLIC_FRIENDLY_CAPTCHA_SITE_KEY` |
| captcha/hcaptcha | `PUBLIC_HCAPTCHA_SITE_KEY` |
| captcha/prosopo | `PUBLIC_PROSOPO_SITE_KEY` |
| captcha/recaptcha | `PUBLIC_RECAPTCHA_SITE_KEY` |
| captcha/turnstile | `PUBLIC_TURNSTILE_SITE_KEY` |
| captcha/yandex_smartcaptcha | `PUBLIC_YANDEX_SMARTCAPTCHA_SITE_KEY` |
| chat_widget/chatra | `PUBLIC_CHATRA_ID` |
| chat_widget/chatwoot | `PUBLIC_CHATWOOT_URL` `PUBLIC_CHATWOOT_WEBSITE_TOKEN` |
| chat_widget/crisp | `PUBLIC_CRISP_WEBSITE_ID` |
| chat_widget/freshchat | `PUBLIC_FRESHCHAT_TOKEN` |
| chat_widget/intercom | `PUBLIC_INTERCOM_APP_ID` |
| chat_widget/jivochat | `PUBLIC_JIVOCHAT_WIDGET_ID` |
| chat_widget/livechat | `PUBLIC_LIVECHAT_LICENSE` |
| chat_widget/olark | `PUBLIC_OLARK_SITE_ID` |
| chat_widget/tawk | `PUBLIC_TAWK_PROPERTY_ID` `PUBLIC_TAWK_WIDGET_ID` |
| chat_widget/zendesk | `PUBLIC_ZENDESK_WIDGET_KEY` |

A captcha also needs its secret for the server check.
The secrets are `TURNSTILE_SECRET_KEY`, `HCAPTCHA_SECRET_KEY`, `RECAPTCHA_SECRET_KEY`, `FRIENDLY_CAPTCHA_API_KEY`, `PROSOPO_SECRET_KEY` and `YANDEX_SMARTCAPTCHA_SERVER_KEY`.

## Consent

Analytics and error reports are "statistics", and chat is "help chat".
"Marketing" is offered so that a later platform has a place; nothing uses it now.
Before a yes, no optional platform's file is loaded and no request goes to it.
Errors that happen before a yes are dropped, not saved for later.
"Allow all" and "Refuse all" are one click each, and `/privacy` changes the choice.
Global Privacy Control counts as a no, so no banner is shown and the boxes are off.
The choice is kept in the browser's local storage under `consent`.
Choosing a different platform asks again.

Taking a yes back stops the platform, removes the cookies and storage its file knows about, and reloads the page.
Only names that the file lists are removed, and several chat vendors do not document theirs.
A vendor's cookie on the vendor's own domain cannot be removed by our page.

With no optional platform there is no banner and no footer link.

## Captcha

The captcha is "needed", so it loads on the sign up form without consent.
It is the one outside request made before a choice.
The server checks the token before it stores anything.

| What happens | Sign up answers |
|---|---|
| No token | 400, "Complete the captcha and try again." |
| The service says no | 400, "The captcha was not accepted. Try again." |
| The service fails, times out or rejects our secret | 503, "The captcha check is unavailable. Try again later." |

A failing captcha service therefore stops new accounts until it recovers or you remove `CAPTCHA_PROVIDER`.
Signing in through Google and the other providers asks for no captcha.
Log in and password reset ask for none either.

## Security policy

`web/proxy.ts` sends a Content-Security-Policy with every page, built in `web/lib/policy.ts`.
It allows our own site, the sites each chosen platform declares, the upload address of the storage and the address of live updates.
Everything else is refused.
If the API cannot be reached, only our own site is allowed.

Scripts written inside the page are allowed (`'unsafe-inline'`), because Next.js writes some.
A nonce would stop injected inline scripts, but every page would have to be rendered on each request.
So the policy stops a script from an undeclared site, and does not stop injected inline code.

## Our own analytics and error collector

`deploy/analytics/` runs Umami and GlitchTip on this machine.

```
cd deploy/analytics
cp .env.example .env   # fill each value with: openssl rand -hex 32
docker compose up -d
```

Umami is at `http://127.0.0.1:3300`.
Log in as `admin` with the password `umami`, change it, then add a website and copy its id.

GlitchTip is at `http://127.0.0.1:8400`.
Create the first user with `docker compose exec glitchtip ./manage.py createsuperuser`, then add a project and copy its DSN.
Set `BROWSER_ERRORS_PROVIDER=sentry` and put the DSN in `PUBLIC_SENTRY_DSN`.

One test run on 2026-12-26 used about 395 MB for GlitchTip with its database, and about 245 MB for Umami with its database.
Both listen on this machine only, so put a web server with HTTPS in front before visitors can reach them.

## What has been tried

"live" in [platforms.md](platforms.md) means a real service took a request.
Umami and the Sentry protocol, against GlitchTip, are live.
Sentry's own service was not called.
Every other browser platform is "fake": it sends what the vendor documents, and no vendor was called.
So whether each vendor accepts calls from a browser, and whether its listed sites are complete, is still to be checked with a real account.

## Adding a platform

Copy a file in the same folder, for example `web/platforms/analytics/umami.ts`.
Keep `PLATFORM` written exactly as it is there, because the list is read from it.
Add a sample in `web/tests/platforms/samples/<feature>/<name>.json` with the documented request or script and its address.
Run `uv run python -m scripts.list_platforms` in `api/`.
A captcha also needs a file of the same name in `api/app/platforms/captcha/`.
