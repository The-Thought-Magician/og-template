/** The common test every browser platform passes. Each one has a sample in samples/<feature>/. */
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Report } from "@/platforms/browser_errors";
import type { Feature, Sites } from "@/platforms/platform";

type Request = { method: string; url: string; headers: Record<string, string>; body?: unknown };
type Sample = {
  docs: string;
  settings: Record<string, string>;
  sites: Sites;
  requests?: Record<string, Request>;
  script?: string;
  attributes?: Record<string, string>;
  globals?: Record<string, "function" | "array" | string[]>;
  calls?: Record<string, unknown[][]>;
  /** Values the documented snippet leaves on window for the script to read. */
  window?: Record<string, unknown>;
};

const UUID = "11111111-2222-4333-8444-555555555555";
const NOW = "2030-01-01T00:00:00.000Z";
const report: Report = {
  id: "0123456789abcdef0123456789abcdef",
  time: NOW,
  name: "TypeError",
  message: "x is undefined",
  stack: [
    { function: "inner", file: "https://app.test/a.js", line: 10, column: 5 },
    { function: "outer", file: "https://app.test/b.js", line: 2, column: 1 },
  ],
  url: "https://app.test/files",
  userAgent: "test-agent",
};

const samples = import.meta.glob<Sample>("./samples/*/*.json", { eager: true, import: "default" });
const files = Object.keys(import.meta.glob("../../platforms/*/*.ts"))
  .map((path) => path.split("/").slice(-2).join("/").replace(/\.ts$/, ""))
  .filter((name) => !name.endsWith("/index"));
// The other features have their own common test, in a file named after them.
const HERE = ["analytics", "browser_errors", "chat_widget", "captcha"];
const names = files.map((name) => name.split("/") as [Feature, string]).filter(([feature]) => HERE.includes(feature));
const sampleOf = (feature: string, name: string) => samples[`./samples/${feature}/${name}.json`];

test("every platform has a sample and every sample a platform", () => {
  expect(Object.keys(samples).sort()).toEqual(files.map((name) => `./samples/${name}.json`).sort());
});

let sent: Request[];

beforeEach(() => {
  vi.resetModules();
  vi.useFakeTimers({ now: new Date(NOW) });
  vi.stubGlobal("crypto", { randomUUID: () => UUID });
  sent = [];
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    sent.push({ method: init.method!, url, headers: { ...(init.headers as Record<string, string>) }, body: init.body });
    expect(init.credentials).toBe("omit");
    return new Response();
  });
});

const added: string[] = [];

afterEach(() => {
  vi.useRealTimers();
  document.head.innerHTML = "";
  localStorage.clear();
  for (const name of added.splice(0)) delete (window as unknown as Record<string, unknown>)[name];
});

async function platform<T>(feature: Feature, name: string) {
  const { load } = await import("@/platforms/platform");
  return load<T>(feature, name);
}

const shown = (value: unknown): unknown => {
  if (value instanceof Date) return value.toISOString();
  if (value instanceof HTMLElement) return "[element]";
  if (typeof value === "function") return "[function]";
  if (Object.prototype.toString.call(value) === "[object Arguments]") return Array.from(value as ArrayLike<unknown>).map(shown);
  if (Array.isArray(value)) return value.map(shown);
  if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, shown(v)]));
  return value;
};

/** Stands in for the vendor's globals and writes down every call, with the functions it was given. */
function record(globals: NonNullable<Sample["globals"]>) {
  const calls: unknown[][] = [];
  const given: unknown[] = [];
  const note = (name: string, args: unknown[]) => {
    given.push(...args);
    calls.push([name, ...args.map(shown)]);
    for (const arg of args) if (name.endsWith(".ready")) (arg as () => void)();
    if (name.endsWith(".createWidget")) {
      return {
        addEventListener: (...more: unknown[]) => note("widget.addEventListener", more),
        reset: () => note("widget.reset", []),
      };
    }
    return 7;
  };
  for (const [name, kind] of Object.entries(globals)) {
    const target = window as unknown as Record<string, unknown>;
    added.push(name);
    if (kind === "function") target[name] = (...args: unknown[]) => void note(name, args);
    else if (kind === "array") target[name] = { push: (...args: unknown[]) => void note(`${name}.push`, args) };
    else target[name] = Object.fromEntries(kind.map((method) => [method, (...args: unknown[]) => note(`${name}.${method}`, args)]));
  }
  return { calls, given, take: () => calls.splice(0) };
}

const script = () => document.head.querySelector("script");

const loads = async () => {
  script()?.dispatchEvent(new Event("load"));
  await vi.advanceTimersByTimeAsync(0);
};

const allowed = (address: string, sites: string[] = []) =>
  sites.some((site) => new RegExp(`^${site.replace(/\/$/, "").replace(/[.]/g, "\\.").replace("*", "[a-z0-9.-]+")}(/|$)`).test(address));

type Any = Record<string, (...args: unknown[]) => unknown>;

/** Every operation of a feature, in the order a visitor would cause them. */
const OPERATIONS: Record<string, Record<string, (platform: Any) => void>> = {
  analytics: {
    pageView: (p) => p.pageView("https://app.test/files"),
    event: (p) => p.event("signed_up", { method: "email", count: 2 }),
    forget: (p) => p.forget(),
    stop: (p) => p.stop(),
  },
  browser_errors: { report: (p) => p.report(report) },
  chat_widget: { open: (p) => p.open(), close: (p) => p.close(), stop: (p) => p.stop() },
};

