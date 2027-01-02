# Cloudflare

Cloudflare gives this machine public addresses without an open port on the router, and it caches and stores files.
Nothing here has been set up: these are the steps, and what is not confirmed.

## Tunnel

- In Cloudflare Zero Trust, under Networks, Tunnels, create a tunnel and choose Cloudflared.
- Copy its token into `deploy/cloudflare/.env`, from `env.example` there.
- Start it with `docker compose -f deploy/cloudflare/compose.yaml up -d`.
- Add a public hostname for each address, and point it at the local address of this machine:

| Hostname | Service | When |
| --- | --- | --- |
| `api.<your domain>` | `http://127.0.0.1:<API_PORT>` | always, so Vercel and the apps can reach the API |
| `app.<your domain>` | `http://127.0.0.1:<WEB_PORT>` | only when the web app runs here, not on Vercel |
| `files.<your domain>` | `http://127.0.0.1:9000` | only when files must be opened from outside, through RustFS |

- The tunnel's metrics listen on `127.0.0.1:20241`, and nothing else is published.

## Cache

- Add a cache rule for `api.<your domain>`: bypass the cache for every path.
  An answer of the API is for one user, and must not be shared.
- When the web app runs here, cache `/_next/static/*` for a long time, since its file names change with each build.
  Bypass the cache for `/api/*` on the web hostname.
- Purging: with `CDN_PROVIDER=cloudflare`, set `CLOUDFLARE_CACHE_TOKEN` and `CLOUDFLARE_CACHE_ZONE`.
  The token is a Cloudflare API token with the right to purge that zone only.

## DNS

- With `DNS_PROVIDER=cloudflare`, set `CLOUDFLARE_DNS_TOKEN` and `CLOUDFLARE_ZONE_ID`.
- `python -m app.dns` reads the records first and changes them only after the owner confirms, see [docs/operations.md](../operations.md).

## R2 for files

- Create a bucket in R2, and an API token with read and write to that bucket only.
- Set `STORAGE_PROVIDER=r2`, `R2_ACCOUNT_ID`, `S3_BUCKET`, `S3_ACCESS_KEY_ID` and `S3_SECRET_ACCESS_KEY`.
- The R2 adapter in `api/app/platforms/storage/r2.py` always uses the region `auto`.
- Use RustFS (`deploy/storage/`) instead when the files must stay on this machine, and R2 when they must be reachable from anywhere.

## Not confirmed

- The `cloudflare/cloudflared` image is not pinned to a digest here, so pin it before the first real use.
- Whether a remotely managed tunnel with a token takes its routes from the dashboard alone was not checked against the current Cloudflare documents.
- The R2 adapter has only been tested with a fake server.
- Cloudflare's free plan limits on cache rules and tunnels were not checked.
