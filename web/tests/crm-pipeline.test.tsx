import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import CrmPage from "@/app/crm/[id]/page";
import { url } from "./navigation";
import { json, open } from "./server";

const on = () => json({ app_name: "Acme", insights: false, ai: false, boards: false, tables: true, meetings: false, talk: false, teams: true, payments: false, invoices: false, portal: false, files: false, free_daily_limit: 5, pro_daily_limit: 50, pro_price: null, sign_in: [], realtime: false, platforms: {}, settings: {}, connect_sites: [], crm: true });
const roles = {
  deals: "t2",
  "deals.title": "a1",
  "deals.stage": "a2",
  "deals.value": "a3",
  "deals.lost_because": "a4",
  "deals.close_day": "a5",
  "deals.won": "s4",
  "deals.lost": "s5",
};
const crm = (role = "owner", extra: Record<string, unknown> = {}) => ({ id: "c1", book_id: "b1", team_id: "t1", title: "Sales", currency: "USD", role, roles, chances: { s1: 10, s2: 30, s3: 60, s4: 100, s5: 0 }, stale_days: 14, ...extra });
const stage = (id: string, name: string, extra: Record<string, unknown> = {}) => ({ id, stage: name, count: 0, total: "0", expected: "0", stale: [], stale_count: 0, ...extra });
const stages = [stage("s1", "New", { count: 2, total: "1500.5", expected: "150.05" }), stage("s2", "Talking"), stage("s3", "Offer"), stage("s4", "Won"), stage("s5", "Lost")];
const pipeline = (extra: Record<string, unknown> = {}) => ({ stages, chances: { s1: 10, s2: 30, s3: 60, s4: 100, s5: 0 }, stale_days: 14, ...extra });
type Deal = { id: string; cells: Record<string, unknown> };
const deals: Deal[] = [
  { id: "d1", cells: { a1: "Ada deal", a2: "s1", a3: 1200.5, a4: null, a5: null } },
  { id: "d2", cells: { a1: "Bo deal", a2: "s1", a3: null, a4: null, a5: null } },
  { id: "d3", cells: { a1: "Cy deal", a2: "s2", a3: 500, a4: null, a5: null } },
];
const table = {
  id: "t2",
  title: "Deals",
  rows: 3,
  columns: [
    { id: "a1", title: "Title", kind: "text", options: {} },
    { id: "a2", title: "Stage", kind: "choice", options: {} },
    { id: "a3", title: "Value", kind: "number", options: {} },
    { id: "a4", title: "Why lost", kind: "long_text", options: {} },
    { id: "a5", title: "Close day", kind: "date", options: {} },
  ],
  views: [{ id: "v1", title: "Grid", kind: "grid", options: {}, shared: null }],
};
const book = { id: "b1", title: "Sales book", colour: "blue", archived: false, team_id: "t1", role: "owner", people: [], tables: [table] };
const query = (rows: Deal[] = deals, next: unknown = null) => () => json({ rows, total: rows.length, next });
const empty = () => new Response(null, { status: 204 });
const moved = (id: string, cells: Record<string, unknown>) => json({ id, cells }, 200);

function routes(extra: Record<string, unknown> = {}, role = "owner") {
  return {
    "GET /api/config": on,
    "GET /api/crm/c1": () => json(crm(role)),
    "GET /api/books/b1": () => json(book),
    "GET /api/crm/c1/pipeline": () => json(pipeline()),
    "POST /api/tables/t2/query": query(),
    ...extra,
  };
}

beforeEach(() => {
  url.id = "c1";
  url.search = "show=pipeline";
});

afterEach(() => {
  vi.restoreAllMocks();
});

const card = (title: string) => screen.getByRole("link", { name: title }).closest("li") as HTMLElement;

