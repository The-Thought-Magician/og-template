import { NextRequest } from "next/server";
// @vitest-environment node
import { afterEach, expect, test, vi } from "vitest";

const none = { platforms: {}, settings: {}, connect_sites: [] };
const directives = (value: string) => Object.fromEntries(value.split("; ").map((part) => [part.split(" ")[0], part.split(" ").slice(1)]));

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllEnvs();
  vi.resetModules();
});

async function policy(config: object, development = false) {
  const { policy } = await import("@/lib/policy");
  return directives(await policy({ ...none, ...config }, development));
}

test("with nothing chosen only our own site can be used", async () => {
  expect(await policy({})).toEqual({
    "default-src": ["'self'"],
    "script-src": ["'self'", "'unsafe-inline'"],
    "style-src": ["'self'", "'unsafe-inline'"],
    "img-src": ["'self'", "data:", "blob:"],
    "font-src": ["'self'", "data:"],
    "connect-src": ["'self'"],
    "frame-src": ["'self'"],
    "worker-src": ["'self'"],
    "media-src": ["'self'"],
    "object-src": ["'none'"],
    "base-uri": ["'self'"],
    "form-action": ["'self'"],
    "frame-ancestors": ["'none'"],
  });
});

test("development may use eval", async () => {
  expect((await policy({}, true))["script-src"]).toContain("'unsafe-eval'");
});

test("adds the chosen platforms' sites and the storage", async () => {
  const found = await policy({
    platforms: { analytics: "posthog", browser_errors: "posthog", captcha: "turnstile" },
    settings: { PUBLIC_POSTHOG_KEY: "phc_test-key", PUBLIC_TURNSTILE_SITE_KEY: "test-sitekey" },
    connect_sites: ["http://127.0.0.1:9000", "wss://live.example.com"],
  });
  expect(found["connect-src"]).toEqual(["'self'", "https://us.i.posthog.com", "http://127.0.0.1:9000", "wss://live.example.com"]);
  expect(found["script-src"]).toEqual(["'self'", "'unsafe-inline'", "https://challenges.cloudflare.com"]);
  expect(found["frame-src"]).toEqual(["'self'", "https://challenges.cloudflare.com"]);
});

test("leaves out an unknown platform and says so", async () => {
  const error = vi.spyOn(console, "error").mockImplementation(() => {});
  const found = await policy({ platforms: { analytics: "nobody" } });
  expect(found["connect-src"]).toEqual(["'self'"]);
  expect(error).toHaveBeenCalledOnce();
});

test.each(["https://x.test; script-src *", "javascript:alert(1)", "*"])("refuses the source %j", async (site) => {
  vi.spyOn(console, "error").mockImplementation(() => {});
  expect((await policy({ connect_sites: [site] }))["connect-src"]).toEqual(["'self'"]);
});

async function visit(path: string) {
  const { proxy } = await import("@/proxy");
  return proxy(new NextRequest(`http://app.test${path}`));
}

async function answer() {
  return directives((await visit("/")).headers.get("content-security-policy")!);
}

const chosen = { ...none, platforms: { analytics: "plausible" }, settings: { PUBLIC_PLAUSIBLE_DOMAIN: "app.test" } };

test("the proxy sets the policy from the API's config and keeps it for a while", async () => {
  vi.useFakeTimers();
  vi.stubEnv("API_URL", "http://api.test");
  const fetch = vi.fn(async () => Response.json(chosen));
  vi.stubGlobal("fetch", fetch);
  expect((await answer())["connect-src"]).toEqual(["'self'", "https://plausible.io"]);
  await answer();
  expect(fetch).toHaveBeenCalledOnce();
  expect(fetch).toHaveBeenCalledWith("http://api.test/api/config", expect.anything());
  vi.advanceTimersByTime(31_000);
  await answer();
  expect(fetch).toHaveBeenCalledTimes(2);
});

test.each([
  ["down", async () => Promise.reject(new TypeError("refused"))],
  ["failing", async () => new Response("no", { status: 500 })],
])("while the API is %s only our own site can be used, and it is asked again", async (_, reply) => {
  const fetch = vi.fn(reply);
  vi.stubGlobal("fetch", fetch);
  expect((await answer())["connect-src"]).toEqual(["'self'"]);
  await answer();
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(fetch).toHaveBeenCalledWith("http://127.0.0.1:8000/api/config", expect.anything());
});

