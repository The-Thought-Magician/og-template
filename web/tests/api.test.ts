import { expect, test } from "vitest";
import { api, ApiError } from "@/lib/api";
import { json, serve } from "./server";

const failure = (promise: Promise<unknown>) => promise.then(() => null, (error: ApiError) => [error.status, error.message]);

test("sends a JSON body and returns the answer", async () => {
  const calls = serve({ "POST /api/auth/login": () => json({ id: "1" }) });
  await expect(api("POST", "/api/auth/login", { email: "a@b.co" })).resolves.toEqual({ id: "1" });
  expect(calls[0].body).toEqual({ email: "a@b.co" });
});

test("returns nothing for an empty answer", async () => {
  serve({ "POST /api/auth/logout": () => new Response(null, { status: 204 }) });
  await expect(api("POST", "/api/auth/logout")).resolves.toBeUndefined();
});

test("throws the server's sentence with the status", async () => {
  serve({ "GET /api/auth/me": () => json({ detail: "Log in first." }, 401) });
  await expect(failure(api("GET", "/api/auth/me"))).resolves.toEqual([401, "Log in first."]);
});

test.each([
  ["a failure that is not JSON", () => new Response("<h1>Bad gateway</h1>", { status: 502 }), 502],
  ["a failure without a sentence", () => json({ detail: [1] }, 500), 500],
  ["a success that is not JSON", () => new Response("<html>"), 200],
])("gives a clear sentence for %s", async (_name, answer, status) => {
  serve({ "GET /api/config": answer });
  await expect(failure(api("GET", "/api/config"))).resolves.toEqual([
    status,
    "The server sent an answer the app could not read. Try again.",
  ]);
});

test("gives a clear sentence when the network fails", async () => {
  serve({
    "GET /api/config": () => {
      throw new TypeError("fetch failed");
    },
  });
  await expect(failure(api("GET", "/api/config"))).resolves.toEqual([
    0,
    "Could not reach the server. Check your connection and try again.",
  ]);
});