describe("the board", () => {
  test("a column for each stage, with its count, total and expected value in words", async () => {
    open(<CrmPage />, routes());
    expect(await screen.findByRole("heading", { name: /^New/ })).toBeInTheDocument();
    const column = screen.getByRole("region", { name: "Stages" }).querySelector("[data-list-id='s1']") as HTMLElement;
    expect(within(column).getByText("$1,501")).toBeInTheDocument();
    expect(within(column).getByText("$150 expected")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: /^Lost/ })).toBeInTheDocument();
  });

  test("each deal links to its record and shows its value, or says it has none", async () => {
    open(<CrmPage />, routes());
    expect(await screen.findByRole("link", { name: "Ada deal" })).toHaveAttribute("href", "/crm/c1/d1");
    expect(within(card("Ada deal")).getByText("$1,200.50")).toBeInTheDocument();
    expect(within(card("Bo deal")).getByText("No value")).toBeInTheDocument();
  });

  test("a deal with no title still has a name", async () => {
    open(<CrmPage />, routes({ "POST /api/tables/t2/query": query([{ id: "d9", cells: { a1: null, a2: "s1", a3: 5 } }]) }));
    expect(await screen.findByRole("link", { name: "Untitled deal" })).toBeInTheDocument();
  });

  test("standing too long is said in words, with each deal's days", async () => {
    open(
      <CrmPage />,
      routes({
        "GET /api/crm/c1/pipeline": () => json(pipeline({ stages: [stage("s1", "New", { stale_count: 1, stale: [{ id: "d2", name: "Bo deal", days: 20 }] }), ...stages.slice(1)] })),
      }),
    );
    expect(await screen.findByText("1 deal stood longer than 14 days.")).toBeInTheDocument();
    expect(within(card("Bo deal")).getByText("20 days here")).toBeInTheDocument();
  });

  test("a deal shows its company, its owner by initials, and a close day that has passed", async () => {
    const withOwner = [
      { id: "d4", cells: { a1: "Eve deal", a2: "s1", a3: 50, a4: null, a5: "2020-01-01", a6: "u1", a7: { rows: [{ id: "c9", name: "Acme Ltd" }], total: 1 } } },
      { id: "d5", cells: { a1: "Fay deal", a2: "s4", a3: null, a4: null, a5: "2020-01-01", a6: null, a7: null } },
    ];
    open(
      <CrmPage />,
      routes({
        "GET /api/crm/c1": () => json({ ...crm("owner"), roles: { ...roles, "deals.owner": "a6", "deals.company": "a7" } }),
        "GET /api/books/b1": () => json({ ...book, people: [{ user_id: "u1", name: "Ada Lovelace", email: "ada@example.com", role: "owner" }] }),
        "POST /api/tables/t2/query": query(withOwner),
      }),
    );
    expect(await screen.findByText("Acme Ltd")).toBeInTheDocument();
    expect(within(card("Eve deal")).getByRole("img", { name: "Owner Ada Lovelace" })).toHaveTextContent("AL");
    expect(within(card("Eve deal")).getByText(/1 Jan/)).toBeInTheDocument();
    // A won deal is not late, even with a close day that has passed; it is still shown with its day.
    expect(within(card("Fay deal")).getByText(/1 Jan/)).toBeInTheDocument();
    expect(within(card("Fay deal")).queryByRole("img")).toBeNull();
  });

  test("a deal with no stage is in the first column, which says so and counts it", async () => {
    open(<CrmPage />, routes({ "POST /api/tables/t2/query": query([...deals, { id: "d8", cells: { a1: "Dee deal", a2: null, a3: null } }]) }));
    expect(await screen.findByRole("heading", { name: "No stage" })).toBeInTheDocument();
    const column = screen.getByRole("region", { name: "Stages" }).querySelector("[data-list-id='no-stage']") as HTMLElement;
    expect(within(column).getByText("1 deal with no stage yet. Move one to a stage to count it.")).toBeInTheDocument();
    expect(within(column).getByRole("link", { name: "Dee deal" })).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Move Dee deal to" })).toHaveValue("");
  });

  test("a board with every deal staged has no No stage column", async () => {
    open(<CrmPage />, routes());
    expect(await screen.findByRole("link", { name: "Cy deal" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "No stage" })).toBeNull();
  });

  test("two deals with no stage are counted as deals, and a deal with no title moves as the deal", async () => {
    const user = userEvent.setup();
    const untitled = { id: "d7", cells: { a1: null, a2: "s1", a3: null } };
    open(
      <CrmPage />,
      routes({
        "POST /api/tables/t2/query": query([untitled, { id: "d8", cells: { a1: "Dee deal", a2: null, a3: null } }, { id: "d9", cells: { a1: "Eve deal", a2: null, a3: null } }]),
        "POST /api/tables/t2/rows/change": () => json([moved("d7", { a2: "s2" })]),
      }),
    );
    expect(await screen.findByText(/2 deals with no stage yet/)).toBeInTheDocument();
    await user.selectOptions(screen.getByRole("combobox", { name: "Move Untitled deal to" }), "s2");
    expect(await screen.findByRole("status")).toHaveTextContent("Moved the deal.");
  });

  test("the deals can be read a page at a time", async () => {
    const user = userEvent.setup();
    const calls = open(
      <CrmPage />,
      routes({
        "POST /api/tables/t2/query": [query(deals.slice(0, 1), { sort: [], position: 1, id: "d1" }), query(deals.slice(1))],
      }),
    );
    await user.click(await screen.findByRole("button", { name: "Show more deals" }));
    await waitFor(() => expect(screen.getByRole("link", { name: "Bo deal" })).toBeInTheDocument());
    expect(calls.filter((call) => call.route === "POST /api/tables/t2/query")[1].body).toEqual(expect.objectContaining({ after: { sort: [], position: 1, id: "d1" } }));
  });

  test("a failed read of the pipeline is said", async () => {
    open(<CrmPage />, routes({ "GET /api/crm/c1/pipeline": () => json({ detail: "Pipeline is not there." }, 500) }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Pipeline is not there.");
  });

  test("a book that is gone is said, and a book with no deals table too", async () => {
    url.search = "show=pipeline";
    open(<CrmPage />, routes({ "GET /api/books/b1": () => json({ detail: "Not found." }, 404) }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The book of this CRM is not there.");
  });

  test("a book without the deals table says so", async () => {
    open(<CrmPage />, routes({ "GET /api/books/b1": () => json({ ...book, tables: [] }) }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This CRM has no deals table.");
  });

  test("a failed read of the deals is said", async () => {
    open(<CrmPage />, routes({ "POST /api/tables/t2/query": () => json({ detail: "Table is not there." }, 404) }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Table is not there.");
  });
});

describe("moving a deal", () => {
  test("the choice of a stage moves the deal and says so", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes({ "POST /api/tables/t2/rows/change": () => json([moved("d1", { a2: "s2" })]) }));
    await user.selectOptions(await screen.findByRole("combobox", { name: "Move Ada deal to" }), "s2");
    expect(await screen.findByRole("status")).toHaveTextContent("Moved Ada deal.");
    expect(calls.find((call) => call.route === "POST /api/tables/t2/rows/change")?.body).toEqual({ rows: [{ id: "d1", cells: { a2: "s2" } }] });
  });

  test("a move that fails keeps the deal where it was and says why", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "POST /api/tables/t2/rows/change": () => json({ detail: "Changed meanwhile." }, 409) }));
    await user.selectOptions(await screen.findByRole("combobox", { name: "Move Ada deal to" }), "s2");
    expect(await screen.findByRole("alert")).toHaveTextContent("Changed meanwhile.");
    expect(screen.getByRole("combobox", { name: "Move Ada deal to" })).toHaveValue("s1");
  });

  test("Lost asks why first, and the reason is saved with the move", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes({ "POST /api/tables/t2/rows/change": () => json([moved("d1", { a2: "s5" })]) }));
    await user.selectOptions(await screen.findByRole("combobox", { name: "Move Ada deal to" }), "s5");
    const dialog = await screen.findByRole("dialog", { name: "Why was Ada deal lost?" });
    await user.type(within(dialog).getByRole("textbox", { name: "Reason" }), "Price too high");
    await user.click(within(dialog).getByRole("button", { name: "Mark as lost" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(calls.find((call) => call.route === "POST /api/tables/t2/rows/change")?.body).toEqual({ rows: [{ id: "d1", cells: { a2: "s5", a4: "Price too high" } }] });
  });

  test("keeping the deal closes the question and moves nothing", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes());
    await user.selectOptions(await screen.findByRole("combobox", { name: "Move Ada deal to" }), "s5");
    const dialog = await screen.findByRole("dialog", { name: "Why was Ada deal lost?" });
    await user.click(within(dialog).getByRole("button", { name: "Keep it as it was" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(calls.some((call) => call.route === "POST /api/tables/t2/rows/change")).toBe(false);
  });

  test("a reason the API refuses keeps the question open, with the reason typed", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "POST /api/tables/t2/rows/change": () => json({ detail: "Say why the deal was lost." }, 422) }));
    await user.selectOptions(await screen.findByRole("combobox", { name: "Move Ada deal to" }), "s5");
    const dialog = await screen.findByRole("dialog", { name: "Why was Ada deal lost?" });
    await user.type(within(dialog).getByRole("textbox", { name: "Reason" }), "   ");
    await user.click(within(dialog).getByRole("button", { name: "Mark as lost" }));
    expect(await within(screen.getByRole("dialog", { name: "Why was Ada deal lost?" })).findByRole("alert")).toHaveTextContent("Say why the deal was lost.");
    expect(within(screen.getByRole("dialog", { name: "Why was Ada deal lost?" })).getByRole("textbox", { name: "Reason" })).toHaveValue("   ");
  });

  test("a move by the keyboard leaves the focus on the card, in its new column", async () => {
    const user = userEvent.setup();
    const moving = [query(), query(deals.map((deal) => (deal.id === "d1" ? { ...deal, cells: { ...deal.cells, a2: "s2" } } : deal)))];
    open(<CrmPage />, routes({ "POST /api/tables/t2/rows/change": () => json([moved("d1", { a2: "s2" })]), "POST /api/tables/t2/query": moving }));
    await user.selectOptions(await screen.findByRole("combobox", { name: "Move Ada deal to" }), "s2");
    await waitFor(() => expect(screen.getByRole("combobox", { name: "Move Ada deal to" })).toHaveFocus());
    expect(screen.getByRole("combobox", { name: "Move Ada deal to" }).closest("section")).toHaveAttribute("data-list-id", "s2");
  });

  test("a move that fails leaves the focus on the card where it was", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "POST /api/tables/t2/rows/change": () => json({ detail: "Changed meanwhile." }, 409) }));
    await user.selectOptions(await screen.findByRole("combobox", { name: "Move Ada deal to" }), "s2");
    expect(await screen.findByRole("alert")).toHaveTextContent("Changed meanwhile.");
    await waitFor(() => expect(screen.getByRole("combobox", { name: "Move Ada deal to" })).toHaveFocus());
  });

  test("the focus is not taken from a control the person has gone to", async () => {
    const user = userEvent.setup();
    let release: (answer: Response) => void = () => {};
    const later = new Promise<Response>((resolve) => (release = resolve));
    open(<CrmPage />, routes({ "POST /api/tables/t2/rows/change": () => json([moved("d1", { a2: "s2" })]), "POST /api/tables/t2/query": [query(), () => later] }));
    await user.selectOptions(await screen.findByRole("combobox", { name: "Move Ada deal to" }), "s2");
    await screen.findByRole("status");
    const chance = screen.getByRole("link", { name: "Change the chances" });
    chance.focus();
    release(query(deals.map((deal) => (deal.id === "d1" ? { ...deal, cells: { ...deal.cells, a2: "s2" } } : deal)))());
    await waitFor(() => expect(screen.getByRole("link", { name: "Ada deal" })).toBeInTheDocument());
    expect(chance).toHaveFocus();
  });

  test("keeping a deal out of Lost returns the focus to its card", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes());
    await user.selectOptions(await screen.findByRole("combobox", { name: "Move Ada deal to" }), "s5");
    const dialog = await screen.findByRole("dialog", { name: "Why was Ada deal lost?" });
    await user.click(within(dialog).getByRole("button", { name: "Keep it as it was" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.getByRole("combobox", { name: "Move Ada deal to" })).toHaveFocus();
  });


  test("a deal with no title is asked about as this deal", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "POST /api/tables/t2/query": query([{ id: "d7", cells: { a1: null, a2: "s1", a3: null } }]) }));
    await user.selectOptions(await screen.findByRole("combobox", { name: "Move Untitled deal to" }), "s5");
    expect(await screen.findByRole("dialog", { name: "Why was this deal lost?" })).toBeInTheDocument();
  });

  test("a card dragged to another column moves there", async () => {
    const layout = new Map<string, DOMRect>();
    const box = (left: number, top: number, right: number, bottom: number) => ({ left, top, right, bottom, x: left, y: top, width: right - left, height: bottom - top, toJSON: () => ({}) }) as DOMRect;
    layout.set("s1", box(0, 0, 120, 400));
    layout.set("s2", box(140, 0, 260, 400));
    layout.set("d1", box(0, 40, 120, 90));
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
      return layout.get(this.getAttribute("data-card-id") ?? this.getAttribute("data-list-id") ?? "") ?? box(0, 0, 0, 0);
    });
    vi.spyOn(Element.prototype, "setPointerCapture").mockImplementation(() => {});
    const calls = open(<CrmPage />, routes({ "POST /api/tables/t2/rows/change": () => json([moved("d1", { a2: "s2" })]) }));
    const handle = await screen.findByRole("link", { name: "Ada deal" });
    fireEvent.pointerDown(handle.closest("li")!, { clientX: 10, clientY: 60, pointerId: 1, pointerType: "mouse", button: 0, isPrimary: true });
    fireEvent.pointerMove(window, { clientX: 20, clientY: 60, pointerId: 1, pointerType: "mouse" });
    fireEvent.pointerMove(window, { clientX: 150, clientY: 200, pointerId: 1, pointerType: "mouse" });
    fireEvent.pointerUp(window, { clientX: 150, clientY: 200, pointerId: 1, pointerType: "mouse" });
    await waitFor(() => expect(calls.some((call) => call.route === "POST /api/tables/t2/rows/change")).toBe(true));
    expect(calls.find((call) => call.route === "POST /api/tables/t2/rows/change")?.body).toEqual({ rows: [{ id: "d1", cells: { a2: "s2" } }] });
  });

  test("a card dropped in its own column moves nothing", async () => {
    const layout = new Map<string, DOMRect>();
    const box = (left: number, top: number, right: number, bottom: number) => ({ left, top, right, bottom, x: left, y: top, width: right - left, height: bottom - top, toJSON: () => ({}) }) as DOMRect;
    layout.set("s1", box(0, 0, 120, 400));
    layout.set("d1", box(0, 40, 120, 90));
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
      return layout.get(this.getAttribute("data-card-id") ?? this.getAttribute("data-list-id") ?? "") ?? box(0, 0, 0, 0);
    });
    vi.spyOn(Element.prototype, "setPointerCapture").mockImplementation(() => {});
    const calls = open(<CrmPage />, routes());
    const handle = await screen.findByRole("link", { name: "Ada deal" });
    fireEvent.pointerDown(handle.closest("li")!, { clientX: 10, clientY: 60, pointerId: 1, pointerType: "mouse", button: 0, isPrimary: true });
    fireEvent.pointerMove(window, { clientX: 20, clientY: 60, pointerId: 1, pointerType: "mouse" });
    fireEvent.pointerUp(window, { clientX: 20, clientY: 60, pointerId: 1, pointerType: "mouse" });
    await new Promise((done) => setTimeout(done, 0));
    expect(calls.some((call) => call.route === "POST /api/tables/t2/rows/change")).toBe(false);
  });
});

