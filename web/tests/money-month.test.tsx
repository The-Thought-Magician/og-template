import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { StrictMode } from "react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";
import { MonthSection } from "@/components/money/month";
import { monthOf, monthWords, todayText } from "@/lib/money";
import { router, url } from "./navigation";
import { json, open } from "./server";
import { ctxOf, entryOf, viewerCtx } from "./money-fixtures";

/** The quick add sits in the "New entry" panel, so it is opened first. */
async function openQuickAdd() {
  await userEvent.setup().click(await screen.findByRole("button", { name: "New entry" }));
  return screen.findByRole("button", { name: "Add it" });
}

const JANUARY = "GET /api/ledgers/l1/entries?offset=0&limit=1&month=2027-01";
const totals = (income: number, spending: number) => json({ entries: [], count: 0, totals: { income, spending } });
// The month before has no entries, so the totals have nothing to compare with.
const listed = {
  "GET /api/ledgers/l1/entries?offset=0&limit=50&month=2027-01": () => json({ entries: [], count: 0, totals: { income: 0, spending: 0 } }),
  "GET /api/ledgers/l1/entries?offset=0&limit=1&month=2026-12": () => json({ entries: [], count: 0, totals: { income: 0, spending: 0 } }),
};

afterEach(() => {
  url.search = "";
  router.push.mockClear();
  vi.restoreAllMocks();
});

describe("the month in the address", () => {
  test("the month in the address is shown, and the arrows move it through the address", async () => {
    url.search = "show=month&month=2027-01";
    open(<MonthSection ctx={viewerCtx()} />, { [JANUARY]: () => totals(0, 0), ...listed });
    expect(await screen.findByRole("heading", { name: monthWords("2027-01") })).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Next month" }));
    expect(router.push).toHaveBeenLastCalledWith("/money/l1?show=month&month=2027-02");
    await user.click(screen.getByRole("button", { name: "Previous month" }));
    expect(router.push).toHaveBeenLastCalledWith("/money/l1?show=month&month=2026-12");
  });

  test("the arrows are short words in one row, with the full names for a screen reader", async () => {
    url.search = "show=month&month=2027-01";
    open(<MonthSection ctx={viewerCtx()} />, { [JANUARY]: () => totals(0, 0), ...listed });
    const previous = await screen.findByRole("button", { name: "Previous month" });
    const next = screen.getByRole("button", { name: "Next month" });
    // The arrows are icons, so they have no words on screen; their names are said to a screen reader.
    expect(previous).not.toHaveTextContent(/\S/);
    expect(next).not.toHaveTextContent(/\S/);
    const row = previous.parentElement!;
    expect(row).toHaveClass("flex");
    expect(row).not.toHaveClass("flex-wrap");
    expect(row.children).toHaveLength(3);
    expect(row.children[1]).toHaveTextContent(monthWords("2027-01"));
    expect(row.children[2]).toBe(next);
  });

  test("a month long gone is shown as its own month, not as the current one", async () => {
    url.search = "month=1999-05";
    open(<MonthSection ctx={viewerCtx()} />, {
      "GET /api/ledgers/l1/entries?offset=0&limit=1&month=1999-05": () => totals(0, 0),
      "GET /api/ledgers/l1/entries?offset=0&limit=50&month=1999-05": () => json({ entries: [], count: 0, totals: { income: 0, spending: 0 } }),
    });
    expect(await screen.findByRole("heading", { name: monthWords("1999-05") })).toBeInTheDocument();
  });

  test("a month that is not valid falls back to the current month", async () => {
    url.search = "month=2027-13";
    const current = monthOf(todayText());
    open(<MonthSection ctx={viewerCtx()} />, {
      [`GET /api/ledgers/l1/entries?offset=0&limit=1&month=${current}`]: () => totals(0, 0),
      [`GET /api/ledgers/l1/entries?offset=0&limit=50&month=${current}`]: () => json({ entries: [], count: 0, totals: { income: 0, spending: 0 } }),
    });
    expect(await screen.findByRole("heading", { name: monthWords(current) })).toBeInTheDocument();
  });
});

