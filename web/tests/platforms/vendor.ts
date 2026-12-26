/** Stands in for a vendor's library: any path can be read, called or built, and every use is written down. */
import { expect } from "vitest";
import type { Feature, Sites } from "@/platforms/platform";

export const UUID = "11111111-2222-4333-8444-555555555555";

export function vendor(returns: Record<string, unknown> = {}) {
  const calls: unknown[][] = [];
  const fake = (path: string): unknown => {
    const kept = new Map<string, unknown>();
    const record = (args: unknown[]) => {
      calls.push([path, ...args.map(shown)]);
      return `${path}()` in returns ? returns[`${path}()`] : fake(`${path}()`);
    };
    return new Proxy(function () {}, {
      get(_, key) {
        // Not a promise, so that awaiting it gives the fake itself.
        if (key === "then") return undefined;
        if (key === "path") return path;
        if (!kept.has(String(key))) kept.set(String(key), fake(`${path}.${String(key)}`));
        return kept.get(String(key));
      },
      set(_, key, value) {
        calls.push([`${path}.${String(key)} =`, shown(value)]);
        return true;
      },
      apply: (_, __, args) => record(args),
      construct: (_, args) => record(args) as object,
    });
  };
  return { calls, fake };
}

/** A value as it can be written in a JSON sample. */
export function shown(value: unknown): unknown {
  if (value instanceof HTMLElement) return `[${value.localName}${value.textContent ? `: ${value.textContent}` : ""}]`;
  if (typeof value === "function") return (value as { path?: string }).path ? `[${(value as unknown as { path: string }).path}]` : "[function]";
  if (Object.prototype.toString.call(value) === "[object Arguments]") return Array.from(value as ArrayLike<unknown>).map(shown);
  if (Array.isArray(value)) return value.map(shown);
  if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, shown(v)]));
  return value;
}

/** Lets every script that was added count as arrived, until the platform has nothing left to wait for. */
export async function arrive() {
  for (let round = 0; round < 6; round += 1) {
    for (const element of document.querySelectorAll("script")) element.dispatchEvent(new Event("load"));
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
}

export const allowed = (address: string, sites: string[] = []) =>
  sites.some((site) => new RegExp(`^${site.replace(/[.]/g, "\\.").replace("*", "[a-z0-9.-]+")}(/|$)`).test(address));

export type Common = { docs: string; settings: Record<string, string>; sites: Sites };

export function namesIn<Sample>(feature: Feature, samples: Record<string, Sample>) {
  return Object.entries(samples).map(([path, sample]) => [`${feature}/${path.split("/").pop()!.replace(".json", "")}`, sample] as const);
}

export async function checkPlatform(feature: Feature, name: string, sample: Common) {
  const { load } = await import("@/platforms/platform");
  const file = await load<Record<string, (...args: unknown[]) => unknown>>(feature, name.split("/")[1]);
  expect(file.PLATFORM.docs).toBe(sample.docs);
  expect(file.PLATFORM.name).not.toBe("");
  expect(["live", "fake"]).toContain(file.PLATFORM.tested);
  expect(file.sites(sample.settings)).toEqual(sample.sites);
  return file;
}
