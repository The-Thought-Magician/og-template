import { waitFor } from "@testing-library/react";
import { expect, test } from "vitest";
import FormPage from "@/app/form/page";
import SharedView from "@/app/shared/view/page";
import type { PublicForm, SharedView as View } from "@/lib/api";
import { url } from "./navigation";
import { config, json, open } from "./server";

// The routes a signed-in page uses to know who is there and to listen for changes.
const quiet = (calls: { route: string }[]) => calls.map((call) => call.route).filter((route) => /\/api\/(presence|realtime|auth\/me)/.test(route));

const realtime = () => ({ "GET /api/config": () => json({ ...config, tables: true, realtime: true }) });

test("a public form never asks who the person is and never listens for or sends presence", async () => {
  url.pathname = "/form";
  window.history.replaceState(null, "", "/form#token=abc");
  const form: PublicForm = { title: "Guests", about: "", fields: [] };
  const calls = open(<FormPage />, { ...realtime(), "POST /api/forms/show": () => json(form) });
  await waitFor(() => expect(calls.some((call) => call.route === "POST /api/forms/show")).toBe(true));
  expect(quiet(calls)).toEqual([]);
});

test("a public view never asks who the person is and never listens for or sends presence", async () => {
  url.pathname = "/shared/view";
  window.history.replaceState(null, "", "/shared/view#token=abc");
  const view: View = {
    title: "Guests",
    kind: "grid",
    options: {},
    columns: [{ id: "c1", title: "Guest", kind: "text", options: {} }],
    rows: [{ id: "r1", cells: { c1: "Ada" } }],
    next: null,
    summary: null,
  };
  const calls = open(<SharedView />, { ...realtime(), "POST /api/shared/view": () => json(view) });
  await waitFor(() => expect(calls.some((call) => call.route === "POST /api/shared/view")).toBe(true));
  expect(quiet(calls)).toEqual([]);
});