describe("who may move", () => {
  test("a viewer sees each stage as words, with no choice and no chances form", async () => {
    open(<CrmPage />, routes({}, "viewer"));
    expect(await screen.findByRole("link", { name: "Ada deal" })).toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: "Move Ada deal to" })).toBeNull();
    expect(screen.queryByRole("form", { name: "Chances and stale days" })).toBeNull();
    expect(screen.getByRole("heading", { name: /^New/ })).toBeInTheDocument();
  });

});

describe("the chances", () => {
  beforeEach(() => {
    url.search = "show=settings";
  });

  test("the pipeline leads the owner to the chances in Settings, and keeps them off the board", async () => {
    url.search = "show=pipeline";
    open(<CrmPage />, routes());
    expect(await screen.findByRole("link", { name: "Change the chances" })).toHaveAttribute("href", "/crm/c1?show=settings");
    expect(screen.queryByRole("form", { name: "Chances and stale days" })).toBeNull();
  });

  test("the owner sets each stage's chance and the stale days", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes({ "POST /api/crm/c1/pipeline": () => empty() }));
    const form = await screen.findByRole("form", { name: "Chances and stale days" });
    const talking = within(form).getByRole("textbox", { name: "Chance of Talking, per cent" });
    await user.clear(talking);
    await user.type(talking, "40");
    await user.click(within(form).getByRole("button", { name: "Save the chances" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved the chances.");
    const body = calls.find((call) => call.route === "POST /api/crm/c1/pipeline")?.body as { chances: Record<string, number>; stale_days: number };
    expect(body.chances).toEqual({ s1: 10, s2: 40, s3: 60, s4: 100, s5: 0 });
    expect(body.stale_days).toBe(14);
  });

  test("a chance that is not a whole number from 0 to 100 is refused before it is sent", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes({ "POST /api/crm/c1/pipeline": () => empty() }));
    const form = await screen.findByRole("form", { name: "Chances and stale days" });
    const talking = within(form).getByRole("textbox", { name: "Chance of Talking, per cent" });
    await user.clear(talking);
    await user.type(talking, "150");
    await user.click(within(form).getByRole("button", { name: "Save the chances" }));
    expect(within(form).getByRole("alert")).toHaveTextContent("Use whole numbers");
    expect(calls.some((call) => call.route === "POST /api/crm/c1/pipeline")).toBe(false);
  });

  test("stale days out of 1 to 365 are refused, and a failure is said", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "POST /api/crm/c1/pipeline": () => json({ detail: "Pick a stage of this pipeline." }, 422) }));
    const form = await screen.findByRole("form", { name: "Chances and stale days" });
    const days = within(form).getByRole("textbox", { name: /Days in a stage/ });
    await user.clear(days);
    await user.type(days, "0");
    await user.click(within(form).getByRole("button", { name: "Save the chances" }));
    expect(within(form).getByRole("alert")).toHaveTextContent("Use whole numbers");
    await user.clear(days);
    await user.type(days, "7");
    await user.click(within(form).getByRole("button", { name: "Save the chances" }));
    expect(await within(form).findByRole("alert")).toHaveTextContent("Pick a stage of this pipeline.");
    expect(days).toHaveValue("7");
  });

  test("a stage with no chance yet shows none, as zero", async () => {
    open(<CrmPage />, routes({ "GET /api/crm/c1/pipeline": () => json(pipeline({ stages: [...stages, stage("s6", "Later")], chances: { s1: 10 } })) }));
    expect(await screen.findByRole("textbox", { name: "Chance of Later, per cent" })).toHaveValue("0");
  });
});