describe("opening a month", () => {
  test("a member opens the month once and says what was made", async () => {
    url.search = "month=2027-01";
    const calls = open(<MonthSection ctx={ctxOf()} />, {
      "POST /api/ledgers/l1/months/2027-01/open": () => json({ made: 2 }),
      [JANUARY]: () => totals(0, 0),
      ...listed,
    });
    expect(await screen.findByText("Made 2 repeating entries for this month.")).toBeInTheDocument();
    expect(await openQuickAdd()).toBeInTheDocument();
    expect(calls.filter((call) => call.route.startsWith("POST /api/ledgers/l1/months"))).toHaveLength(1);
  });

  test("a development run of the effects opens the month once as well", async () => {
    url.search = "month=2027-01";
    const calls = open(
      <StrictMode>
        <MonthSection ctx={ctxOf()} />
      </StrictMode>,
      { "POST /api/ledgers/l1/months/2027-01/open": () => json({ made: 0 }), [JANUARY]: () => totals(0, 0), ...listed },
    );
    expect(await openQuickAdd()).toBeInTheDocument();
    expect(calls.filter((call) => call.route.startsWith("POST /api/ledgers/l1/months"))).toHaveLength(1);
  });

  test("one repeating entry is said in the singular", async () => {
    url.search = "month=2027-01";
    open(<MonthSection ctx={ctxOf()} />, { "POST /api/ledgers/l1/months/2027-01/open": () => json({ made: 1 }), [JANUARY]: () => totals(0, 0), ...listed });
    expect(await screen.findByText("Made 1 repeating entry for this month.")).toBeInTheDocument();
  });

  test("a month with nothing to make says nothing", async () => {
    url.search = "month=2027-01";
    open(<MonthSection ctx={ctxOf()} />, { "POST /api/ledgers/l1/months/2027-01/open": () => json({ made: 0 }), [JANUARY]: () => totals(0, 0), ...listed });
    await openQuickAdd();
    expect(screen.queryByText(/Made /)).not.toBeInTheDocument();
  });

  test("a failed opening is said, and the month still loads", async () => {
    url.search = "month=2027-01";
    open(<MonthSection ctx={ctxOf()} />, { "POST /api/ledgers/l1/months/2027-01/open": () => json({ detail: "Not today." }, 500), [JANUARY]: () => totals(0, 0), ...listed });
    expect(await screen.findByRole("alert")).toHaveTextContent("Not today.");
    expect(await openQuickAdd()).toBeInTheDocument();
  });

  test("a viewer reads the month without opening it, and sees no quick add", async () => {
    url.search = "month=2027-01";
    const calls = open(<MonthSection ctx={viewerCtx()} />, { [JANUARY]: () => totals(0, 0), ...listed });
    expect(await screen.findByText("Money in")).toBeInTheDocument();
    expect(calls.some((call) => call.route.includes("/months/"))).toBe(false);
    expect(screen.queryByRole("button", { name: "Add it" })).not.toBeInTheDocument();
  });

  test("the month says Loading until it is open", async () => {
    url.search = "month=2027-01";
    open(<MonthSection ctx={ctxOf()} />, { "POST /api/ledgers/l1/months/2027-01/open": () => new Promise<Response>(() => {}) });
    expect(await screen.findByRole("status")).toHaveTextContent("Loading");
  });
});

describe("adding from the month", () => {
  test("an entry added here reads the totals and the list again", async () => {
    url.search = "month=2027-01";
    const calls = open(<MonthSection ctx={ctxOf()} />, {
      "POST /api/ledgers/l1/months/2027-01/open": () => json({ made: 0 }),
      [JANUARY]: () => totals(0, 0),
      ...listed,
      "POST /api/ledgers/l1/entries": () => json(entryOf({ what: "Tea" }), 201),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "New entry" }));
    await user.type(await screen.findByRole("textbox", { name: "Amount" }), "1");
    await user.type(screen.getByRole("textbox", { name: "What" }), "Tea");
    await user.click(screen.getByRole("button", { name: "Add it" }));
    expect(await screen.findByRole("status", { name: "" })).toBeInTheDocument();
    await waitFor(() => expect(calls.filter((call) => call.route === JANUARY)).toHaveLength(2));
  });
});

