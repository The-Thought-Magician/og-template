import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import TablesPage from "@/app/tables/page";
import { EXAMPLES, sentence } from "@/components/tables/describe-book";
import { router } from "./navigation";
import { config, json, open, stream } from "./server";

const team = (role: string) => ({ id: "t1", name: "Crew", role, pro: false });
const on = (ai: boolean) => ({ "GET /api/config": () => json({ ...config, tables: true, ai }) });
const books = { "GET /api/teams/t1/books": () => json([]), "GET /api/teams/t1/book-templates": () => json({ ours: [], team: [] }), "GET /api/ai/usage?team=t1": () => json({ limit: 10, left: 7 }) };
const made = (...chunks: string[]) => () => stream(...chunks);

const pieces = [
  'event: title\ndata: {"id":"b1","title":"Gym"}\n\n',
  'event: table\ndata: {"id":"t1","title":"Members"}\n\n',
  'event: rows\ndata: {"table":"t1","count":1,"ids":["r1"]}\n\n',
];

test.each([
  ["a member with AI on", true, "member", true],
  ["a member with AI off", false, "member", false],
  ["a viewer with AI on", true, "viewer", false],
])("the books page offers Describe it for %s: %s", async (_, ai, role, shown) => {
  const calls = open(<TablesPage />, { ...on(ai), ...books, "GET /api/teams": () => json([team(role)]) });
  await waitFor(() => expect(calls.map((call) => call.route)).toContain("GET /api/teams/t1/books"));
  expect(screen.queryByRole("button", { name: "Describe it" }) !== null).toBe(shown);
});

