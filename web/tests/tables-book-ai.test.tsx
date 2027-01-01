import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test } from "vitest";
import BookPage from "@/app/tables/[id]/page";
import type { Book, BookTable } from "@/lib/api";
import { url } from "./navigation";
import { config, json, open } from "./server";

const tasks: BookTable = {
  id: "t1",
  title: "Tasks",
  rows: 1,
  columns: [{ id: "c1", title: "Name", kind: "text", options: {} }],
  views: [{ id: "v1", title: "Grid", kind: "grid", options: {}, shared: null }],
};
const book = (role = "member"): Book => ({
  id: "i1",
  title: "Plan",
  colour: "blue",
  archived: false,
  team_id: "t1",
  role: role as Book["role"],
  people: [],
  tables: [tasks],
});
const rows = {
  "POST /api/tables/t1/query": () => json({ rows: [{ id: "r1", cells: { c1: "Ana" }, sample: true }], total: 1, next: null }),
};
const on = (ai: boolean) => ({ "GET /api/config": () => json({ ...config, tables: true, ai }), "GET /api/books/i1/asks": () => json([]) });

afterEach(() => {
  url.search = "";
});

test.each([
  ["with AI on for a member", true, "member", true],
  ["with AI off", false, "member", false],
  ["for a viewer", true, "viewer", false],
])("the AI panel shows %s: %s", async (_, ai, role, shown) => {
  url.search = "table=t1";
  open(<BookPage />, { ...on(ai), ...rows, "GET /api/books/i1": () => json(book(role)) });
  await screen.findByRole("heading", { name: "Plan" });
  expect(screen.queryByRole("button", { name: "Change it" }) !== null).toBe(shown);
  if (shown) {
    await openPanel("Change it");
    expect(screen.getByRole("button", { name: "Undo the last AI change" })).toBeInTheDocument();
  }
});

/** Opens a panel of the book page's head, such as Ask the book. */
async function openPanel(name: string) {
  await userEvent.click(await screen.findByRole("button", { name }));
}

test("sample rows are marked Sample", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on(false), ...rows, "GET /api/books/i1": () => json(book()) });
  expect(await screen.findByText("Sample")).toBeInTheDocument();
});

test("a change adds at once and says what it made", async () => {
  url.search = "table=t1";
  const calls = open(<BookPage />, {
    ...on(true),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "POST /api/books/i1/change": () => json({ done: "Made 1 table.", left_out: ["Form Join: is not in this book."], plan: null, remove: [] }),
  });
  await openPanel("Change it");
  await userEvent.type(await screen.findByLabelText("What should change?"), "Add a table");
  await userEvent.click(within(screen.getByRole("dialog", { name: "Change it" })).getByRole("button", { name: "Change it" }));
  expect(await screen.findByText("Made 1 table.")).toBeInTheDocument();
  expect(screen.getByText("Form Join: is not in this book.")).toBeInTheDocument();
  expect(calls.find((call) => call.route === "POST /api/books/i1/change")?.body).toEqual({ text: "Add a table" });
  await waitFor(() => expect(calls.filter((call) => call.route === "GET /api/books/i1").length).toBeGreaterThan(1));
});

test("removals are listed with their counts and run only after a yes", async () => {
  url.search = "table=t1";
  const calls = open(<BookPage />, {
    ...on(true),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "POST /api/books/i1/change": [
      () => json({ done: null, left_out: [], plan: "p1", remove: ["Remove table Plans with 2 rows."] }),
      () => json({ done: "Removed table Plans.", left_out: [], plan: null, remove: [] }),
    ],
  });
  await openPanel("Change it");
  await userEvent.type(await screen.findByLabelText("What should change?"), "Drop Plans");
  await userEvent.click(within(screen.getByRole("dialog", { name: "Change it" })).getByRole("button", { name: "Change it" }));
  expect(await screen.findByText("Remove table Plans with 2 rows.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Make these changes" }));
  await userEvent.click(screen.getByRole("button", { name: "Make them" }));
  expect(await screen.findByText("Removed table Plans.")).toBeInTheDocument();
  const sent = calls.filter((call) => call.route === "POST /api/books/i1/change").map((call) => call.body);
  expect(sent).toEqual([{ text: "Drop Plans" }, { plan: "p1" }]);
});

test("Keep the book sends nothing more", async () => {
  url.search = "table=t1";
  const calls = open(<BookPage />, {
    ...on(true),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "POST /api/books/i1/change": () => json({ done: null, left_out: [], plan: "p1", remove: ["Remove table Plans with 0 rows."] }),
  });
  await openPanel("Change it");
  await userEvent.type(await screen.findByLabelText("What should change?"), "Drop Plans");
  await userEvent.click(within(screen.getByRole("dialog", { name: "Change it" })).getByRole("button", { name: "Change it" }));
  await userEvent.click(await screen.findByRole("button", { name: "Make these changes" }));
  await userEvent.click(screen.getByRole("button", { name: "Keep the book" }));
  expect(calls.filter((call) => call.route === "POST /api/books/i1/change")).toHaveLength(1);
});

test("Undo shows the sentence the server refuses with", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on(true),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "POST /api/books/i1/undo": () => json({ detail: "Someone changed these since, so Undo cannot take them back." }, 409),
  });
  await openPanel("Change it");
  await userEvent.click(await screen.findByRole("button", { name: "Undo the last AI change" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Someone changed these since, so Undo cannot take them back.");
});

test("Undo that works says so", async () => {
  url.search = "table=t1";
  const calls = open(<BookPage />, {
    ...on(true),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "POST /api/books/i1/undo": () => new Response(null, { status: 204 }),
  });
  await openPanel("Change it");
  await userEvent.click(await screen.findByRole("button", { name: "Undo the last AI change" }));
  expect(await screen.findByText("Undid the last AI change.")).toBeInTheDocument();
  expect(calls.some((call) => call.route === "POST /api/books/i1/undo")).toBe(true);
});

test("Remove the samples asks first and removes only the samples", async () => {
  url.search = "table=t1";
  const calls = open(<BookPage />, {
    ...on(true),
    ...rows,
    "GET /api/books/i1": () => json({ ...book(), samples: 2 }),
    "DELETE /api/books/i1/samples": () => new Response(null, { status: 204 }),
  });
  await openPanel("Change it");
  await userEvent.click(await screen.findByRole("button", { name: "Remove the sample rows" }));
  expect(screen.getByText("Remove the sample rows? Other rows stay.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Remove them" }));
  await waitFor(() => expect(calls.some((call) => call.route === "DELETE /api/books/i1/samples")).toBe(true));
});
