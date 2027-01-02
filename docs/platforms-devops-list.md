# Devops platforms: the list without duplicates

Count: 193 rows.
Rule: one platform per vendor product.
Extra rows of the same product are operations, not new platforms.

Status keys:

- `have` means a file already exists in `api/app/platforms/<feature>/`.
- `written` means the file was written in this pass, with its sample, and is tested with a fake only.
- `add` means the feature interface exists but the docs page was not read in this pass, so no file yet.
- `no-fit` means the interface cannot carry the call, so it is not written.
- `no-interface` means the feature has no interface in `api/app/platforms/`.
- `not-readable` means the docs page is gone, blocked, 404, or needs login, or the page lacks what a file needs.
- `mismatch` means the CSV row and the docs disagree; the docs page decides the call.

## Written in this pass (5)

- `datadog_metrics` to `metrics/datadog.py`: `POST /api/v2/series`, 202 (docs confirmed).
- `new_relic_metrics` to `metrics/newrelic.py`: `POST /metric/v1`, 202 (docs confirmed for count; gauge type not on the page).
- `graylog_gelf` to `logs/graylog.py`: `POST /gelf`, 202 (page has no version or level field).
- `aws_codepipeline_start` to `pipelines/codepipeline.py`: `StartPipelineExecution` and `GetPipelineExecution` (docs confirmed).
- `akamai_purge` to `cdn/akamai.py`: `POST /ccu/v3/invalidate/url/{network}` with EdgeGrid signing in `app/platforms/edgegrid.py`, 201 (docs confirmed).

## Rows merged into another row

- `aws_codebuild_start` into `codebuild` (pipelines).
- `honeycomb_events` into `honeycomb` (logs).
- `mailgun_messages` into `mailgun` (email).
- `sendgrid_mail` into `sendgrid` (email).
- `resend_emails` into `resend` (email).
- `pushover_messages` into `pushover` (alerts).
- `slack_webhook` into `slack` (alerts).
- `discord_webhook` into `discord` (alerts).
- `mattermost_webhook` into `mattermost` (alerts).
- `zulip_messages` into `zulip` (alerts).
- `telegram_bot` into `telegram` (alerts).
- `pagerduty_events` into `pagerduty` (alerts).
- `pushbullet_pushes` into `pushbullet` (alerts).
- `ntfy_publish` into `ntfy` (alerts).
- `opsgenie_alerts` into `opsgenie` (alerts).
- `gcs_objects_insert` into `gcs` (storage).
- `backblaze_b2_upload` into `b2` (storage).
- `azure_blob_put` into `azure_blob` (storage).
- `fastly_purge` into `fastly` (cdn).
- `google_cloud_cdn_invalidate` into `google_cdn` (cdn).

## Platforms that have a file (have)

- Deploys: `vercel_deployments` (vercel), `render`, `fly_machines` (fly), `railway`, `heroku_builds` (heroku), `cloud_run`, `koyeb_services` (koyeb, mismatch), `azure_container_apps` (container_apps, gone).
- Pipelines: `github_actions_dispatch` (github_actions), `gitlab_pipelines` (gitlab_ci), `azure_pipelines_runs` (azure_pipelines), `cloud_build`, `buildkite_builds` (buildkite), `circleci_pipeline` (circleci), `appveyor_builds` (appveyor, mismatch), `buddy_executions` (buddy), `bitbucket_pipelines` (in pipelines folder).
- Logs: `datadog_logs` (datadog), `loki_push` (loki), `otlp_logs` (otlp), `honeycomb_events`, `axiom_ingest` (axiom), `new_relic_logs` (newrelic), `google_cloud_logging`, `elastic_bulk` (elasticsearch), `opensearch_bulk` (opensearch), `azure_monitor_logs` (azure_monitor), `splunk_hec` (splunk, mismatch), `seq_events` (seq, mismatch), `better_stack_logs` (betterstack, gone).
- Metrics: `google_cloud_monitoring` (google_monitoring), `influxdb_v2_write` (influxdb, mismatch), `splunk_observability` (splunk_observability), `prometheus_pushgateway` (pushgateway), `openobserve` (openobserve, in metrics folder).
- Alerts: `pagerduty_events`, `slack_webhook`, `telegram_bot`, `discord_webhook`, `pushover_messages`, `gotify_message` (gone), `mattermost_webhook`, `zulip_messages`, `pushbullet_pushes`, `ntfy_publish`, `opsgenie_alerts`.
- Email through alerts: `resend_emails`, `sendgrid_mail`, `mailgun_messages`.
- DNS: `cloudflare_dns`, `route53_change`, `google_cloud_dns` (google_dns), `azure_dns`, `digitalocean_dns`, `porkbun_dns` (porkbun, mismatch), `gandi_livedns` (gandi), `dnsimple_records` (dnsimple).
- CDN: `cloudflare_cache_purge` (cloudflare), `cloudfront_invalidation` (cloudfront), `fastly_purge` (fastly, gone).
- Secrets: `infisical_secrets`, `hashicorp_vault_kv` (vault), `aws_secrets_manager` (aws_secrets), `aws_ssm_parameter` (aws_ssm), `doppler_secrets` (doppler), `google_secret_manager` (google_secrets), `azure_key_vault`.
- Registries: `docker_hub`, `amazon_ecr` (ecr), `google_artifact_registry` (artifact_registry), `digitalocean_registry` (digitalocean), `jfrog_artifactory_deploy` (artifactory).
- Repositories (latest commit only): `bitbucket_repos` (bitbucket), `azure_devops_repos` (azure_repos), `aws_codecommit_repo` (codecommit), `forgejo_repos` (forgejo, mismatch), `gitea_repos` (gitea, mismatch), `gerrit_projects` (gerrit).
- Uptime: `uptimerobot`, `checkly_checks` (checkly, gone), `oh_dear_sites` (ohdear), `statuscake_tests` (statuscake, mismatch), `updown_checks` (updown), `hyperping_api_v2` (hyperping), `digitalocean` (uptime).
- Storage through backups: `gcs_objects_insert`, `backblaze_b2_upload`, `azure_blob_put`.