test("the blog is not found while no content system is chosen", async () => {
  vi.stubGlobal("fetch", async () => Response.json(chosen));
  for (const path of ["/blog", "/blog/hello"]) {
    const response = await visit(path);
    expect(response.headers.get("x-middleware-rewrite")).toBe("http://app.test/blog-is-off");
    expect(response.headers.get("content-security-policy")).toContain("plausible.io");
  }
  expect((await visit("/blogging")).headers.get("x-middleware-rewrite")).toBeNull();
});

test("the blog is served while a content system is chosen", async () => {
  vi.stubGlobal("fetch", async () => Response.json({ ...chosen, platforms: { content: "own" } }));
  expect((await visit("/blog")).headers.get("x-middleware-rewrite")).toBeNull();
});

test("a blog post that is not there is answered 404 here, and one that is there is served", async () => {
  vi.stubGlobal("fetch", async () => Response.json({ ...chosen, platforms: { content: "own" } }));
  expect((await visit("/blog/hello")).headers.get("x-middleware-rewrite")).toBeNull();
  expect((await visit("/blog/missing")).headers.get("x-middleware-rewrite")).toBe("http://app.test/blog-is-off");
  expect((await visit("/blog/%E0%A4%A")).headers.get("x-middleware-rewrite")).toBe("http://app.test/blog-is-off");
});

test("while the API is down a blog post is not judged here, so its page answers the error", async () => {
  vi.stubGlobal("fetch", async () => Promise.reject(new TypeError("refused")));
  expect((await visit("/blog/hello")).headers.get("x-middleware-rewrite")).toBeNull();
});

test("the team pages are not found while teams are off", async () => {
  vi.stubGlobal("fetch", async () => Response.json(chosen));
  for (const path of ["/teams", "/teams/i1", "/invite"]) {
    expect((await visit(path)).headers.get("x-middleware-rewrite")).toBe("http://app.test/blog-is-off");
  }
  expect((await visit("/invited")).headers.get("x-middleware-rewrite")).toBeNull();
});

test.each([
  ["on", () => Response.json({ ...chosen, teams: true })],
  ["unknown", () => new Response(null, { status: 500 })],
])("the team pages are served while teams are %s", async (_, answer) => {
  vi.stubGlobal("fetch", async () => answer());
  for (const path of ["/teams", "/invite"]) expect((await visit(path)).headers.get("x-middleware-rewrite")).toBeNull();
});

const FORM = "6f1c2f5e-3c1b-4a55-9a44-0d8f0c6c1f10";

test.each([
  ["the listed sites", () => new Response("frame-ancestors https://a.example https://b.example:8443"), ["https://a.example", "https://b.example:8443"]],
  ["nobody when no site is listed", () => new Response("frame-ancestors 'none'"), ["'none'"]],
  ["nobody when the form is not there", () => new Response("no", { status: 404 }), ["'none'"]],
  ["nobody when the answer is not a list of https sites", () => new Response("frame-ancestors *; script-src *"), ["'none'"]],
  ["nobody when the API is down", () => Promise.reject(new TypeError("refused")), ["'none'"]],
])("an embedded form may be framed by %s", async (_, answer, sites) => {
  const fetch = vi.fn(async (url: string) => (url.endsWith("/frame") ? answer() : Response.json(chosen)));
  vi.stubGlobal("fetch", fetch);
  const sent = directives((await visit(`/form/embed/${FORM}`)).headers.get("content-security-policy")!);
  expect(sent["frame-ancestors"]).toEqual(sites);
  expect(fetch).toHaveBeenCalledWith(`http://127.0.0.1:8000/api/forms/${FORM}/frame`, expect.anything());
});

test.each(["/form", "/form/embed/nothing", `/form/embed/${FORM}/more`, `/tables/${FORM}`])("nobody may frame %s", async (path) => {
  const fetch = vi.fn(async () => Response.json(chosen));
  vi.stubGlobal("fetch", fetch);
  const sent = directives((await visit(path)).headers.get("content-security-policy")!);
  expect(sent["frame-ancestors"]).toEqual(["'none'"]);
  expect(fetch).toHaveBeenCalledOnce();
});

test("the proxy leaves the API and built files alone", async () => {
  const { config } = await import("@/proxy");
  const matcher = new RegExp(`^${config.matcher[0]}$`);
  expect(["/", "/signup", "/insights/1"].every((path) => matcher.test(path))).toBe(true);
  expect(["/api/config", "/_next/static/a.js", "/_next/image", "/favicon.ico"].some((path) => matcher.test(path))).toBe(false);
});
