/** The common test of video, booking, forms and comments, whose platforms all give something to show. */
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Feature, Shown } from "@/platforms/platform";
import { allowed, arrive, checkPlatform, namesIn, UUID, vendor, type Common } from "./vendor";

export type Sample = Common & {
  id: string;
  from?: string | null;
  frame?: string;
  /** What the platform draws, and the scripts it adds to the head. */
  html?: string;
  head?: string[];
  globals?: string[];
  calls?: unknown[][];
  /** Values the documented snippet leaves on window for the script to read. */
  window?: Record<string, unknown>;
};

const at = (path: string) => path.split(".").reduce((found, key) => (found as Record<string, unknown>)?.[key], window as unknown);

export function commonTest(feature: Feature, samples: Record<string, Sample>) {
  const added: string[] = [];

  beforeEach(() => {
    vi.resetModules();
    vi.stubGlobal("crypto", { randomUUID: () => UUID });
    vi.spyOn(Date, "now").mockReturnValue(0);
  });

  afterEach(() => {
    document.head.innerHTML = "";
    document.body.innerHTML = "";
    for (const name of added.splice(0)) delete (window as unknown as Record<string, unknown>)[name];
  });

  test.each(namesIn(feature, samples))("%s states its documentation and only the sites in its sample", async (name, sample) => {
    await checkPlatform(feature, name, sample);
  });

  test.each(namesIn(feature, samples).filter(([, sample]) => Object.keys(sample.settings).length))(
    "%s refuses to start without its settings",
    async (name, sample) => {
      const file = await checkPlatform(feature, name, sample);
      expect(() => file.connect({})).toThrow(/Set PUBLIC_/);
    },
  );

  test.each(namesIn(feature, samples))("%s shows the documented content from declared sites", async (name, sample) => {
    const file = await checkPlatform(feature, name, sample);
    const library = vendor();
    for (const global of sample.globals ?? []) {
      added.push(global);
      (window as unknown as Record<string, unknown>)[global] = library.fake(global);
    }
    added.push("Cal", "disqus_config", "remark_config", "fcConfigs");
    const platform = file.connect(sample.settings) as { show(id: string, title: string): Shown };
    const found = platform.show(sample.id, "A title");
    expect(found.from).toEqual(sample.from);
    if ("frame" in found) {
      expect(found.frame).toBe(sample.frame);
      expect(allowed(found.frame, sample.sites.frame)).toBe(true);
      return;
    }
    expect(sample.frame).toBeUndefined();
    const element = document.body.appendChild(document.createElement("div"));
    const drawn = Promise.resolve(found.render(element));
    await arrive();
    await drawn;
    expect(element.innerHTML).toBe(sample.html);
    expect([...document.head.querySelectorAll("script")].map((script) => script.getAttribute("src"))).toEqual(sample.head ?? []);
    for (const script of document.querySelectorAll("script")) expect(allowed(script.src, sample.sites.script)).toBe(true);
    expect(library.calls).toEqual(sample.calls ?? []);
    for (const [path, value] of Object.entries(sample.window ?? {})) expect(JSON.parse(JSON.stringify(at(path), plain)), path).toEqual(value);
  });
}

/** Turns queued arguments and functions into what JSON can hold. */
function plain(_: string, value: unknown) {
  if (typeof value === "function") return "[function]";
  if (Object.prototype.toString.call(value) === "[object Arguments]") return Array.from(value as ArrayLike<unknown>);
  return value instanceof HTMLElement ? `[${value.localName}]` : value;
}
