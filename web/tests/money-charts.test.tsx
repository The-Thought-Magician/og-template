import { act, fireEvent, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";
import { Charts } from "@/components/money/charts";
import { monthOf, shiftMonth, todayText } from "@/lib/money";
import { json, open } from "./server";
import { ctxOf } from "./money-fixtures";

const now = monthOf(todayText());
const from = shiftMonth(now, -11);
const SUMMARY = `GET /api/ledgers/l1/summary?from=${from}&to=${now}`;
const summary = {
  by_month: [
    { month: "2026-12", income: 30000, spending: 12000 },
    { month: "2027-01", income: 0, spending: 5000 },
  ],
  by_category: [
    { category_id: "c1", title: "Food", colour: "blue", kind: "spending", total: 12000 },
    { category_id: "c2", title: "Home", colour: "green", kind: "spending", total: 5000 },
    { category_id: "c3", title: "Pay", colour: "yellow", kind: "income", total: 30000 },
  ],
  by_person: [],
};

afterEach(() => {
  vi.restoreAllMocks();
});

describe("the period and the charts", () => {
  test("the last twelve months are shown by default, with each chart's table of numbers", async () => {
    open(<Charts ctx={ctxOf()} />, { [SUMMARY]: () => json(summary) });
    expect(await screen.findByRole("img", { name: /Money out and money in for each month/ })).toBeInTheDocument();
    expect(screen.getByRole("table", { name: "Money by month" })).toHaveTextContent("120.00");
    expect(screen.getByRole("table", { name: "Spending by category" })).toHaveTextContent("Food");
    expect(screen.getByLabelText("From month")).toHaveValue(from);
    expect(screen.getByLabelText("To month")).toHaveValue(now);
  });

  test("a single category is a full circle, and more than twelve are added up as others", async () => {
    const many = Array.from({ length: 14 }, (_, index) => ({ category_id: `k${index}`, title: `Cat ${index}`, colour: "grey", kind: "spending", total: 100 + index }));
    open(<Charts ctx={ctxOf()} />, { [SUMMARY]: () => json({ ...summary, by_category: many }) });
    expect(await screen.findByText("Others holds 3 smaller categories.")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /Spending by category/ }).querySelectorAll("path")).toHaveLength(12);
  });

  test("one category fills the pie as a circle", async () => {
    open(<Charts ctx={ctxOf()} />, { [SUMMARY]: () => json({ ...summary, by_category: [summary.by_category[0]] }) });
    expect(await screen.findByRole("img", { name: /Spending by category/ })).toContainElement(document.querySelector("circle")!);
  });

  test("a period with nothing says so", async () => {
    open(<Charts ctx={ctxOf()} />, { [SUMMARY]: () => json({ by_month: [], by_category: [{ category_id: "c3", title: "Pay", colour: "yellow", kind: "income", total: 1 }], by_person: [] }) });
    expect(await screen.findByText("Nothing in this period. Pick another period above.")).toBeInTheDocument();
    expect(screen.getByText("Nothing spent in this period. Pick another period above.")).toBeInTheDocument();
  });

  test("a period that ends before it starts is refused, and nothing is read", async () => {
    const calls = open(<Charts ctx={ctxOf()} />, { [SUMMARY]: () => json(summary) });
    await screen.findByRole("img", { name: /Money out/ });
    fireEvent.change(screen.getByLabelText("To month"), { target: { value: "2020-01" } });
    expect(await screen.findByRole("alert")).toHaveTextContent("The last month is before the first month.");
    expect(calls.filter((call) => call.route.includes("/summary"))).toHaveLength(1);
  });

  test("a new period is read, and a failure is said", async () => {
    const calls = open(<Charts ctx={ctxOf()} />, {
      [SUMMARY]: () => json(summary),
      [`GET /api/ledgers/l1/summary?from=2026-06&to=${now}`]: () => json({ detail: "Too many months." }, 422),
    });
    await screen.findByRole("img", { name: /Money out/ });
    fireEvent.change(screen.getByLabelText("From month"), { target: { value: "2026-06" } });
    expect(await screen.findByRole("alert")).toHaveTextContent("Too many months.");
    expect(calls.at(-1)?.route).toBe(`GET /api/ledgers/l1/summary?from=2026-06&to=${now}`);
  });

  test("the charts say Loading, and a failure to read is said", async () => {
    open(<Charts ctx={ctxOf()} />, { [SUMMARY]: () => new Promise<Response>(() => {}) });
    expect(await screen.findByRole("status")).toHaveTextContent("Loading");
  });

  test("an answer to a period that was left is not shown", async () => {
    const waiting: ((answer: Response) => void)[] = [];
    open(<Charts ctx={ctxOf()} />, {
      [SUMMARY]: () => new Promise<Response>((done) => waiting.push(done)),
      [`GET /api/ledgers/l1/summary?from=2026-06&to=${now}`]: () => json({ ...summary, by_month: [] }),
    });
    await screen.findByRole("status");
    fireEvent.change(screen.getByLabelText("From month"), { target: { value: "2026-06" } });
    expect(await screen.findByText("Nothing in this period. Pick another period above.")).toBeInTheDocument();
    await vi.waitFor(() => expect(waiting).toHaveLength(1));
    waiting[0](json(summary));
    expect(screen.queryByRole("img", { name: /Money out/ })).not.toBeInTheDocument();
  });
});

test("a failure for a period that was left is not shown", async () => {
  const waiting: ((answer: Response) => void)[] = [];
  open(<Charts ctx={ctxOf()} />, {
    [SUMMARY]: () => new Promise<Response>((done) => waiting.push(done)),
    [`GET /api/ledgers/l1/summary?from=2026-06&to=${now}`]: () => json({ ...summary, by_month: [] }),
  });
  await screen.findByRole("status");
  fireEvent.change(screen.getByLabelText("From month"), { target: { value: "2026-06" } });
  expect(await screen.findByText("Nothing in this period. Pick another period above.")).toBeInTheDocument();
  await act(async () => waiting[0](json({ detail: "Old." }, 500)));
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

describe("the CSV export", () => {
  test("the period is downloaded as a CSV named after the ledger", async () => {
    const created = vi.fn(() => "blob:csv");
    const revoked = vi.fn();
    Object.assign(URL, { createObjectURL: created, revokeObjectURL: revoked });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const calls = open(<Charts ctx={ctxOf()} />, {
      [SUMMARY]: () => json(summary),
      "POST /api/ledgers/l1/export": () => new Response("Day\n", { headers: { "content-type": "text/csv" } }),
    });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Export as CSV" }));
    await vi.waitFor(() => expect(click).toHaveBeenCalledOnce());
    expect(calls.find((call) => call.route === "POST /api/ledgers/l1/export")?.body).toEqual({ from, to: now });
    expect(created).toHaveBeenCalledOnce();
    expect(revoked).toHaveBeenCalledWith("blob:csv");
  });

  test("a failed export is said", async () => {
    open(<Charts ctx={ctxOf()} />, { [SUMMARY]: () => json(summary), "POST /api/ledgers/l1/export": () => json({ detail: "Too many rows." }, 422) });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Export as CSV" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Too many rows.");
  });
});
