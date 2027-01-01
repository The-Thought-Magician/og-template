import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";
import { Budgets } from "@/components/money/budgets";
import type { BudgetRow } from "@/lib/api";
import { url } from "./navigation";
import { json, open } from "./server";
import { ctxOf, viewerCtx } from "./money-fixtures";
import { monthOf, monthWords, todayText } from "@/lib/money";

const BUDGETS = "GET /api/ledgers/l1/budgets?month=2027-01";
const food: BudgetRow = { category_id: "c1", title: "Food", colour: "blue", archived: false, budget: 200000, carried: 0, spent: 120000, left: 80000, near: false, over: false, budget_id: "b1", carry_over: false, from: "2027-01" };
const home: BudgetRow = { category_id: "c2", title: "Home", colour: "green", archived: false, budget: null, carried: 0, spent: 0, left: null, near: false, over: false, budget_id: null, carry_over: null, from: null };
const old: BudgetRow = { category_id: "c4", title: "Old", colour: "grey", archived: true, budget: null, carried: 0, spent: 500, left: null, near: false, over: false, budget_id: null, carry_over: null, from: null };
const listed = (rows: BudgetRow[]) => () => json({ month: "2027-01", rows });

afterEach(() => {
  url.search = "";
  vi.restoreAllMocks();
});

describe("the budgets of the month", () => {
  test("each category says its words, with a bar only when it has a budget, and a button to set or change it", async () => {
    url.search = "show=budgets&month=2027-01";
    open(<Budgets ctx={ctxOf()} />, { [BUDGETS]: listed([food, home]) });
    expect(await screen.findByRole("img", { name: /₹1,200\.00 of .*2,000\.00, .*800\.00 left/ })).toBeInTheDocument();
    expect(screen.getAllByRole("img")).toHaveLength(1);
    expect(screen.getByText("Nothing set. Spent ₹0.00.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Change the budget for Food" })).toHaveTextContent("Change");
    expect(screen.getByRole("button", { name: "Set a budget for Home" })).toHaveTextContent("Set a budget");
    expect(screen.queryByRole("form")).not.toBeInTheDocument();
  });

  test("a form opens for its own line only, starts from the saved budget, and Cancel closes it", async () => {
    url.search = "month=2027-01";
    open(<Budgets ctx={ctxOf()} />, { [BUDGETS]: listed([food, home]) });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Set a budget for Home" }));
    expect(screen.getByRole("form", { name: "Set the budget for Home" })).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "Set the budget for Food" })).not.toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Budget for Home" })).toHaveFocus();
    expect(screen.queryByRole("button", { name: "Set a budget for Home" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("form")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Set a budget for Home" })).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Change the budget for Food" }));
    expect(screen.getByRole("textbox", { name: "Budget for Food" })).toHaveValue("2000.00");
    expect(screen.getByRole("checkbox", { name: "Carry money over from earlier months" })).not.toBeChecked();
  });

  test("an archived category keeps its spending but cannot be set", async () => {
    url.search = "month=2027-01";
    open(<Budgets ctx={ctxOf()} />, { [BUDGETS]: listed([old]) });
    expect(await screen.findByText("Archived")).toBeInTheDocument();
    expect(screen.queryByRole("form")).not.toBeInTheDocument();
  });

  test("a viewer sees the bars and no form", async () => {
    url.search = "month=2027-01";
    open(<Budgets ctx={viewerCtx()} />, { [BUDGETS]: listed([food]) });
    expect(await screen.findByRole("img", { name: /left/ })).toBeInTheDocument();
    expect(screen.queryByRole("form")).not.toBeInTheDocument();
  });

  test("a ledger with no spending category says so", async () => {
    url.search = "month=2027-01";
    open(<Budgets ctx={ctxOf()} />, { [BUDGETS]: listed([]) });
    expect(await screen.findByText("No spending categories yet. Add one in Settings.")).toBeInTheDocument();
  });

  test("the budgets say Loading, and a failure is said", async () => {
    url.search = "month=2027-01";
    open(<Budgets ctx={ctxOf()} />, { [BUDGETS]: () => new Promise<Response>(() => {}) });
    expect(await screen.findByRole("status")).toHaveTextContent("Loading");
  });

  test("a failure to read the budgets is said", async () => {
    url.search = "month=2027-01";
    open(<Budgets ctx={ctxOf()} />, { [BUDGETS]: () => json({ detail: "The budgets are not there." }, 500) });
    expect(await screen.findByRole("alert")).toHaveTextContent("The budgets are not there.");
  });

  test("a month that is not in the address is the current one", async () => {
    url.search = "month=bad";
    open(<Budgets ctx={ctxOf()} />, { [`GET /api/ledgers/l1/budgets?month=${monthOf(todayText())}`]: listed([]) });
    expect(await screen.findByText("No spending categories yet. Add one in Settings.")).toBeInTheDocument();
  });
});

