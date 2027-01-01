import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test } from "vitest";
import BookPage from "@/app/tables/[id]/page";
import type { AskAnswer, AskTurn, Book, BookTable } from "@/lib/api";
import { url } from "./navigation";
import { config, json, open } from "./server";

const members: BookTable = {
  id: "t1",
  title: "Members",
  rows: 1,
  columns: [
    { id: "c1", title: "Name", kind: "text", options: {} },
    { id: "c2", title: "Plan", kind: "choice", options: { choices: [{ id: "m", name: "Monthly", colour: "blue" }] } },
  ],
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
  tables: [members],
});
const rows = {
  "POST /api/tables/t1/query": () => json({ rows: [{ id: "r1", cells: { c1: "Ana", c2: "m" } }], total: 1, next: null }),
};
const on = (ai = true) => ({ "GET /api/config": () => json({ ...config, tables: true, ai }) });
const draft = { filter: { all: [] }, sort: [] };
const answer = (changes: Partial<AskAnswer> = {}): AskAnswer => ({
  id: "a1",
  sentence: "Found 1 row in Members.",
  table: "t1",
  number: 1,
  rows: [{ id: "r1", cells: { c1: "Ana", c2: "m" } }],
  groups: null,
  by: null,
  split: null,
  labels: [],
  how: ["Table: Members.", "Rows: every row."],
  draft,
  ...changes,
});
const turn: AskTurn = { id: "q1", question: "Who is in?", sentence: "Ana is in.", created_at: "2026-12-31T10:00:00Z" };

afterEach(() => {
  url.search = "";
});

async function ask(text: string) {
  await userEvent.type(await screen.findByLabelText("Ask about this book"), text);
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
}

/** Opens a panel of the book page's head, such as Ask the book. */
async function openPanel(name: string) {
  await userEvent.click(await screen.findByRole("button", { name }));
}

test("the ask panel is hidden while AI is off, and shown to a viewer too", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on(false), ...rows, "GET /api/books/i1": () => json(book("viewer")) });
  await screen.findByRole("heading", { name: "Plan" });
  expect(screen.queryByRole("heading", { name: "Ask your data" })).toBeNull();
});

test("a viewer can ask", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on(), ...rows, "GET /api/books/i1": () => json(book("viewer")), "GET /api/books/i1/asks": () => json([]) });
  await openPanel("Ask the book");
  expect(await screen.findByRole("heading", { name: "Ask your data" })).toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Change it" })).toBeNull();
});

test("a question is sent with the zone and its rows are shown with the number and how it was got", async () => {
  url.search = "table=t1";
  const calls = open(<BookPage />, {
    ...on(),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "GET /api/books/i1/asks": () => json([]),
    "POST /api/books/i1/ask": () => json(answer()),
  });
  await openPanel("Ask the book");
  await ask("How many members?");
  expect(await screen.findByText("Found 1 row in Members.")).toBeInTheDocument();
  expect(screen.getByRole("cell", { name: "Ana" })).toBeInTheDocument();
  expect(screen.getByRole("cell", { name: "Monthly" })).toBeInTheDocument();
  expect(screen.getByText("Rows: every row.")).toBeInTheDocument();
  const sent = calls.find((call) => call.route === "POST /api/books/i1/ask");
  expect(sent?.body).toEqual({ text: "How many members?", zone: expect.any(String) });
});

test("the link opens the table with the filter and sort of the answer, as a view that is not saved", async () => {
  url.search = "table=t1";
  const filter = { all: [{ column: "c2", op: "any_of", value: ["m"] }] };
  const sort = [{ column: "c1", dir: "asc" as const }];
  open(<BookPage />, {
    ...on(),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "GET /api/books/i1/asks": () => json([]),
    "POST /api/books/i1/ask": () => json(answer({ draft: { filter, sort } })),
  });
  await openPanel("Ask the book");
  await ask("Who is on Monthly?");
  const link = await screen.findByRole("link", { name: "Open it as a view" });
  expect(link).toHaveAttribute("href", `/tables/i1?table=t1&draft=${encodeURIComponent(JSON.stringify({ filter, sort }))}`);
});

test("groups come as a table with their key columns and measures", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on(),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "GET /api/books/i1/asks": () => json([]),
    "POST /api/books/i1/ask": () =>
      json(
        answer({
          sentence: "Found 1 row in Members, in 1 group.",
          number: 1,
          rows: [],
          groups: { groups: [{ key: "m", split: "Ana", values: [1], count: 1 }], more: 0, total: 1 },
          by: "c2",
          split: "c1",
          labels: ["Count"],
        }),
      ),
  });
  await openPanel("Ask the book");
  await ask("By plan");
  expect(await screen.findByRole("columnheader", { name: "Plan" })).toBeInTheDocument();
  expect(screen.getByRole("columnheader", { name: "Name" })).toBeInTheDocument();
  expect(screen.getByRole("columnheader", { name: "Count" })).toBeInTheDocument();
  expect(screen.getByRole("cell", { name: "Monthly" })).toBeInTheDocument();
  expect(screen.getByRole("cell", { name: "Ana" })).toBeInTheDocument();
});