test("Describe it makes the book piece by piece and links to it", async () => {
  const calls = open(<TablesPage />, {
    ...on(true),
    ...books,
    "GET /api/teams": () => json([team("member")]),
    "POST /api/teams/t1/describe": made(...pieces, 'event: done\ndata: {"book":"b1","left_out":["Form: is not in this book."]}\n\n'),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Describe it" }));
  const box = await screen.findByLabelText("What do you want to track?");
  await userEvent.type(box, "Track gym members");
  await userEvent.click(within(screen.getByRole("dialog", { name: "Describe it" })).getByRole("button", { name: "Describe it" }));
  const progress = await screen.findByRole("status", { name: "Progress" });
  expect(within(progress).getByText("Making the book Gym.")).toBeInTheDocument();
  expect(within(progress).getByText("Added the table Members.")).toBeInTheDocument();
  expect(within(progress).getByText("Added 1 example row.")).toBeInTheDocument();
  expect(within(progress).getByText("Done.")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Open the book" })).toHaveAttribute("href", "/tables/b1");
  expect(screen.getByText("These parts could not be made:")).toBeInTheDocument();
  expect(screen.getByText("Form: is not in this book.")).toBeInTheDocument();
  const sent = calls.find((call) => call.route === "POST /api/teams/t1/describe");
  expect(sent?.body).toEqual({ text: "Track gym members" });
  expect(calls.filter((call) => call.route === "GET /api/teams/t1/books").length).toBeGreaterThan(1);
});

test("a finished book with nothing left out shows no list of parts", async () => {
  open(<TablesPage />, {
    ...on(true),
    ...books,
    "GET /api/teams": () => json([team("member")]),
    "POST /api/teams/t1/describe": made('event: done\ndata: {"book":"b1","left_out":[]}\n\n'),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Describe it" }));
  await userEvent.type(await screen.findByLabelText("What do you want to track?"), "Gym");
  await userEvent.click(within(screen.getByRole("dialog", { name: "Describe it" })).getByRole("button", { name: "Describe it" }));
  expect(await screen.findByRole("link", { name: "Open the book" })).toBeInTheDocument();
  expect(screen.queryByText("These parts could not be made:")).toBeNull();
});

test("an example fills the box, and the button waits for some text", async () => {
  open(<TablesPage />, { ...on(true), ...books, "GET /api/teams": () => json([team("member")]) });
  await userEvent.click(await screen.findByRole("button", { name: "Describe it" }));
  const submit = within(await screen.findByRole("dialog", { name: "Describe it" })).getByRole("button", { name: "Describe it" });
  expect(submit).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: EXAMPLES[1] }));
  expect(screen.getByLabelText("What do you want to track?")).toHaveValue(EXAMPLES[1]);
  expect(submit).toBeEnabled();
});

test("Stop keeps what is there and says so", async () => {
  let streamed: ReadableStreamDefaultController<Uint8Array> | undefined;
  const hanging = () =>
    new Response(
      new ReadableStream({
        start(controller) {
          streamed = controller;
          controller.enqueue(new TextEncoder().encode(pieces[0]));
        },
      }),
      { headers: { "content-type": "text/event-stream" } },
    );
  open(<TablesPage />, { ...on(true), ...books, "GET /api/teams": () => json([team("member")]), "POST /api/teams/t1/describe": hanging });
  await userEvent.click(await screen.findByRole("button", { name: "Describe it" }));
  await userEvent.type(await screen.findByLabelText("What do you want to track?"), "Gym");
  await userEvent.click(within(screen.getByRole("dialog", { name: "Describe it" })).getByRole("button", { name: "Describe it" }));
  await screen.findByText("Making the book Gym.");
  await userEvent.click(screen.getByRole("button", { name: "Stop" }));
  streamed?.error(new Error("The reader was stopped."));
  expect(await screen.findByText("Stopped. What was made is kept.")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a start that the limit refuses says why", async () => {
  open(<TablesPage />, {
    ...on(true),
    ...books,
    "GET /api/teams": () => json([team("member")]),
    "POST /api/teams/t1/describe": () => json({ detail: "The AI limit of 10 requests a day is used up." }, 429),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Describe it" }));
  await userEvent.type(await screen.findByLabelText("What do you want to track?"), "Gym");
  await userEvent.click(within(screen.getByRole("dialog", { name: "Describe it" })).getByRole("button", { name: "Describe it" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The AI limit of 10 requests a day is used up.");
});

test("an error in the stream is shown as its sentence", async () => {
  open(<TablesPage />, {
    ...on(true),
    ...books,
    "GET /api/teams": () => json([team("member")]),
    "POST /api/teams/t1/describe": made('event: error\ndata: {"detail":"The model did not answer."}\n\n'),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Describe it" }));
  await userEvent.type(await screen.findByLabelText("What do you want to track?"), "Gym");
  await userEvent.click(within(screen.getByRole("dialog", { name: "Describe it" })).getByRole("button", { name: "Describe it" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The model did not answer.");
  await waitFor(() => expect(router.push).not.toHaveBeenCalled());
});

test.each([
  [{ id: "b1", title: "Gym" }, "Making the book Gym."],
  [{ id: "t1", title: "Members" }, "Added the table Members."],
])("a piece reads as a sentence", (data, line) => {
  const event = line.startsWith("Making") ? "title" : "table";
  expect(sentence({ event, data } as Parameters<typeof sentence>[0])).toBe(line);
});

test.each([
  ["column", { id: "c1", ids: [], table: "t1", title: "Fee", kind: "number" }, "Added the column Fee."],
  ["view", { id: "v1", table: "t1", title: "Board", kind: "board" }, "Added the view Board."],
  ["form", { id: "f1", title: "Join" }, "Added the form Join."],
  ["rows", { table: "t1", count: 1, ids: ["r1"] }, "Added 1 example row."],
  ["rows", { table: "t1", count: 3, ids: [] }, "Added 3 example rows."],
])("a %s piece reads as %s", (event, data, line) => {
  expect(sentence({ event, data } as Parameters<typeof sentence>[0])).toBe(line);
});

test("a stream that ends before done says the connection was lost", async () => {
  open(<TablesPage />, {
    ...on(true),
    ...books,
    "GET /api/teams": () => json([team("member")]),
    "POST /api/teams/t1/describe": made(pieces[0]),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Describe it" }));
  await userEvent.type(await screen.findByLabelText("What do you want to track?"), "Gym");
  await userEvent.click(within(screen.getByRole("dialog", { name: "Describe it" })).getByRole("button", { name: "Describe it" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The connection was lost before the answer finished. Try again.");
});

test("a start with no body says the connection was lost", async () => {
  open(<TablesPage />, {
    ...on(true),
    ...books,
    "GET /api/teams": () => json([team("member")]),
    "POST /api/teams/t1/describe": () => new Response(null, { status: 200 }),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Describe it" }));
  await userEvent.type(await screen.findByLabelText("What do you want to track?"), "Gym");
  await userEvent.click(within(screen.getByRole("dialog", { name: "Describe it" })).getByRole("button", { name: "Describe it" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The connection was lost before the answer finished. Try again.");
});