async function connect(feature: Feature, name: string) {
  const file = await platform<Any>(feature, name);
  return { file, running: file.connect(sampleOf(feature, name).settings) };
}

function checkScript(sample: Sample) {
  expect(script()).toHaveAttribute("src", sample.script);
  for (const [key, value] of Object.entries(sample.attributes ?? {})) expect(script()).toHaveAttribute(key, value);
  expect(allowed(sample.script!, sample.sites.script)).toBe(true);
}

test.each(names)("%s/%s states its documentation and only the sites in its sample", async (feature, name) => {
  const sample = sampleOf(feature, name);
  const { PLATFORM, sites } = await platform(feature, name);
  expect(PLATFORM.docs).toBe(sample.docs);
  expect(PLATFORM.name).not.toBe("");
  expect(["live", "fake"]).toContain(PLATFORM.tested);
  expect(sites(sample.settings)).toEqual(sample.sites);
});

test.each(names)("%s/%s refuses to start without its settings", async (feature, name) => {
  const file = await platform<Any>(feature, name);
  const start = async () => {
    const running = file.connect({});
    if (feature === "captcha") await running.render(document.createElement("div"), () => {});
  };
  await expect(start()).rejects.toThrow(/Set PUBLIC_/);
  expect(script()).toBeNull();
  expect(sent).toEqual([]);
});

test.each(names.filter(([feature, name]) => feature !== "captcha" && sampleOf(feature, name).requests))(
  "%s/%s sends exactly the documented requests, to declared sites",
  async (feature, name) => {
    const sample = sampleOf(feature, name);
    const { running } = await connect(feature, name);
    for (const [operation, use] of Object.entries(OPERATIONS[feature])) {
      use(running);
      const expected = sample.requests![operation];
      if (!expected) {
        expect(sent).toEqual([]);
        continue;
      }
      const [{ body, ...request }] = sent.splice(0);
      const { body: documented, ...rest } = expected;
      expect(request).toEqual(rest);
      // Text bodies, such as an envelope of JSON lines, are compared whole.
      expect(typeof documented === "string" || body === undefined ? body : JSON.parse(body as string)).toEqual(documented);
      expect(allowed(request.url, sample.sites.connect)).toBe(true);
    }
    expect(script()).toBeNull();
  },
);

test.each(names.filter(([feature, name]) => feature !== "captcha" && sampleOf(feature, name).script))(
  "%s/%s adds the documented script and calls it as documented",
  async (feature, name) => {
    const sample = sampleOf(feature, name);
    const vendor = record(sample.globals!);
    const { running } = await connect(feature, name);
    checkScript(sample);
    await loads();
    expect(vendor.take()).toEqual(sample.calls!.connect);
    for (const [operation, use] of Object.entries(OPERATIONS[feature])) {
      use(running);
      await vi.advanceTimersByTimeAsync(0);
      expect(vendor.take(), operation).toEqual(sample.calls![operation] ?? []);
    }
    expect(sent).toEqual([]);
  },
);

test.each(names.filter(([feature, name]) => feature !== "captcha" && sampleOf(feature, name).script))(
  "%s/%s can be used before the script has arrived",
  async (feature, name) => {
    const { running } = await connect(feature, name);
    added.push(...Object.keys(sampleOf(feature, name).globals!), "Tawk_LoadStart", "CRISP_WEBSITE_ID", "ChatraID", "__lc");
    for (const [path, value] of Object.entries(sampleOf(feature, name).window ?? {})) {
      expect(path.split(".").reduce((at, key) => (at as Record<string, unknown>)[key], window as unknown)).toEqual(value);
    }
    for (const use of Object.values(OPERATIONS[feature])) expect(() => use(running)).not.toThrow();
    await loads();
    for (const use of Object.values(OPERATIONS[feature])) expect(() => use(running)).not.toThrow();
  },
);

test.each(names.filter(([feature]) => feature === "captcha"))("%s/%s shows the widget, gives its token and starts again", async (feature, name) => {
  const sample = sampleOf(feature, name);
  const vendor = record(sample.globals!);
  const file = await platform<Any>(feature, name);
  const tokens: string[] = [];
  const shownWidget = file.connect(sample.settings).render(document.createElement("div"), (token: unknown) => tokens.push(token as string));
  checkScript(sample);
  await loads();
  const reset = (await shownWidget) as () => void;
  expect(vendor.take()).toEqual(sample.calls!.render);
  for (const arg of vendor.given) {
    if (typeof arg === "object" && arg && "callback" in arg) {
      const options = arg as { callback: (token: string) => void; "expired-callback"?: () => void };
      options.callback("token-1");
      options["expired-callback"]?.();
      expect(tokens.splice(0)).toEqual(options["expired-callback"] ? ["token-1", ""] : ["token-1"]);
    }
  }
  const listeners = vendor.given.filter((arg): arg is (event: object) => void => typeof arg === "function").slice(-2);
  if (name === "friendly_captcha") {
    listeners[0]({ detail: { response: "token-1" } });
    listeners[1]({});
    expect(tokens.splice(0)).toEqual(["token-1", ""]);
  }
  reset();
  expect(tokens).toEqual([""]);
  expect(vendor.take()).toEqual(sample.calls!.reset);
});