describe("the totals", () => {
  test("money in, money out and what is left, in words", async () => {
    url.search = "month=2027-01";
    open(<MonthSection ctx={viewerCtx()} />, { [JANUARY]: () => totals(30000, 12500), ...listed });
    expect(await screen.findByText("Left")).toBeInTheDocument();
    expect(screen.getByText("Money in").parentElement).toHaveTextContent("300.00");
    expect(screen.getByText("Money out").parentElement).toHaveTextContent("125.00");
    expect(screen.getByText("Left").parentElement).toHaveTextContent("175.00");
  });

  test("a month spent over says over", async () => {
    url.search = "month=2027-01";
    open(<MonthSection ctx={viewerCtx()} />, { [JANUARY]: () => totals(0, 500), ...listed });
    expect(await screen.findByText("Over")).toBeInTheDocument();
  });

  test("a failed total is said", async () => {
    url.search = "month=2027-01";
    open(<MonthSection ctx={viewerCtx()} />, { [JANUARY]: () => json({ detail: "The totals are not there." }, 500), ...listed });
    // The side of the month has its own alerts when its reads are not mocked, so the totals' words are found by text.
    expect(await screen.findByText("The totals are not there.")).toBeInTheDocument();
  });

  test("the totals say Loading before they come", async () => {
    url.search = "month=2027-01";
    open(<MonthSection ctx={viewerCtx()} />, { [JANUARY]: () => new Promise<Response>(() => {}), ...listed });
    expect(await screen.findByText("Loading totals")).toBeInTheDocument();
  });
});

describe("the New entry panel", () => {
  test("closes with Close, and the month stays as it was", async () => {
    url.search = "month=2027-01";
    open(<MonthSection ctx={ctxOf()} />, { "POST /api/ledgers/l1/months/2027-01/open": () => json({ made: 0 }), [JANUARY]: () => totals(0, 0), ...listed });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "New entry" }));
    const panel = screen.getByRole("dialog", { name: "New entry" });
    await user.click(within(panel).getByRole("button", { name: "Close" }));
    fireEvent(panel, new Event("close"));
    expect(screen.queryByRole("dialog", { name: "New entry" })).toBeNull();
    expect(screen.getByRole("button", { name: "New entry" })).toBeInTheDocument();
  });
});

describe("the totals against the month before", () => {
  test("each figure says how it compares with the month before, or that it is the same", async () => {
    url.search = "month=2027-01";
    const earlier = { "GET /api/ledgers/l1/entries?offset=0&limit=1&month=2026-12": () => json({ entries: [], count: 2, totals: { income: 20000, spending: 12500 } }) };
    open(<MonthSection ctx={viewerCtx()} />, { [JANUARY]: () => totals(30000, 12500), ...listed, ...earlier });
    // Money in and what is left both rose by 100, so the words show twice.
    expect(await screen.findAllByText("₹100.00 more than December")).toHaveLength(2);
    expect(screen.getByText("Same as December")).toBeInTheDocument();
  });

  test("a figure that went down says less, and an over month says over", async () => {
    url.search = "month=2027-01";
    const earlier = { "GET /api/ledgers/l1/entries?offset=0&limit=1&month=2026-12": () => json({ entries: [], count: 1, totals: { income: 0, spending: 100 } }) };
    open(<MonthSection ctx={viewerCtx()} />, { [JANUARY]: () => totals(0, 300), ...listed, ...earlier });
    expect(await screen.findByText("Over")).toBeInTheDocument();
    expect(screen.getByText("₹2.00 more than December")).toBeInTheDocument();
    expect(screen.getByText("₹2.00 less than December")).toBeInTheDocument();
  });
});
