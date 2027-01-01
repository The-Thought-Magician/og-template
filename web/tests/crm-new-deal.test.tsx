import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test } from "vitest";
import CrmPage from "@/app/crm/[id]/page";
import { url } from "./navigation";
import { json, open } from "./server";

// The New deal panel, as the page opens it: from the head of the pipeline, from a column, and from an empty board.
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
const crm = (role = "owner") => ({ id: "c1", book_id: "b1", team_id: "t1", title: "Sales", currency: "USD", role, roles, chances: { s1: 10, s2: 30, s3: 60, s4: 100, s5: 0 }, stale_days: 14 });
const stage = (id: string, name: string, extra: Record<string, unknown> = {}) => ({ id, stage: name, count: 0, total: "0", expected: "0", stale: [], stale_count: 0, ...extra });
const stages = [stage("s1", "New"), stage("s2", "Talking"), stage("s3", "Offer"), stage("s4", "Won"), stage("s5", "Lost")];
const pipeline = () => json({ stages, chances: { s1: 10, s2: 30, s3: 60, s4: 100, s5: 0 }, stale_days: 14 });
const deals = [{ id: "d1", cells: { a1: "Ada deal", a2: "s1", a3: 1200, a4: null, a5: null } }];
const table = {
  id: "t2",
  title: "Deals",
  rows: 1,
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
const query = (rows: unknown[] = deals) => () => json({ rows, total: rows.length, next: null });
const added = () => json({}, 201);

function routes(extra: Record<string, unknown> = {}, role = "owner") {
  return {
    "GET /api/config": on,
    "GET /api/crm/c1": () => json(crm(role)),
    "GET /api/books/b1": () => json(book),
    "GET /api/crm/c1/pipeline": pipeline,
    "POST /api/tables/t2/query": query(),
    ...extra,
  };
}

beforeEach(() => {
  url.id = "c1";
  url.search = "show=pipeline";
});

async function openNewDeal(user: ReturnType<typeof userEvent.setup>, name = "New deal") {
  await user.click(await screen.findByRole("button", { name }));
  return screen.findByRole("dialog", { name: "New deal" });
}

describe("the New deal panel", () => {
  test("New deal opens the panel with the first stage, and saving adds the deal and says so", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes({ "POST /api/tables/t2/rows": added }));
    const dialog = await openNewDeal(user);
    const stageBox = within(dialog).getByRole("combobox", { name: "Stage" });
    expect(stageBox).toHaveValue("s1");
    expect(within(stageBox).getAllByRole("option").map((option) => option.textContent)).toEqual(["New", "Talking", "Offer", "Won"]);
    await user.type(within(dialog).getByRole("textbox", { name: "Title" }), "Eve deal");
    await user.type(within(dialog).getByRole("textbox", { name: "Value" }), "250");
    await user.type(within(dialog).getByLabelText("Close day"), "2027-01-05");
    await user.click(within(dialog).getByRole("button", { name: "Add deal" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "New deal" })).toBeNull());
    expect(calls.find((call) => call.route === "POST /api/tables/t2/rows")?.body).toEqual({ rows: [{ cells: { a1: "Eve deal", a2: "s1", a3: "250", a5: "2027-01-05" } }] });
    expect(await screen.findByText("Added Eve deal.")).toBeInTheDocument();
  });

  test("only the filled cells are sent, and the title is trimmed", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes({ "POST /api/tables/t2/rows": added }));
    const dialog = await openNewDeal(user);
    await user.selectOptions(within(dialog).getByRole("combobox", { name: "Stage" }), "s3");
    await user.type(within(dialog).getByRole("textbox", { name: "Title" }), "  Fay deal  ");
    await user.click(within(dialog).getByRole("button", { name: "Add deal" }));
    await waitFor(() => expect(calls.some((call) => call.route === "POST /api/tables/t2/rows")).toBe(true));
    expect(calls.find((call) => call.route === "POST /api/tables/t2/rows")?.body).toEqual({ rows: [{ cells: { a1: "Fay deal", a2: "s3" } }] });
    expect(await screen.findByText("Added Fay deal.")).toBeInTheDocument();
  });

  test("a column's plus button chooses that column's stage", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes({ "POST /api/tables/t2/rows": added }));
    await user.click(await screen.findByRole("button", { name: "New deal in Talking" }));
    const dialog = await screen.findByRole("dialog", { name: "New deal" });
    expect(within(dialog).getByRole("combobox", { name: "Stage" })).toHaveValue("s2");
    await user.type(within(dialog).getByRole("textbox", { name: "Title" }), "Gia deal");
    await user.click(within(dialog).getByRole("button", { name: "Add deal" }));
    await waitFor(() => expect(calls.some((call) => call.route === "POST /api/tables/t2/rows")).toBe(true));
    expect(calls.find((call) => call.route === "POST /api/tables/t2/rows")?.body).toEqual({ rows: [{ cells: { a1: "Gia deal", a2: "s2" } }] });
  });

  test("a failed save stays in the panel with what was typed", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "POST /api/tables/t2/rows": () => json({ detail: "Title is too long." }, 422) }));
    const dialog = await openNewDeal(user);
    await user.type(within(dialog).getByRole("textbox", { name: "Title" }), "Hal deal");
    await user.click(within(dialog).getByRole("button", { name: "Add deal" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Title is too long.");
    expect(within(dialog).getByRole("textbox", { name: "Title" })).toHaveValue("Hal deal");
    expect(within(dialog).getByRole("button", { name: "Add deal" })).toBeEnabled();
  });

  test("the stages are loading until they are read, and Add waits for them", async () => {
    const user = userEvent.setup();
    let release: (answer: Response) => void = () => {};
    const later = new Promise<Response>((resolve) => (release = resolve));
    open(<CrmPage />, routes({ "GET /api/crm/c1/pipeline": [pipeline, () => later] }));
    await user.click(await screen.findByRole("button", { name: "New deal" }));
    const dialog = await screen.findByRole("dialog", { name: "New deal" });
    expect(within(dialog).getByRole("status")).toHaveTextContent("Loading");
    expect(within(dialog).getByRole("button", { name: "Add deal" })).toBeDisabled();
    release(pipeline());
    await waitFor(() => expect(within(dialog).getByRole("button", { name: "Add deal" })).toBeEnabled());
  });

  test("a failed read of the stages is said in the panel", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "GET /api/crm/c1/pipeline": () => json({ detail: "Pipeline is not there." }, 500) }));
    const dialog = await openNewDeal(user);
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Pipeline is not there.");
    expect(within(dialog).getByRole("button", { name: "Add deal" })).toBeDisabled();
  });

  test("a pipeline with only Lost has no stage to choose", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "GET /api/crm/c1/pipeline": () => json({ stages: [stage("s5", "Lost")], chances: {}, stale_days: 14 }) }));
    const dialog = await openNewDeal(user);
    expect(within(dialog).queryAllByRole("option")).toHaveLength(0);
  });

  test("Close in the panel shuts it without adding anything", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes({ "POST /api/tables/t2/rows": added }));
    const dialog = await openNewDeal(user);
    await user.click(within(dialog).getAllByRole("button", { name: "Close" })[0]);
    expect(screen.queryByRole("dialog", { name: "New deal" })).toBeNull();
    expect(calls.some((call) => call.route === "POST /api/tables/t2/rows")).toBe(false);
  });

  test("Lost is not offered for a new deal, so it has no plus button of its own", async () => {
    open(<CrmPage />, routes());
    expect(await screen.findByRole("button", { name: "New deal in Won" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New deal in Lost" })).toBeNull();
  });

  test("a viewer has no New deal button and no plus buttons", async () => {
    open(<CrmPage />, routes({}, "viewer"));
    expect(await screen.findByRole("link", { name: "Ada deal" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New deal" })).toBeNull();
    expect(screen.queryByRole("button", { name: /^New deal in/ })).toBeNull();
  });

  test("an empty board says so and opens the panel from its own button", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "POST /api/tables/t2/query": query([]) }));
    expect(await screen.findByText("No deals yet.")).toBeInTheDocument();
    expect(screen.getAllByText("No deals")).toHaveLength(5);
    // The page's own New deal button comes first, so the empty board's is the last one.
    await user.click(screen.getAllByRole("button", { name: "New deal" }).at(-1)!);
    expect(within(await screen.findByRole("dialog", { name: "New deal" })).getByRole("combobox", { name: "Stage" })).toHaveValue("s1");
  });

  test("an empty board for a viewer says so without a button", async () => {
    open(<CrmPage />, routes({ "POST /api/tables/t2/query": query([]) }, "viewer"));
    expect(await screen.findByText("No deals yet.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New deal" })).toBeNull();
  });
});