test("a measure with no groups shows its label and value", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on(),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "GET /api/books/i1/asks": () => json([]),
    "POST /api/books/i1/ask": () =>
      json(
        answer({
          sentence: "Sum of Fee in Members: 10.",
          number: "10",
          rows: [],
          groups: { groups: [{ key: null, split: null, values: ["10"], count: 1 }], more: 0, total: 1 },
          labels: ["Sum of Fee"],
        }),
      ),
  });
  await openPanel("Ask the book");
  await ask("What is the sum?");
  expect(await screen.findByRole("columnheader", { name: "Sum of Fee" })).toBeInTheDocument();
  expect(screen.getByRole("cell", { name: "10" })).toBeInTheDocument();
});

test("a measure with no value leaves its cell empty", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on(),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "GET /api/books/i1/asks": () => json([]),
    "POST /api/books/i1/ask": () =>
      json(
        answer({
          sentence: "Sum of Fee in Members: nothing yet.",
          rows: [],
          groups: { groups: [{ key: null, split: null, values: [null], count: 0 }], more: 0, total: 0 },
          labels: ["Sum of Fee"],
        }),
      ),
  });
  await openPanel("Ask the book");
  await ask("What is the sum?");
  const measured = (await screen.findByRole("columnheader", { name: "Sum of Fee" })).closest("table") as HTMLElement;
  expect(within(measured).getAllByRole("cell")[0]).toBeEmptyDOMElement();
});

test("a question the book cannot answer is answered with the sentence only", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on(),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "GET /api/books/i1/asks": () => json([]),
    "POST /api/books/i1/ask": () =>
      json(answer({ sentence: "This book cannot answer that.", table: null, number: null, rows: [], how: [], draft })),
  });
  await openPanel("Ask the book");
  await ask("Who is the best?");
  expect(await screen.findByText("This book cannot answer that.")).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Open it as a view" })).toBeNull();
  expect(screen.queryByText("How I got this")).toBeNull();
});

test("a refused question says why", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on(),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "GET /api/books/i1/asks": () => json([]),
    "POST /api/books/i1/ask": () => json({ detail: "AI is set up for its owner only here." }, 403),
  });
  await openPanel("Ask the book");
  await ask("Who is in?");
  expect(await screen.findByRole("alert")).toHaveTextContent("AI is set up for its owner only here.");
});

test("the person's own questions are listed and can be cleared after a yes", async () => {
  url.search = "table=t1";
  const calls = open(<BookPage />, {
    ...on(),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "GET /api/books/i1/asks": [() => json([turn]), () => json([])],
    "DELETE /api/books/i1/asks": () => new Response(null, { status: 204 }),
  });
  await openPanel("Ask the book");
  expect(await screen.findByText("Who is in?")).toBeInTheDocument();
  expect(screen.getByText("Ana is in.")).toBeInTheDocument();
  await userEvent.click(await screen.findByRole("button", { name: "Clear my questions" }));
  await userEvent.click(await screen.findByRole("button", { name: "Remove them" }));
  expect(await screen.findByText("No questions yet.")).toBeInTheDocument();
  expect(calls.some((call) => call.route === "DELETE /api/books/i1/asks")).toBe(true);
});

test("no question is listed when there are none, and no clear button is shown", async () => {
  url.search = "table=t1";
  open(<BookPage />, { ...on(), ...rows, "GET /api/books/i1": () => json(book()), "GET /api/books/i1/asks": () => json([]) });
  await openPanel("Ask the book");
  expect(await screen.findByText("No questions yet.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Clear my questions" })).toBeNull();
});

test("a view opened from an answer's link shows its filter as not saved", async () => {
  url.search = `table=t1&draft=${encodeURIComponent(JSON.stringify({ filter: { all: [{ column: "c2", op: "any_of", value: ["m"] }] }, sort: [] }))}`;
  open(<BookPage />, { ...on(false), ...rows, "GET /api/books/i1": () => json(book()) });
  expect(await screen.findByText("Not saved")).toBeInTheDocument();
});

test("a list that does not load says why", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on(),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "GET /api/books/i1/asks": () => json({ detail: "The questions did not load." }, 500),
  });
  await openPanel("Ask the book");
  expect(await screen.findByRole("alert")).toHaveTextContent("The questions did not load.");
});

test("a clear that fails says why and keeps the questions", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on(),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "GET /api/books/i1/asks": () => json([turn]),
    "DELETE /api/books/i1/asks": () => json({ detail: "The questions could not be removed." }, 500),
  });
  await openPanel("Ask the book");
  await userEvent.click(await screen.findByRole("button", { name: "Clear my questions" }));
  await userEvent.click(await screen.findByRole("button", { name: "Remove them" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The questions could not be removed.");
  expect(screen.getByText("Who is in?")).toBeInTheDocument();
});