## Platforms to add (feature interface exists, docs not read in this pass)

- `digitalocean_apps` (deploys): the deploy call needs an app spec; its docs were not read.
- `jenkins_build` (pipelines): two-step queue and build reads; docs not read.
- `gocd_schedule` (pipelines): the run id is not returned by the schedule call; docs not read.
- `twilio_messages` (alerts): the docs page confirms the request, but not the success status.

## Not written: the docs do not give what a file needs

- `dynatrace_metrics` (metrics): the ingest page gives the scope, not the header form or the content type.
- `linode_dns_records` (dns, mismatch): the Linode docs page gives no literal `Authorization` header line.
- `travis_requests` (pipelines): the v3 docs address returned 404.
- `deadmans_snitch` (uptime): the docs host does not resolve.
- `site24x7_monitors` (uptime): the docs page returned 404.
- `quay_repository` (registries, mismatch): the docs page lists no endpoints.
- `cloudflare_secrets_store` (secrets): the API never returns a secret's value, so `read` cannot be written; `no-fit`.
- `icinga_check_result` (uptime): a push of a check result, with no create or list; `no-fit`.
- `github_actions_secrets` (secrets): needs sealed-box encryption that the app has no helper for; `no-fit`.
- `netlify_sites`, `cloudflare_workers`, `amplify_deployments`, `firebase_hosting`, `cloudflare_pages`, `app_engine_versions` (deploys): they need an upload of the build or a site or spec, not a commit or image; `no-fit`.
- `github_repos`, `gitlab_projects`, `gitee_repos` (repositories): create calls; the repositories interface reads a latest commit only; `no-fit`.
- `confluent_rest_produce` (logs): a queue publish, not a log line; `no-fit`.
- `grafana_mimir`, `prometheus_remote_write_spec`, `thanos_receive`, `cortex_push` (metrics): protobuf with snappy; `no-fit`.

## No interface in `api/app/platforms/` (no-interface)

- `statuspage_incidents`, `cachet_incidents`, `instatus_api_ref`, `statusio_incidents`, `openstatus_pages`, `statuspal_api` (status_page).
- `aws_cost_explorer`, `gcp_billing_info`, `gcp_billing_budgets`, `azure_cost_query`, `cloudzero_costs`, `aws_budgets`, `vantage_costs` (mismatch), `infracost_api` (gone), `digitalocean_balance` (gone) (cost).
- `aws_backup_jobs`, `google_drive_upload`, `box_upload`, `onedrive_put_content`, `dropbox_upload` (mismatch) (backups).
- `sentry_envelope`, `google_error_reporting`, `honeybadger_api`, `appsignal_api`, `airbrake_notices` (gone), `rollbar_item` (gone), `bugsnag_notify` (blocked), `glitchtip_envelope`, `bugsink_envelope`, `exceptionless_events`, `raygun_entries`, `azure_app_insights_track` (error_tracking; mismatch or gone or blocked where marked).
- `digitalocean_droplets`, `upcloud_servers`, `civo_instances`, `ionos_cloud_servers`, `vultr_instances` (blocked), `hetzner_servers` (mismatch), `scaleway_containers` (blocked), `azure_container_registry` (gone), `azure_container_apps` (gone), `northflank_deployments` (mismatch) (compute; no interface).
- `grafana_annotations`, `zabbix_api` (monitoring).
- `onesignal_notifications` (mismatch) is in the push feature, not devops.
- `betterstack_monitors`, `healthchecks_io`, `cronitor_monitors`, `pingdom_checks`, `hetrix_monitors` (mismatch) (uptime; no file yet).
- `codemagic_builds`, `bitrise_builds`, `bamboo_queue`, `semaphore_workflows`, `codefresh_builds`, `teamcity_build_queue`, `drone_builds`, `octopus_releases`, `woodpecker_pipelines`, `concourse_builds` (ci; mismatch, gone, or blocked).
- `sumo_logic_http`, `dynatrace_logs`, `openobserve_logs`, `sematext_logs`, `mezmo_ingest`, `coralogix_singles` (logs; gone).
- `zipkin_spans`, `librato_metrics` (monitoring; mismatch).
- `linode_dns_records`, `ns1_records` (dns; mismatch; no file).
- `azure_cdn_purge` (cdn; no file).

## Status after this pass

- Written: 5 (listed above), each tested with a fake only.
- Rough count: about 81 devops platforms have a file, so the target of over 100 is not met.
- Not written after reading the docs: `jenkins_build` (the docs name no success status for the build call, and the queue read is not on the page); `digitalocean_apps` (a deploy there takes no commit, which the `Deployer` interface needs).
- The count was not done row by row; the `add` rows need docs reads before they can be written.

## Not confirmed

- Akamai purge: the page does not give the most objects one purge may hold, so the file sends the whole list in one request.
- Akamai purge: the page does not say whether the signed path includes the query; the file signs the path with its query.
- Akamai purge: the page does not give the largest body that EdgeGrid hashes; the file hashes the whole body.
- The gauge metric type in the New Relic Metric API: the fetched page described `count` and `summary` only, so `gauge` is not confirmed.
- The GELF HTTP input's `version` and `level` fields: the page does not list them, so the file sends `short_message`, `host`, `facility` and `_` fields only.
- Twilio's success status code: the message-resource page did not state it.
