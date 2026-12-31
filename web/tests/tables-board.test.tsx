import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { BoardView } from "@/components/tables/board-view";
import type { Book, BookTable, TableRow, TableView } from "@/lib/api";
import { contextOf } from "@/lib/tables";
import { SessionProvider } from "@/components/session";
import { config, json, open, serve, user as me } from "./server";
import { draftOf } from "@/lib/table-filter";

const choice = (id: string, name: string) => ({ id, name, colour: "blue" });
const columns: BookTable["columns"] = [
  { id: "n1", title: "Name", kind: "text", options: {} },
  { id: "a1", title: "Amount", kind: "number", options: { decimals: 0, sign: "" } },
  { id: "s1", title: "Status", kind: "choice", options: { choices: [choice("x1", "Doing"), choice("x2", "Done")] } },
];
const table: BookTable = { id: "t1", title: "Tasks", rows: 3, columns, views: [] };
const view: TableView = { id: "v1", title: "Board", kind: "board", options: { by: "s1" }, shared: null };
const book = (role: Book["role"] = "member"): Book => ({ id: "b1", title: "Plan", colour: "blue", archived: false, team_id: "t", role, people: [], tables: [table] });
const ctx = contextOf(book(), "UTC");

const none: TableRow = { id: "r3", cells: { n1: "Plan", a1: null, s1: null } };
const doing: TableRow = { id: "r1", cells: { n1: "Write the report", a1: 12, s1: "x1" } };
const done: TableRow = { id: "r2", cells: { n1: "Ship it", a1: null, s1: "x2" } };
const later: TableRow = { id: "r4", cells: { n1: "Later", a1: null, s1: "x1" } };

// Each lane reads its own rows, in the order the lanes draw: no choice, Doing, Done, then a second page of Doing.
const answers = [
  () => json({ rows: [none], total: 1, next: null }),
  () => json({ rows: [doing], total: 2, next: { sort: [], position: 1, id: "r1" } }),
  () => json({ rows: [done], total: 1, next: null }),
  () => json({ rows: [later], total: 2, next: null }),
];

const boxes = new Map<string, DOMRect>();
const box = (left: number, top: number, right: number, bottom: number) => ({ left, top, right, bottom }) as DOMRect;

beforeEach(() => {
  boxes.clear();
  boxes.set("Lanes", box(0, 0, 800, 600));
  boxes.set("", box(0, 0, 200, 600));
  boxes.set("x1", box(220, 0, 420, 600));
  boxes.set("x2", box(440, 0, 640, 600));
  boxes.set("r3", box(10, 40, 190, 90));
  boxes.set("r1", box(230, 40, 410, 90));
  boxes.set("r2", box(450, 40, 630, 90));
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    const key = this.getAttribute("data-card-id") ?? this.getAttribute("data-list-id") ?? "Lanes";
    return boxes.get(key) as DOMRect;
  });
  // jsdom has no active pointers, so the capture is checked by its call instead.
  vi.spyOn(Element.prototype, "setPointerCapture").mockImplementation(() => {});
});

afterEach(() => {
  vi.restoreAllMocks();
});

function setup(role: Book["role"] = "member", opened = vi.fn()) {
  const act = vi.fn(async (change: () => Promise<unknown>) => {
    await change();
    return true;
  });
  const calls = open(<BoardView book={book(role)} table={table} view={view} ctx={ctx} version={0} act={act} open={opened} draft={draftOf(view)} search="" />, {
    "POST /api/tables/t1/query": answers,
    "POST /api/tables/t1/rows/change": () => json([]),
    "POST /api/rows/r1/move": () => new Response(null, { status: 204 }),
    "POST /api/rows/r2/move": () => new Response(null, { status: 204 }),
    "POST /api/rows/r4/move": () => new Response(null, { status: 204 }),
  });
  return { act, calls, user: userEvent.setup(), opened };
}