describe("the bars", () => {
  test("a bar over the budget says so in words and is not the only sign", async () => {
    url.search = "month=2027-01";
    open(<Budgets ctx={viewerCtx()} />, {
      [BUDGETS]: listed([
        { ...food, category_id: "c11", budget: 10000, spent: 15000, left: -5000, over: true },
        { ...food, category_id: "c12", title: "Near", budget: 10000, spent: 9000, left: 1000, near: true },
        { ...food, category_id: "c13", title: "Nothing", budget: 0, spent: 0, left: 0 },
        { ...food, category_id: "c14", title: "Spent", budget: 0, spent: 500, left: -500, over: true },
      ]),
    });
    expect(await screen.findAllByText("Over the budget.")).toHaveLength(2);
    expect(screen.getByText("Close to the budget.")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /50\.00 over/ })).toBeInTheDocument();
  });
});

describe("setting a budget", () => {
  test("a budget is saved in units with the carry, and the bars are read again", async () => {
    url.search = "month=2027-01";
    const calls = open(<Budgets ctx={ctxOf()} />, {
      [BUDGETS]: [listed([home]), listed([{ ...home, budget: 150000, left: 150000 }])],
      "POST /api/ledgers/l1/budgets": () => json({ id: "b1", category_id: "c2", month: "2027-01", amount: 150000, carry_over: true }),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Set a budget for Home" }));
    await user.type(screen.getByRole("textbox", { name: "Budget for Home" }), "1500");
    await user.click(screen.getByRole("checkbox", { name: "Carry money over from earlier months" }));
    await user.click(screen.getByRole("button", { name: "Save the budget" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved the budget for Home.");
    expect(calls.find((call) => call.route === "POST /api/ledgers/l1/budgets")?.body).toEqual({ category: "c2", month: "2027-01", amount: 150000, carry_over: true });
    await waitFor(() => expect(calls.filter((call) => call.route === BUDGETS)).toHaveLength(2));
    expect(screen.queryByRole("form")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Change the budget for Home" })).toHaveFocus();
  });

  test("an amount that is not valid is said, and nothing is sent", async () => {
    url.search = "month=2027-01";
    const calls = open(<Budgets ctx={ctxOf()} />, { [BUDGETS]: listed([home]), "POST /api/ledgers/l1/budgets": () => json({}) });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Set a budget for Home" }));
    await user.type(screen.getByRole("textbox", { name: "Budget for Home" }), "lots");
    await user.click(screen.getByRole("button", { name: "Save the budget" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Type an amount above zero, such as 2000.");
    expect(calls.some((call) => call.route === "POST /api/ledgers/l1/budgets")).toBe(false);
  });

  test("a refused budget is said and the typed amount stays", async () => {
    url.search = "month=2027-01";
    open(<Budgets ctx={ctxOf()} />, { [BUDGETS]: listed([food]), "POST /api/ledgers/l1/budgets": () => json({ detail: "The month is closed." }, 409) });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Change the budget for Food" }));
    const amount = screen.getByRole("textbox", { name: "Budget for Food" });
    await user.clear(amount);
    await user.type(amount, "900");
    await user.click(screen.getByRole("button", { name: "Save the budget" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The month is closed.");
    expect(amount).toHaveValue("900");
  });

  test("the save is off while it runs", async () => {
    url.search = "month=2027-01";
    open(<Budgets ctx={ctxOf()} />, { [BUDGETS]: listed([home]), "POST /api/ledgers/l1/budgets": () => new Promise<Response>(() => {}) });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Set a budget for Home" }));
    await user.type(screen.getByRole("textbox", { name: "Budget for Home" }), "10");
    await user.click(screen.getByRole("button", { name: "Save the budget" }));
    expect(screen.getByRole("button", { name: "Save the budget" })).toBeDisabled();
  });
});

describe("removing a budget", () => {
  test("the stored carry-over tick is shown as it was saved", async () => {
    url.search = "month=2027-01";
    open(<Budgets ctx={ctxOf()} />, { [BUDGETS]: listed([{ ...food, carry_over: true }]) });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Change the budget for Food" }));
    expect(screen.getByRole("checkbox", { name: "Carry money over from earlier months" })).toBeChecked();
  });

  test("a budget set this month is removed when the person says so", async () => {
    url.search = "month=2027-01";
    const calls = open(<Budgets ctx={ctxOf()} />, {
      [BUDGETS]: [listed([food]), listed([{ ...food, budget_id: null, budget: null, left: null }])],
      "DELETE /api/budgets/b1": () => new Response(null, { status: 204 }),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Remove this budget for Food" }));
    expect(screen.getByText("Removing it takes it away from this month and every month after it, until the next budget.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remove it" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Removed the budget for Food.");
    expect(calls.some((call) => call.route === "DELETE /api/budgets/b1")).toBe(true);
    await waitFor(() => expect(calls.filter((call) => call.route === BUDGETS)).toHaveLength(2));
    expect(screen.getByRole("button", { name: "Set a budget for Food" })).toHaveFocus();
    expect(screen.queryByRole("button", { name: "Remove this budget for Food" })).not.toBeInTheDocument();
  });

  test("a budget set for an earlier month says since when it holds", async () => {
    url.search = "month=2027-01";
    open(<Budgets ctx={ctxOf()} />, { [BUDGETS]: listed([{ ...food, from: "2026-11" }]) });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Remove this budget for Food" }));
    expect(screen.getByText(`This budget holds since ${monthWords("2026-11")}. Removing it takes it away from every month since then.`)).toBeInTheDocument();
  });

  test("keeping the budget sends nothing", async () => {
    url.search = "month=2027-01";
    const calls = open(<Budgets ctx={ctxOf()} />, { [BUDGETS]: listed([food]), "DELETE /api/budgets/b1": () => new Response(null, { status: 204 }) });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Remove this budget for Food" }));
    await user.click(screen.getByRole("button", { name: "Keep it" }));
    expect(screen.getByRole("button", { name: "Remove this budget for Food" })).toBeInTheDocument();
    expect(calls.some((call) => call.route === "DELETE /api/budgets/b1")).toBe(false);
  });

  test("a refused removal is said and the budget stays", async () => {
    url.search = "month=2027-01";
    open(<Budgets ctx={ctxOf()} />, { [BUDGETS]: listed([food]), "DELETE /api/budgets/b1": () => json({ detail: "The ledger is archived." }, 409) });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Remove this budget for Food" }));
    await user.click(screen.getByRole("button", { name: "Remove it" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The ledger is archived.");
    expect(screen.getByRole("button", { name: "Remove this budget for Food" })).toBeInTheDocument();
  });

  test("a viewer and a row with no budget see no removal", async () => {
    url.search = "month=2027-01";
    open(<Budgets ctx={viewerCtx()} />, { [BUDGETS]: listed([food, home]) });
    expect(await screen.findByRole("img", { name: /left/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove this budget for Food" })).not.toBeInTheDocument();
  });
});
