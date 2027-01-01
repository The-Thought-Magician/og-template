import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import BookPage from "@/app/tables/[id]/page";
import type { AskAnswer, AskTurn, Book, BookTable } from "@/lib/api";
import { url } from "./navigation";
import { config, json, open } from "./server";

const members: BookTable = {
  id: "t1",
  title: "Members",
  rows: 2,
  columns: [
    { id: "c1", title: "Name", kind: "text", options: {} },
    { id: "c2", title: "Plan", kind: "choice", options: { choices: [{ id: "m", name: "Monthly", colour: "blue" }, { id: "y", name: "Yearly", colour: "green" }] } },
  ],
  views: [{ id: "v1", title: "Grid", kind: "grid", options: {}, shared: null }],
};
const book = (): Book => ({ id: "i1", title: "Plan", colour: "blue", archived: false, team_id: "t1", role: "member", people: [], tables: [members] });
const on = () => ({ "GET /api/config": () => json({ ...config, tables: true, ai: true }) });
const draft = { filter: { all: [] }, sort: [] };
const answer = (changes: Partial<AskAnswer> = {}): AskAnswer => ({
  id: "a1",
  sentence: "Found 3 rows in Members, in 2 groups.",
  table: "t1",
  number: 3,
  rows: [],
  groups: null,
  by: null,
  split: null,
  labels: [],
  how: ["Table: Members."],
  draft,
  ...changes,
});
const first: AskTurn = { id: "q1", question: "Who is in?", sentence: "Ana is in.", created_at: "2026-12-31T10:00:00Z" };
const second: AskTurn = { id: "q2", question: "How many plans?", sentence: "Two plans.", created_at: "2026-12-31T11:00:00Z" };
const rows = { "POST /api/tables/t1/query": () => json({ rows: [], total: 0, next: null }) };

/** Opens a panel of the book page's head, such as Ask the book. */
async function openPanel(name: string) {
  await userEvent.click(await screen.findByRole("button", { name }));
}

test("a grouped answer is drawn as a bar chart named by its measure", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on(),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "GET /api/books/i1/asks": () => json([]),
    "POST /api/books/i1/ask": () =>
      json(
        answer({
          groups: {
            groups: [
              { key: "m", split: null, values: [2], count: 2 },
              { key: "y", split: null, values: [1], count: 1 },
            ],
            more: 0,
            total: 2,
          },
          by: "c2",
          labels: ["Count"],
        }),
      ),
  });
  await openPanel("Ask the book");
  await userEvent.type(await screen.findByLabelText("Ask about this book"), "By plan");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  expect(await screen.findByRole("img", { name: "Count by Plan" })).toBeInTheDocument();
});

test("a grouped answer with no label names its chart Count", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on(),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "GET /api/books/i1/asks": () => json([]),
    "POST /api/books/i1/ask": () =>
      json(
        answer({
          groups: {
            groups: [
              { key: "m", split: null, values: [2], count: 2 },
              { key: "y", split: null, values: [1], count: 1 },
            ],
            more: 0,
            total: 2,
          },
          by: "c2",
        }),
      ),
  });
  await openPanel("Ask the book");
  await userEvent.type(await screen.findByLabelText("Ask about this book"), "By plan");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  expect(await screen.findByRole("img", { name: "Count by Plan" })).toBeInTheDocument();
});

test("an answer split by a column but not grouped is charted against all rows", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on(),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "GET /api/books/i1/asks": () => json([]),
    "POST /api/books/i1/ask": () =>
      json(
        answer({
          groups: {
            groups: [
              { key: null, split: "m", values: [2], count: 2 },
              { key: null, split: "y", values: [1], count: 1 },
            ],
            more: 0,
            total: 2,
          },
          split: "c2",
          labels: ["Count"],
        }),
      ),
  });
  await openPanel("Ask the book");
  await userEvent.type(await screen.findByLabelText("Ask about this book"), "Split by plan");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  expect(await screen.findByRole("img", { name: "Count by all rows" })).toBeInTheDocument();
});

test("the data of the answer's chart is also a table under a button", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on(),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "GET /api/books/i1/asks": () => json([]),
    "POST /api/books/i1/ask": () =>
      json(
        answer({
          groups: {
            groups: [
              { key: "m", split: null, values: [2], count: 2 },
              { key: "y", split: null, values: [1], count: 1 },
            ],
            more: 0,
            total: 2,
          },
          by: "c2",
          labels: ["Count"],
        }),
      ),
  });
  await openPanel("Ask the book");
  await userEvent.type(await screen.findByLabelText("Ask about this book"), "By plan");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await screen.findByRole("img", { name: "Count by Plan" });
  await userEvent.click(screen.getByRole("button", { name: "Show the data as a table" }));
  const data = screen.getByRole("table", { name: "Found 3 rows in Members, in 2 groups." });
  expect(within(data).getByRole("rowheader", { name: "Monthly" })).toBeInTheDocument();
  expect(within(data).getByRole("cell", { name: "2" })).toBeInTheDocument();
});

test("an answer without groups is shown without a chart", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on(),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "GET /api/books/i1/asks": () => json([]),
    "POST /api/books/i1/ask": () => json(answer({ rows: [{ id: "r1", cells: { c1: "Ana", c2: "m" } }] })),
  });
  await openPanel("Ask the book");
  await userEvent.type(await screen.findByLabelText("Ask about this book"), "Who is in?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  expect(await screen.findByRole("cell", { name: "Ana" })).toBeInTheDocument();
  expect(screen.queryByRole("img", { name: /by/ })).toBeNull();
});

test("one question is deleted, and the others stay", async () => {
  url.search = "table=t1";
  const calls = open(<BookPage />, {
    ...on(),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "GET /api/books/i1/asks": [() => json([first, second]), () => json([second])],
    "DELETE /api/books/i1/asks/q1": () => new Response(null, { status: 204 }),
  });
  await openPanel("Ask the book");
  await userEvent.click(await screen.findByRole("button", { name: "Delete the question: Who is in?" }));
  expect(screen.getByText("Delete this question?")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Delete it" }));
  await waitFor(() => expect(calls.some((call) => call.route === "DELETE /api/books/i1/asks/q1")).toBe(true));
  await waitFor(() => expect(screen.queryByText("Who is in?")).toBeNull());
  expect(screen.getByText("How many plans?")).toBeInTheDocument();
});

test("a question that cannot be deleted says why", async () => {
  url.search = "table=t1";
  open(<BookPage />, {
    ...on(),
    ...rows,
    "GET /api/books/i1": () => json(book()),
    "GET /api/books/i1/asks": () => json([first]),
    "DELETE /api/books/i1/asks/q1": () => json({ detail: "That question is gone." }, 404),
  });
  await openPanel("Ask the book");
  await userEvent.click(await screen.findByRole("button", { name: "Delete the question: Who is in?" }));
  await userEvent.click(screen.getByRole("button", { name: "Delete it" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("That question is gone.");
});
