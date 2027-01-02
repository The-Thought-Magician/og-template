# Vercel

The web part can run on Vercel, and the API stays on this machine behind the tunnel in [cloudflare.md](cloudflare.md).
Nothing is deployed from here: this page says how, and what is not confirmed.

## Set up the project

- Import the repository in Vercel, and set the Root Directory to `web`.
- `web/vercel.json` sets the framework, the install command (`pnpm install --frozen-lockfile`), the build command and three security headers.
- Set `API_URL` to the public address of the API, for example `https://api.example.com`.
  It must not be `127.0.0.1`: Vercel's servers cannot reach this machine's loopback.
- Set the browser settings with their `PUBLIC_` names, as `app/` reads them from `/api/config`.
- Set the keys of a content system or other server-only setting in Vercel's environment, never with a `PUBLIC_` name.

## How a request goes

- The browser calls `/api/...` on the Vercel address.
- `web/next.config.ts` rewrites it to `API_URL`, so the browser never sees the API address and has no CORS to manage.
- The proxy waits up to 300 seconds, which is the setting `proxyTimeout` in `next.config.ts`.
- The proxy accepts request bodies up to 21 MB, which is the setting `proxyClientMaxBodySize`.

## Not confirmed

- Vercel's function limits on request body size and duration depend on the plan.
  An upload above the lower of those limits may fail before it reaches the API, and this was not checked for rewrites.
- `vercel.json` headers: the values were written from the usual defaults and were not tested on a live deployment.
- Preview deployments use the same `API_URL`, so a preview calls the production API unless you set a different value for preview.
  Decide that before the first preview.
