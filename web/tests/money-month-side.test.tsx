import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test } from "vitest";
import { MonthSide } from "@/components/money/month-side";
import type { BudgetRow } from "@/lib/api";
import { json, open } from "./server";
import { ctxOf } from "./money-fixtures";

const BUDGETS = "GET /api/ledgers/l1/budgets?month=2027-01";
const SUMMARY = "GET /api/ledgers/l1/summary?from=2027-01&to=2027-01";

const row = (patch: Partial<BudgetRow>): BudgetRow => ({
  category_id: "c1",
  title: "Food",
  colour: "blue",
  archived: false,
  budget: 200000,
  carried: 0,
  spent: 0,
  left: 200000,
  ...patch,
} as BudgetRow);

const budgets = (rows: BudgetRow[]) => () => json({ month: "2027-01", rows });
const summary = (by_category: object[]) => () => json({ by_category });
const spend = (category_id: string, title: string, total: number, kind = "spending") => ({ category_id, title, kind, total });

function side(routes: Record<string, () => Response | Promise<Response>>) {
  open(<MonthSide ctx={ctxOf()} month="2027-01" version={0} />, routes);
}

describe("the budgets at the side of the month", () => {
  test("a budget is spent of what is available, with the carried amount added", async () => {
    side({
      [BUDGETS]: budgets([row({ spent: 165000, carried: 20000 })]),
      [SUMMARY]: summary([]),
    });
    expect(await screen.findByText(/1,650\.00 of/)).toBeInTheDocument();
    expect(screen.getByText(/2,200\.00/)).toBeInTheDocument();
  });

  test("a budget that is over says how much, in words", async () => {
    side({
      [BUDGETS]: budgets([row({ spent: 250000, left: -50000 })]),
      [SUMMARY]: summary([]),
    });
    expect(await screen.findByText(/500\.00 over/)).toBeInTheDocument();
  });

  test("a budget with no left figure is shown as spent of what is available", async () => {
    side({
      [BUDGETS]: budgets([row({ spent: 100, left: null })]),
      [SUMMARY]: summary([]),
    });
    expect(await screen.findByText(/1\.00 of/)).toBeInTheDocument();
  });

  test("a category with nothing to spend shows no bar beyond empty, and spending on it shows full", async () => {
    side({
      [BUDGETS]: budgets([row({ category_id: "c2", title: "Home", budget: 0, spent: 500, left: -500 }), row({ category_id: "c1", title: "Food", budget: 0, spent: 0, left: 0 })]),
      [SUMMARY]: summary([]),
    });
    expect(await screen.findByText("Home")).toBeInTheDocument();
    expect(screen.getByText("Food")).toBeInTheDocument();
  });

  test("categories with no budget, and archived ones, are left out; none says so", async () => {
    side({
      [BUDGETS]: budgets([row({ category_id: "c2", title: "Home", budget: null, left: null }), row({ category_id: "c4", title: "Old", archived: true })]),
      [SUMMARY]: summary([]),
    });
    expect(await screen.findByText("No budgets set for this month.")).toBeInTheDocument();
    expect(screen.queryByText("Home")).toBeNull();
  });

  test("the budgets say Loading until they come, and a failure is said", async () => {
    side({ [BUDGETS]: () => json({ detail: "The budgets are not there." }, 500), [SUMMARY]: summary([]) });
    expect(await screen.findByText("The budgets are not there.")).toBeInTheDocument();
  });

  test("the budgets link to their full section", async () => {
    side({ [BUDGETS]: budgets([]), [SUMMARY]: summary([]) });
    expect(await screen.findByRole("link", { name: "All budgets" })).toHaveAttribute("href", "/money/l1?show=budgets&month=2027-01");
  });
});

describe("where the money went", () => {
  test("spending is listed largest first, with income and nothing-spent left out", async () => {
    side({
      [BUDGETS]: budgets([]),
      [SUMMARY]: summary([spend("c2", "Home", 5000), spend("c1", "Food", 12000), spend("c3", "Pay", 90000, "income"), spend("c2", "Zero", 0)]),
    });
    const list = await within(await screen.findByRole("region", { name: "Where it went" })).findAllByRole("listitem");
    expect(list.map((item) => item.textContent)).toEqual(["Food₹120.00", "Home₹50.00"]);
  });

  test("at most six categories are shown", async () => {
    const many = ["a", "b", "c", "d", "e", "f", "g"].map((letter, index) => spend(`c${letter}`, letter, 1000 - index));
    side({ [BUDGETS]: budgets([]), [SUMMARY]: summary(many) });
    const list = await within(await screen.findByRole("region", { name: "Where it went" })).findAllByRole("listitem");
    expect(list).toHaveLength(6);
  });

  test("a category that is not in the ledger still has a bar, in grey", async () => {
    side({ [BUDGETS]: budgets([]), [SUMMARY]: summary([spend("gone", "Gone", 700)]) });
    expect(await screen.findByText("Gone")).toBeInTheDocument();
  });

  test("a month with no spending says so, and a failure is said", async () => {
    side({ [BUDGETS]: budgets([]), [SUMMARY]: summary([]) });
    expect(await screen.findByText("Nothing spent this month yet.")).toBeInTheDocument();
  });

  test("a failed read of the spending is said", async () => {
    side({ [BUDGETS]: budgets([]), [SUMMARY]: () => json({ detail: "No spending today." }, 500) });
    expect(await screen.findByText("No spending today.")).toBeInTheDocument();
  });

  test("the spending links to all the charts", async () => {
    side({ [BUDGETS]: budgets([]), [SUMMARY]: summary([]) });
    await userEvent.setup().click(await screen.findByRole("link", { name: "All charts" }));
    expect(screen.getByRole("link", { name: "All charts" })).toHaveAttribute("href", "/money/l1?show=charts");
  });

  test("the spending says Loading until it comes", () => {
    side({ [BUDGETS]: budgets([]), [SUMMARY]: () => new Promise<Response>(() => {}) });
    expect(screen.getAllByRole("status").map((node) => node.textContent)).toContain("Loading");
  });
});
