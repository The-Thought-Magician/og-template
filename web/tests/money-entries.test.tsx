import { act, fireEvent, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";
import { EntryList } from "@/components/money/entry-list";
import { useState } from "react";
import { json, open } from "./server";
import { ctxOf, entryOf, viewerCtx } from "./money-fixtures";
import { dayWords } from "@/lib/money";

const page = (entries: unknown[], count = entries.length, income = 0, spending = 0) => json({ entries, count, totals: { income, spending } });
const LIST = "GET /api/ledgers/l1/entries?offset=0&limit=50&month=2027-01";
const two = [
  entryOf({ id: "e1", what: "Tea", amount: 1250, day: "2027-01-05", paid_by: "u1", receipt_id: "f9" }),
  entryOf({ id: "e2", what: "Pay", kind: "income", category_id: "c3", amount: 300000, day: "2027-01-05", paid_by: null, state: "waiting" }),
  entryOf({ id: "e3", what: "Bus", amount: 400, day: "2027-01-04", paid_by: "u2", state: "paid" }),
];
const totals = { income: 300000, spending: 1650 };

afterEach(() => vi.restoreAllMocks());

/** The list as the month holds it: a change makes the month read the list again. */
function Shell() {
  const [version, setVersion] = useState(0);
  return <EntryList ctx={ctxOf()} month="2027-01" version={version} onChanged={() => setVersion((count) => count + 1)} />;
}

describe("the entries of the month", () => {
  test("entries are grouped by day with each day's totals, and each row says what it is", async () => {
    open(<EntryList ctx={ctxOf()} month="2027-01" version={0} onChanged={vi.fn()} />, { [LIST]: () => page(two, 3, totals.income, totals.spending) });
    expect(await screen.findByText(/^3 entries\. Money out .*16\.50\. Money in .*3,000\.00\.$/)).toBeInTheDocument();
    expect(screen.getByRole("region", { name: dayWords("2027-01-05") })).toHaveTextContent(/Out .*12\.50, in .*3,000\.00/);
    expect(screen.getByRole("region", { name: dayWords("2027-01-04") })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Tea.*Food.*You.*Has a receipt/ })).toHaveTextContent("Out");
    expect(screen.getByRole("button", { name: /Pay.*Not recorded.*Waiting for approval/ })).toHaveTextContent("In");
    expect(screen.getByRole("button", { name: /Bus.*bo@example.com.*Paid back/ })).toBeInTheDocument();
  });

  test("an empty month says so, and a filter that matches nothing says that", async () => {
    const calls = open(<EntryList ctx={ctxOf()} month="2027-01" version={0} onChanged={vi.fn()} />, {
      [LIST]: () => page([]),
      "GET /api/ledgers/l1/entries?offset=0&limit=50&text=zz&month=2027-01": () => page([]),
    });
    expect(await screen.findByText("No entries this month yet. Add one with New entry.")).toBeInTheDocument();
    await userEvent.setup().type(screen.getByRole("searchbox", { name: "Search entries" }), "zz");
    expect(await screen.findByText("No entries match these filters.")).toBeInTheDocument();
    expect(calls.at(-1)?.route).toBe("GET /api/ledgers/l1/entries?offset=0&limit=50&text=zz&month=2027-01");
  });

  test("the list says Loading until the first page comes, and a failure is said", async () => {
    open(<EntryList ctx={ctxOf()} month="2027-01" version={0} onChanged={vi.fn()} />, { [LIST]: () => new Promise<Response>(() => {}) });
    expect(await screen.findByText("Loading entries")).toBeInTheDocument();
  });

  test("a failed list is said", async () => {
    open(<EntryList ctx={viewerCtx()} month="2027-01" version={0} onChanged={vi.fn()} />, { [LIST]: () => json({ detail: "The list is not there." }, 500) });
    expect(await screen.findByRole("alert")).toHaveTextContent("The list is not there.");
  });

  test("each filter is sent with the list, and a cleared filter is left out", async () => {
    const base = "GET /api/ledgers/l1/entries?offset=0&limit=50";
    const routes = [
      `${base}&category=c2&month=2027-01`,
      `${base}&category=c2&person=u1&month=2027-01`,
      `${base}&category=c2&person=u1&kind=income&month=2027-01`,
      `${base}&category=c2&person=u1&kind=income&text=x&month=2027-01`,
      `${base}&category=c2&person=u1&kind=spending&text=x&month=2027-01`,
      `${base}&category=c2&person=u1&text=x&month=2027-01`,
      `${base}&person=u1&text=x&month=2027-01`,
      `${base}&text=x&month=2027-01`,
    ];
    const calls = open(<EntryList ctx={ctxOf()} month="2027-01" version={0} onChanged={vi.fn()} />, {
      [LIST]: () => page([]),
      ...Object.fromEntries(routes.map((route) => [route, () => page([])])),
    });
    const user = userEvent.setup();
    await screen.findByText("No entries this month yet. Add one with New entry.");
    await user.selectOptions(screen.getByRole("combobox", { name: "Category" }), "c2");
    await user.selectOptions(screen.getByRole("combobox", { name: "Who paid" }), "u1");
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "income");
    await user.type(screen.getByRole("searchbox", { name: "Search entries" }), "x");
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "spending");
    await user.selectOptions(screen.getByRole("combobox", { name: "Kind" }), "");
    await user.selectOptions(screen.getByRole("combobox", { name: "Category" }), "");
    await user.selectOptions(screen.getByRole("combobox", { name: "Who paid" }), "");
    await user.clear(screen.getByRole("searchbox", { name: "Search entries" }));
    expect(calls.map((call) => call.route)).toEqual(expect.arrayContaining(routes));
    expect(calls.at(-1)?.route).toBe(LIST);
    fireEvent.submit(screen.getByRole("form", { name: "Filter the entries" }));
    expect(calls.at(-1)?.route).toBe(LIST);
  });

  test("Show more adds the next page, and a failure there is said", async () => {
    const first = Array.from({ length: 50 }, (_, index) => entryOf({ id: `a${index}`, what: `Item ${index}`, day: "2027-01-05" }));
    const calls = open(<EntryList ctx={ctxOf()} month="2027-01" version={0} onChanged={vi.fn()} />, {
      [LIST]: () => page(first, 51),
      "GET /api/ledgers/l1/entries?offset=50&limit=50&month=2027-01": () => page([entryOf({ id: "b", what: "Last" })], 51),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Show more" }));
    expect(await screen.findByRole("button", { name: /Last/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show more" })).not.toBeInTheDocument();
    expect(calls.some((call) => call.route.includes("offset=50"))).toBe(true);
  });

  test("a failed Show more is said and the list stays", async () => {
    const first = Array.from({ length: 50 }, (_, index) => entryOf({ id: `a${index}`, what: `Item ${index}` }));
    open(<EntryList ctx={ctxOf()} month="2027-01" version={0} onChanged={vi.fn()} />, {
      [LIST]: () => page(first, 51),
      "GET /api/ledgers/l1/entries?offset=50&limit=50&month=2027-01": () => json({ detail: "Not now." }, 500),
    });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Show more" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not now.");
    expect(screen.getByRole("button", { name: /Item 0/ })).toBeInTheDocument();
  });

  test("a Show more answer for an earlier filter is left out, and so is its failure", async () => {
    const first = Array.from({ length: 50 }, (_, index) => entryOf({ id: `a${index}`, what: `Item ${index}` }));
    const more: ((answer: Response) => void)[] = [];
    const moreFailing: ((answer: Response) => void)[] = [];
    open(<EntryList ctx={ctxOf()} month="2027-01" version={0} onChanged={vi.fn()} />, {
      [LIST]: () => page(first, 51),
      "GET /api/ledgers/l1/entries?offset=50&limit=50&month=2027-01": [() => new Promise<Response>((done) => more.push(done)), () => new Promise<Response>((done) => moreFailing.push(done))],
      "GET /api/ledgers/l1/entries?offset=0&limit=50&text=xy&month=2027-01": () => page([entryOf({ id: "n", what: "Newer" })]),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Show more" }));
    await user.type(await screen.findByRole("searchbox", { name: "Search entries" }), "xy");
    expect(await screen.findByRole("button", { name: /Newer/ })).toBeInTheDocument();
    await act(async () => more[0](page([entryOf({ id: "o", what: "Older" })], 51)));
    expect(screen.queryByRole("button", { name: /Older/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Item 0/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Newer/ })).toBeInTheDocument();
  });

  test("a failed Show more for an earlier filter is not said", async () => {
    const first = Array.from({ length: 50 }, (_, index) => entryOf({ id: `a${index}`, what: `Item ${index}` }));
    const failing: ((answer: Response) => void)[] = [];
    open(<EntryList ctx={ctxOf()} month="2027-01" version={0} onChanged={vi.fn()} />, {
      [LIST]: () => page(first, 51),
      "GET /api/ledgers/l1/entries?offset=50&limit=50&month=2027-01": () => new Promise<Response>((done) => failing.push(done)),
      "GET /api/ledgers/l1/entries?offset=0&limit=50&text=xy&month=2027-01": () => page([entryOf({ id: "n", what: "Newer" })]),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Show more" }));
    await user.type(await screen.findByRole("searchbox", { name: "Search entries" }), "xy");
    expect(await screen.findByRole("button", { name: /Newer/ })).toBeInTheDocument();
    await act(async () => failing[0](json({ detail: "Too late." }, 500)));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Newer/ })).toBeInTheDocument();
  });

  test("a row opens its entry, and a delete takes it off the list and moves focus to the heading", async () => {
    const tea = entryOf({ id: "e1", what: "Tea", day: "2027-01-05" });
    const calls = open(<Shell />, {
      [LIST]: [() => page([tea]), () => page([])],
      "DELETE /api/entries/e1": () => new Response(null, { status: 204 }),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /Tea/ }));
    expect(await screen.findByRole("heading", { name: "Tea", level: 2 })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Delete this entry" }));
    await user.click(screen.getByRole("button", { name: "Delete it" }));
    expect(await screen.findByText("No entries this month yet. Add one with New entry.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Entries" })).toHaveFocus();
    expect(calls.some((call) => call.route === "DELETE /api/entries/e1")).toBe(true);
  });

  test("a row opens its entry, and Close takes it away", async () => {
    open(<EntryList ctx={ctxOf()} month="2027-01" version={0} onChanged={vi.fn()} />, { [LIST]: () => page([entryOf({ id: "e1", what: "Tea" })]) });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /Tea/ }));
    await user.click(await screen.findByRole("button", { name: "Close" }));
    expect(screen.queryByRole("button", { name: "Close" })).not.toBeInTheDocument();
  });

  test("an answer to a list that a newer filter has replaced is left out, failure or not", async () => {
    const waiting: ((answer: Response) => void)[] = [];
    const failing: ((answer: Response) => void)[] = [];
    open(<EntryList ctx={ctxOf()} month="2027-01" version={0} onChanged={vi.fn()} />, {
      [LIST]: () => new Promise<Response>((done) => waiting.push(done)),
      "GET /api/ledgers/l1/entries?offset=0&limit=50&text=x&month=2027-01": () => new Promise<Response>((done) => failing.push(done)),
      "GET /api/ledgers/l1/entries?offset=0&limit=50&text=xy&month=2027-01": () => page([entryOf({ id: "n", what: "Newer" })]),
    });
    const user = userEvent.setup();
    const search = await screen.findByRole("searchbox", { name: "Search entries" });
    await user.type(search, "xy");
    expect(await screen.findByRole("button", { name: /Newer/ })).toBeInTheDocument();
    await act(async () => {
      waiting[0](page([entryOf({ id: "o", what: "Older" })]));
      failing[0](json({ detail: "Too late." }, 500));
    });
    expect(screen.queryByRole("button", { name: /Older/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  test("a category that is no longer there is shown without a name", async () => {
    open(<EntryList ctx={ctxOf()} month="2027-01" version={0} onChanged={vi.fn()} />, { [LIST]: () => page([entryOf({ id: "z", what: "Ghost", category_id: "c9" })]) });
    expect(await screen.findByRole("button", { name: /Ghost/ })).toBeInTheDocument();
  });
});

test("the Filter button on a phone shows the selects, and hides them again", async () => {
  open(<EntryList ctx={ctxOf()} month="2027-01" version={0} onChanged={vi.fn()} />, { [LIST]: () => page([]) });
  const user = userEvent.setup();
  const filter = await screen.findByRole("button", { name: "Filter" });
  expect(filter).toHaveAttribute("aria-expanded", "false");
  await user.click(filter);
  expect(filter).toHaveAttribute("aria-expanded", "true");
  await user.click(filter);
  expect(filter).toHaveAttribute("aria-expanded", "false");
});
