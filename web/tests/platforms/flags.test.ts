/** The common test of the feature flag platforms. */
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Flags } from "@/platforms/flags";
import { allowed, arrive, checkPlatform, namesIn, vendor, type Common } from "./vendor";

type Sample = Common & {
  flag: string;
  fallback: boolean | string | number;
  value: unknown;
  /** A platform that asks over HTTP. */
  request?: { url: string; method: string; headers: Record<string, string>; body?: unknown };
  response?: unknown;
  /** A platform that uses the vendor's library. */
  scripts?: Record<string, string>[];
  globals?: string[];
  returns?: Record<string, unknown>;
  calls?: unknown[][];
  window?: Record<string, unknown>;
  /** The queue in which GrowthBook's script looks for work, which it runs with its own object. */
  queue?: string;
  stored?: string;
};

const sdk = vi.hoisted(() => ({ createClient: (...args: unknown[]) => args as unknown }));
vi.mock("@launchdarkly/js-client-sdk", () => ({ createClient: (...args: unknown[]) => sdk.createClient(...args) }));

const samples = import.meta.glob<Sample>("./samples/flags/*.json", { eager: true, import: "default" });
const page = window as unknown as Record<string, unknown>;
const added: string[] = [];

beforeEach(() => vi.resetModules());

afterEach(() => {
  document.head.innerHTML = "";
  localStorage.clear();
  for (const name of added.splice(0)) delete page[name];
});

test.each(namesIn("flags", samples))("%s refuses to start without its settings", async (name, sample) => {
  const file = await checkPlatform("flags", name, sample);
  expect(() => file.connect({})).toThrow(/Set PUBLIC_/);
});

test.each(namesIn("flags", samples))("%s asks as documented and gives the flag's value", async (name, sample) => {
  const file = await checkPlatform("flags", name, sample);
  const library = vendor(sample.returns);
  sdk.createClient = library.fake("createClient") as typeof sdk.createClient;
  for (const global of sample.globals ?? []) {
    added.push(global);
    page[global] = library.fake(global);
  }
  added.push("growthbook_config", "growthbook_queue");
  const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify(sample.response ?? null)));
  vi.stubGlobal("fetch", fetch);
  const platform = file.connect(sample.settings) as unknown as Flags;
  const asked = platform.value(sample.flag, "visitor-1", sample.fallback);
  await arrive();
  if (sample.queue) (page[sample.queue] as ((book: unknown) => void)[])[0](library.fake("book"));
  await expect(asked).resolves.toEqual(sample.value);
  if (sample.request) {
    const [url, init] = fetch.mock.calls[0];
    expect({ url, method: init.method, headers: init.headers, ...(init.body && { body: JSON.parse(init.body) }) }).toEqual(sample.request);
    expect(init.credentials).toBe("omit");
    expect(allowed(url, sample.sites.connect)).toBe(true);
  } else expect(fetch).not.toHaveBeenCalled();
  const scripts = [...document.querySelectorAll("script")];
  expect(scripts.map((script) => Object.fromEntries([...script.attributes].map((a) => [a.name, a.value])))).toEqual(sample.scripts ?? []);
  for (const script of scripts) expect(allowed(script.src, sample.sites.script)).toBe(true);
  expect(library.calls).toEqual(sample.calls ?? []);
  for (const [key, value] of Object.entries(sample.window ?? {})) expect(page[key]).toMatchObject(value as object);
  if (sample.stored) localStorage.setItem(sample.stored, "x");
  platform.stop();
  if (sample.stored) expect(localStorage.getItem(sample.stored)).toBeNull();
});

test.each(["flipt", "unleash", "flagsmith"])("%s throws when the vendor refuses, so that the default stands", async (name) => {
  const sample = samples[`./samples/flags/${name}.json`];
  const file = await checkPlatform("flags", `flags/${name}`, sample);
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("", { status: 401 })));
  await expect((file.connect(sample.settings) as unknown as Flags).value("x", "v", false)).rejects.toThrow("401");
});

test("flags that are not listed have no value", async () => {
  const { load } = await import("@/platforms/platform");
  const started = async (name: string) => (await load("flags", name)) as unknown as { connect(settings: object): Flags };
  const answers: Record<string, object> = {
    unleash: { toggles: [{ name: "colour", enabled: true, variant: { name: "v", enabled: true, payload: { type: "string", value: "7" } } }] },
    flagsmith: { flags: [{ feature: { name: "colour" }, enabled: false, feature_state_value: "red" }] },
  };
  for (const name of ["unleash", "flagsmith"]) {
    vi.stubGlobal("fetch", vi.fn().mockImplementation(async () => new Response(JSON.stringify(answers[name]))));
    const platform = (await started(name)).connect(samples[`./samples/flags/${name}.json`].settings);
    await expect(platform.value("missing", "v", false)).resolves.toBeUndefined();
    // Unleash gives the variant's text or number, Flagsmith no value while the flag is off.
    await expect(platform.value("colour", "v", "blue")).resolves.toBe(name === "unleash" ? "7" : undefined);
    await expect(platform.value("colour", "v", 1)).resolves.toBe(name === "unleash" ? 7 : undefined);
  }
  vi.stubGlobal("fetch", vi.fn().mockImplementation(async () => new Response(JSON.stringify({ flags: [{ feature: { name: "on" }, enabled: false, feature_state_value: null }] }))));
  const on = (await started("flagsmith")).connect(samples["./samples/flags/flagsmith.json"].settings);
  await expect(on.value("on", "v", true)).resolves.toBe(false);
  const own = (await started("own")).connect({ PUBLIC_FLAGS: "{}" });
  await expect(own.value("constructor", "v", false)).resolves.toBeUndefined();
});

test.each([
  ["flipt", { PUBLIC_FLIPT_NAMESPACE: "shop" }, '"namespaceKey":"shop"'],
  ["flagsmith", { PUBLIC_FLAGSMITH_URL: "https://flags.example.com" }, "https://flags.example.com/api/v1/identities/"],
])("%s uses its optional setting %o", async (name, extra, part) => {
  const sample = samples[`./samples/flags/${name}.json`];
  const { load } = await import("@/platforms/platform");
  const file = (await load("flags", name)) as unknown as { connect(settings: object): Flags };
  const fetch = vi.fn().mockImplementation(async () => new Response(JSON.stringify(sample.response)));
  vi.stubGlobal("fetch", fetch);
  await file.connect({ ...sample.settings, ...extra }).value(sample.flag, "v", sample.fallback);
  expect(fetch.mock.calls[0][0] + fetch.mock.calls[0][1].body).toContain(part);
});

test("GrowthBook can be pointed at another host", async () => {
  const { load } = await import("@/platforms/platform");
  const growthbook = await load("flags", "growthbook");
  expect(growthbook.sites({ PUBLIC_GROWTHBOOK_API_HOST: "https://features.example.com" }).connect).toEqual(["https://features.example.com"]);
});
