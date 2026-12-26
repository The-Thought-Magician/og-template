import { afterEach, expect, test, vi } from "vitest";
import { allow, forgetAll, reportError, track, visited } from "@/lib/platforms";

const settings = { PUBLIC_PLAUSIBLE_DOMAIN: "app.test" };
const later = () => new Promise((resolve) => setTimeout(resolve, 20));

afterEach(forgetAll);

test("a no that arrives while the platform is loading wins", async () => {
  const fetch = vi.fn(async () => new Response());
  vi.stubGlobal("fetch", fetch);
  visited("http://localhost:3000/");
  expect(allow({ analytics: "plausible" }, settings)).toBe(true);
  expect(allow({}, settings)).toBe(false);
  await later();
  track("x");
  reportError(new Error("x"));
  expect(fetch).not.toHaveBeenCalled();
});

test("one address counts once", async () => {
  const fetch = vi.fn(async () => new Response());
  vi.stubGlobal("fetch", fetch);
  visited("http://localhost:3000/");
  allow({ analytics: "plausible" }, settings);
  await later();
  visited("http://localhost:3000/");
  expect(fetch).toHaveBeenCalledOnce();
});