describe("a deal with no stage", () => {
  const withDee = [...deals, { id: "d8", cells: { a1: "Dee deal", a2: null, a3: null } }];
  const box = (left: number, top: number, right: number, bottom: number) => ({ left, top, right, bottom, x: left, y: top, width: right - left, height: bottom - top, toJSON: () => ({}) }) as DOMRect;

  test("a choice of a stage moves it out of the first column", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes({ "POST /api/tables/t2/query": query(withDee), "POST /api/tables/t2/rows/change": () => json([moved("d8", { a2: "s2" })]) }));
    await user.selectOptions(await screen.findByRole("combobox", { name: "Move Dee deal to" }), "s2");
    expect(await screen.findByRole("status")).toHaveTextContent("Moved Dee deal.");
    expect(calls.find((call) => call.route === "POST /api/tables/t2/rows/change")?.body).toEqual({ rows: [{ id: "d8", cells: { a2: "s2" } }] });
  });

  test("a move out that fails keeps the deal in the first column and says why", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "POST /api/tables/t2/query": query(withDee), "POST /api/tables/t2/rows/change": () => json({ detail: "Changed meanwhile." }, 409) }));
    await user.selectOptions(await screen.findByRole("combobox", { name: "Move Dee deal to" }), "s2");
    expect(await screen.findByRole("alert")).toHaveTextContent("Changed meanwhile.");
    expect(screen.getByRole("combobox", { name: "Move Dee deal to" })).toHaveValue("");
  });

  test("a deal dragged into the first column moves nothing", async () => {
    const layout = new Map<string, DOMRect>();
    layout.set("s1", box(140, 0, 260, 400));
    layout.set("no-stage", box(0, 0, 120, 400));
    layout.set("d1", box(140, 40, 260, 90));
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
      return layout.get(this.getAttribute("data-card-id") ?? this.getAttribute("data-list-id") ?? "") ?? box(0, 0, 0, 0);
    });
    vi.spyOn(Element.prototype, "setPointerCapture").mockImplementation(() => {});
    const calls = open(<CrmPage />, routes({ "POST /api/tables/t2/query": query(withDee) }));
    const handle = await screen.findByRole("link", { name: "Ada deal" });
    fireEvent.pointerDown(handle.closest("li")!, { clientX: 150, clientY: 60, pointerId: 1, pointerType: "mouse", button: 0, isPrimary: true });
    fireEvent.pointerMove(window, { clientX: 160, clientY: 60, pointerId: 1, pointerType: "mouse" });
    fireEvent.pointerMove(window, { clientX: 20, clientY: 200, pointerId: 1, pointerType: "mouse" });
    fireEvent.pointerUp(window, { clientX: 20, clientY: 200, pointerId: 1, pointerType: "mouse" });
    await new Promise((done) => setTimeout(done, 0));
    expect(calls.some((call) => call.route === "POST /api/tables/t2/rows/change")).toBe(false);
  });
});
