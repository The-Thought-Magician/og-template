import { afterEach, expect, test, vi } from "vitest";
import { describe as describeError, scrub } from "@/platforms/browser_errors";
import { load, loadScript, removeStored, send, setting } from "@/platforms/platform";
import { connect as posthog } from "@/platforms/analytics/posthog";
import { connect as sentry } from "@/platforms/browser_errors/sentry";

afterEach(() => {
  document.head.innerHTML = "";
  localStorage.clear();
  sessionStorage.clear();
});

test.each([
  ["failed at https://app.test/reset?user=1#token=abc", "failed at https://app.test/reset"],
  ["failed at https://app.test/a.js?v=2:10:5", "failed at https://app.test/a.js:10:5"],
  ["no user ada.l+x@example.co.uk here", "no user [email] here"],
  ["bad token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abc123", "bad token [token]"],
  ["id 3f2b8c1a9d4e4b6fa1c2d3e4f5a6b7c8", "id [token]"],
  ["x is not a function", "x is not a function"],
])("scrubs %s", (text, clean) => {
  expect(scrub(text)).toBe(clean);
});

test("cuts a very long message", () => {
  expect(scrub("a ".repeat(2000))).toHaveLength(1000);
});

test("describes an error without query, fragment or secrets", () => {
  window.history.pushState(null, "", "/reset?next=1#token=secret");
  const error = new TypeError("no account ada@example.com");
  error.stack = [
    "TypeError: no account ada@example.com",
    "    at send (https://app.test/a.js?v=1:10:5)",
    "    at https://app.test/b.js:2:1",
    "submit@https://app.test/c.js#x:3:4",
    "@https://app.test/d.js:5:6",
  ].join("\n");
  expect(describeError(error)).toMatchObject({
    name: "TypeError",
    message: "no account [email]",
    url: "http://localhost:3000/reset",
    userAgent: navigator.userAgent,
    stack: [
      { function: "send", file: "https://app.test/a.js", line: 10, column: 5 },
      { function: "?", file: "https://app.test/b.js", line: 2, column: 1 },
      { function: "submit", file: "https://app.test/c.js", line: 3, column: 4 },
      { function: "?", file: "https://app.test/d.js", line: 5, column: 6 },
    ],
  });
  window.history.pushState(null, "", "/");
});

test.each([["plain words"], [undefined]])("describes a thrown %s", (thrown) => {
  const report = describeError(thrown);
  expect(report).toMatchObject({ name: "Error", message: String(thrown) });
  expect(report.id).toMatch(/^[0-9a-f]{32}$/);
});

test("describes an error that has no stack", () => {
  const error = new Error("x");
  delete error.stack;
  expect(describeError(error).stack).toEqual([]);
});

test.each(["../platform", "Index", "index", "a/b", ""])("loads no platform called %j", async (name) => {
  await expect(load("analytics", name)).rejects.toThrow("There is no analytics platform");
});

test("refuses a key without its public prefix", () => {
  expect(() => setting({ KEY: "sk_test-key" }, "KEY", "pk_")).toThrow("KEY must start with pk_.");
  expect(() => posthog({ PUBLIC_POSTHOG_KEY: "phx_test-key" })).toThrow("must start with phc_");
  expect(() => sentry({ PUBLIC_SENTRY_DSN: "https://test-key:test-secret@errors.example.com/1" })).toThrow("secret key");
});

test("a failed call is dropped", async () => {
  vi.stubGlobal("fetch", async () => {
    throw new TypeError("offline");
  });
  send("https://example.com", {});
  await new Promise((resolve) => setTimeout(resolve));
});

test("removes stored values and cookies by name", () => {
  localStorage.setItem("_ga_x", "1");
  localStorage.setItem("consent", "1");
  sessionStorage.setItem("_ga", "1");
  document.cookie = "_ga=1; path=/";
  document.cookie = "session_note=1; path=/";
  removeStored(/^_ga/);
  expect(Object.keys(localStorage)).toEqual(["consent"]);
  expect(sessionStorage).toHaveLength(0);
  expect(document.cookie).toBe("session_note=1");
});

test("adds a script once, and again after it failed", async () => {
  const address = "https://cdn.example.com/a.js";
  const first = loadScript(address);
  loadScript(address);
  expect(document.head.querySelectorAll("script")).toHaveLength(1);
  document.head.querySelector("script")!.dispatchEvent(new Event("error"));
  await expect(first).rejects.toThrow("Could not load cdn.example.com.");
  const second = loadScript(address);
  document.head.querySelectorAll("script")[1].dispatchEvent(new Event("load"));
  await expect(second).resolves.toBeUndefined();
});