const titleOf = (title: string) => screen.findByRole("button", { name: title });
const press = (target: HTMLElement, x: number, y: number) => fireEvent.pointerDown(target, { clientX: x, clientY: y, pointerId: 1, pointerType: "mouse", button: 0, isPrimary: true });
const drag = (x: number, y: number) => fireEvent.pointerMove(window, { clientX: x, clientY: y, pointerId: 1, pointerType: "mouse" });
const release = (x: number, y: number) => fireEvent.pointerUp(window, { clientX: x, clientY: y, pointerId: 1, pointerType: "mouse" });
const settle = () => new Promise((done) => setTimeout(done, 20));
const sent = (calls: ReturnType<typeof setup>["calls"], route: string) => calls.find((call) => call.route === route);

describe("the board", () => {
  test("draws a column for each choice and one for rows with no choice, with their cards", async () => {
    setup();
    expect(await titleOf("Plan")).toBeInTheDocument();
    expect(screen.getByText("No choice")).toBeInTheDocument();
    expect(screen.getByText("Doing")).toBeInTheDocument();
    expect(screen.getByText("Done")).toBeInTheDocument();
    expect(await titleOf("Write the report")).toBeInTheDocument();
    expect(await titleOf("Ship it")).toBeInTheDocument();
    expect(screen.getAllByText("Amount")).toHaveLength(3);
    expect(screen.getByText("12")).toBeInTheDocument();
  });

  test("a card with no name is titled Untitled row", async () => {
    const nameless: TableRow = { id: "r5", cells: { n1: null, a1: null, s1: "x2" } };
    const empty = () => json({ rows: [], total: 0, next: null });
    open(<BoardView book={book()} table={table} view={view} ctx={ctx} version={0} act={vi.fn()} open={vi.fn()} draft={draftOf(view)} search="" />, {
      "POST /api/tables/t1/query": [empty, empty, () => json({ rows: [nameless], total: 1, next: null }), empty],
    });
    expect(await titleOf("Untitled row")).toBeInTheDocument();
  });

  test("a card opens its row, with the ids of the cards shown in the order drawn, for Next and Previous", async () => {
    const { opened, user } = setup();
    await titleOf("Ship it");
    await titleOf("Plan");
    await user.click(await titleOf("Write the report"));
    expect(opened).toHaveBeenCalledWith("r1", ["r3", "r1", "r2"]);
  });

  test("each column reads its rows with its choice added to the view's filter", async () => {
    const { calls } = setup();
    await titleOf("Ship it");
    const bodies = calls.filter((call) => call.route === "POST /api/tables/t1/query").map((call) => call.body as { filter: { all: unknown[] } });
    expect(bodies[0].filter.all[1]).toEqual({ column: "s1", op: "empty" });
    expect(bodies[1].filter.all[1]).toEqual({ column: "s1", op: "any_of", value: ["x1"] });
    expect(bodies[2].filter.all[1]).toEqual({ column: "s1", op: "any_of", value: ["x2"] });
  });

  test("More reads the next page of its column", async () => {
    const { calls, user } = setup();
    await user.click(await screen.findByRole("button", { name: "More" }));
    expect(await titleOf("Later")).toBeInTheDocument();
    const more = calls.filter((call) => call.route === "POST /api/tables/t1/query")[3].body as { after: unknown };
    expect(more.after).toEqual({ sort: [], position: 1, id: "r1" });
  });

  test("a viewer sees the cards and no control that changes something", async () => {
    setup("viewer");
    await titleOf("Write the report");
    expect(screen.queryByRole("button", { name: "Move Write the report" })).toBeNull();
    expect(screen.queryByText(/Drag a card/)).toBeNull();
  });

  test("a card deleted while it is dragged is not moved", async () => {
    const page = (version: number) => (
      <SessionProvider>
        <BoardView book={book()} table={table} view={view} ctx={ctx} version={version} act={vi.fn(async () => true)} open={vi.fn()} draft={draftOf(view)} search="" />
      </SessionProvider>
    );
    const calls = serve({
      "GET /api/config": () => json(config),
      "GET /api/auth/me": () => json(me),
      // The first three reads draw the lanes. After the version changes, the lanes are read again and the card is gone.
      "POST /api/tables/t1/query": [answers[0], answers[1], answers[2], answers[0], () => json({ rows: [], total: 0, next: null }), answers[2]],
      "POST /api/rows/r1/move": () => new Response(null, { status: 204 }),
    });
    const { rerender } = render(page(0));
    press(await titleOf("Write the report"), 240, 60);
    rerender(page(1));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Write the report" })).toBeNull());
    drag(500, 60);
    release(500, 60);
    // The click after a drop is swallowed for 100 ms, so the next test does not click into it.
    await new Promise((done) => setTimeout(done, 120));
    expect(sent(calls, "POST /api/rows/r1/move")).toBeUndefined();
    expect(sent(calls, "POST /api/tables/t1/rows/change")).toBeUndefined();
  });

  test("the Move form sends the new choice and then the place in the table", async () => {
    const { calls, user } = setup();
    await user.click(await screen.findByRole("button", { name: "Move Write the report" }));
    await user.selectOptions(screen.getByLabelText("Column"), "x2");
    await user.click(screen.getByRole("button", { name: "Move" }));
    await waitFor(() => expect(sent(calls, "POST /api/rows/r1/move")).toBeDefined());
    expect(sent(calls, "POST /api/tables/t1/rows/change")?.body).toEqual({ rows: [{ id: "r1", cells: { s1: "x2" } }] });
    expect(sent(calls, "POST /api/rows/r1/move")?.body).toEqual({ before: null });
  });

  test("the Position list places the card in front of a card of the column", async () => {
    const { calls, user } = setup();
    await user.click(await screen.findByRole("button", { name: "Move Write the report" }));
    await titleOf("Ship it");
    await user.selectOptions(screen.getByLabelText("Column"), "x2");
    await user.selectOptions(screen.getByLabelText("Position"), "r2");
    await user.click(screen.getByRole("button", { name: "Move" }));
    await waitFor(() => expect(sent(calls, "POST /api/rows/r1/move")).toBeDefined());
    expect(sent(calls, "POST /api/rows/r1/move")?.body).toEqual({ before: "r2" });
  });

  test("a card moved within its own column sends only the place", async () => {
    const { calls, user } = setup();
    await user.click(await screen.findByRole("button", { name: "More" }));
    await user.click(await screen.findByRole("button", { name: "Move Later" }));
    await user.selectOptions(screen.getByLabelText("Position"), "r1");
    await user.click(screen.getByRole("button", { name: "Move" }));
    await waitFor(() => expect(sent(calls, "POST /api/rows/r4/move")).toBeDefined());
    expect(sent(calls, "POST /api/rows/r4/move")?.body).toEqual({ before: "r1" });
    expect(sent(calls, "POST /api/tables/t1/rows/change")).toBeUndefined();
  });

  test("moving a card to No choice clears its choice", async () => {
    const { calls, user } = setup();
    await user.click(await screen.findByRole("button", { name: "Move Write the report" }));
    await user.selectOptions(screen.getByLabelText("Column"), "");
    await user.click(screen.getByRole("button", { name: "Move" }));
    await waitFor(() => expect(sent(calls, "POST /api/rows/r1/move")).toBeDefined());
    expect(sent(calls, "POST /api/tables/t1/rows/change")?.body).toEqual({ rows: [{ id: "r1", cells: { s1: null } }] });
  });

  test("a drag to another column changes the choice and sends the place", async () => {
    const { calls } = setup();
    press(await titleOf("Write the report"), 240, 60);
    drag(300, 60);
    drag(540, 200);
    release(540, 200);
    await waitFor(() => expect(sent(calls, "POST /api/rows/r1/move")).toBeDefined());
    expect(sent(calls, "POST /api/tables/t1/rows/change")?.body).toEqual({ rows: [{ id: "r1", cells: { s1: "x2" } }] });
    expect(sent(calls, "POST /api/rows/r1/move")?.body).toEqual({ before: null });
  });

  test("a drop where the card already is sends nothing", async () => {
    const { calls } = setup();
    press(await titleOf("Write the report"), 240, 60);
    drag(300, 60);
    drag(300, 200);
    release(300, 200);
    await settle();
    expect(sent(calls, "POST /api/rows/r1/move")).toBeUndefined();
    expect(sent(calls, "POST /api/tables/t1/rows/change")).toBeUndefined();
  });
});
