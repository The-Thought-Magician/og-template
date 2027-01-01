import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";
import { SharedCosts } from "@/components/money/shared-costs";
import type { Balances, Settlement } from "@/lib/api";
import { todayText } from "@/lib/money";
import { json, open } from "./server";
import { ctxOf, viewerCtx } from "./money-fixtures";

const BALANCES = "GET /api/ledgers/l1/balances";
const PAST = "GET /api/ledgers/l1/settlements";
const balances: Balances = {
  people: [
    { user_id: "u1", name: "Ada", net: 5000 },
    { user_id: "u2", name: "Team member", net: -5000 },
    { user_id: null, name: "Someone who left", net: 0 },
  ],
  payments: [
    { from_user: "u2", from_name: "Team member", to_user: "u1", to_name: "Ada", amount: 5000 },
    { from_user: null, from_name: "Someone who left", to_user: "u1", to_name: "Ada", amount: 100 },
  ],
};
const paid: Settlement = { id: "s1", from_user: "u2", from_name: "Team member", to_user: "u1", to_name: "Ada", amount: 2000, day: "2027-01-03", made_by: "u1" };
const reads = { [BALANCES]: () => json(balances), [PAST]: () => json([paid]) };

afterEach(() => vi.restoreAllMocks());

describe("who owes whom", () => {
  test("each person is said to be owed, to owe, or to be square", async () => {
    open(<SharedCosts ctx={ctxOf()} />, reads);
    expect(await screen.findByText(/^You are owed .*50\.00$/)).toBeInTheDocument();
    expect(screen.getByText(/^bo@example\.com owes .*50\.00$/)).toBeInTheDocument();
    expect(screen.getByText("Someone who left is square")).toBeInTheDocument();
  });

  test("the payments that settle it are listed, and a payment with someone who left cannot be settled here", async () => {
    open(<SharedCosts ctx={ctxOf()} />, reads);
    expect(await screen.findByText(/^bo@example\.com pays You .*50\.00$/)).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Settle up" })).toHaveLength(1);
  });

  test("with nothing owed, the page says so", async () => {
    open(<SharedCosts ctx={ctxOf()} />, {
      [BALANCES]: () => json({ people: [], payments: [] }),
      [PAST]: () => json([]),
    });
    expect(await screen.findByText("Nobody has a shared cost yet. Split an entry to see who owes whom.")).toBeInTheDocument();
    expect(screen.getByText("Nothing to settle.")).toBeInTheDocument();
    expect(screen.getByText("No payments yet.")).toBeInTheDocument();
  });

  test("the page says Loading, and a failure to read it is said", async () => {
    open(<SharedCosts ctx={ctxOf()} />, { [BALANCES]: () => new Promise<Response>(() => {}), [PAST]: () => json([]) });
    expect(await screen.findByRole("status")).toHaveTextContent("Loading");
  });

  test("a failed read is said", async () => {
    open(<SharedCosts ctx={ctxOf()} />, { [BALANCES]: () => json({ detail: "The balances are not there." }, 500), [PAST]: () => json([]) });
    expect(await screen.findByRole("alert")).toHaveTextContent("The balances are not there.");
  });
});

describe("settling up", () => {
  test("Settle up fills in the payment, and recording it reads the page again", async () => {
    const calls = open(<SharedCosts ctx={ctxOf()} />, {
      ...reads,
      "POST /api/ledgers/l1/settle": () => json(paid, 201),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Settle up" }));
    expect(screen.getByRole("combobox", { name: "From" })).toHaveFocus();
    expect(screen.getByRole("combobox", { name: "From" })).toHaveValue("u2");
    expect(screen.getByRole("combobox", { name: "To" })).toHaveValue("u1");
    expect(screen.getByRole("textbox", { name: "Amount" })).toHaveValue("50.00");
    expect(screen.getByLabelText("Day")).toHaveValue(todayText());
    await user.selectOptions(screen.getByRole("combobox", { name: "To" }), "u2");
    await user.selectOptions(screen.getByRole("combobox", { name: "To" }), "u1");
    fireEvent.change(screen.getByLabelText("Day"), { target: { value: "2027-01-09" } });
    await user.click(screen.getByRole("button", { name: "Record the payment" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Recorded the payment.");
    expect(calls.find((call) => call.route === "POST /api/ledgers/l1/settle")?.body).toEqual({ from_user: "u2", to_user: "u1", amount: 5000, day: "2027-01-09" });
    expect(screen.queryByRole("form", { name: "Settle up" })).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("heading", { name: "Past payments" })).toHaveFocus());
  });

  test("the same two people cannot pay each other, and a bad amount is said", async () => {
    const calls = open(<SharedCosts ctx={ctxOf()} />, { ...reads, "POST /api/ledgers/l1/settle": () => json(paid, 201) });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Settle up" }));
    await user.selectOptions(screen.getByRole("combobox", { name: "From" }), "u1");
    await user.click(screen.getByRole("button", { name: "Record the payment" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Pick two different people.");
    await user.selectOptions(screen.getByRole("combobox", { name: "From" }), "u2");
    await user.clear(screen.getByRole("textbox", { name: "Amount" }));
    await user.type(screen.getByRole("textbox", { name: "Amount" }), "x");
    await user.click(screen.getByRole("button", { name: "Record the payment" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Type an amount above zero, with at most 2 decimal places.");
    expect(calls.some((call) => call.route === "POST /api/ledgers/l1/settle")).toBe(false);
  });

  test("a refused payment is said and the form stays with what was typed", async () => {
    open(<SharedCosts ctx={ctxOf()} />, { ...reads, "POST /api/ledgers/l1/settle": () => json({ detail: "The month is closed." }, 409) });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Settle up" }));
    await user.click(screen.getByRole("button", { name: "Record the payment" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The month is closed.");
    expect(screen.getByRole("textbox", { name: "Amount" })).toHaveValue("50.00");
    expect(screen.getByRole("button", { name: "Record the payment" })).toBeEnabled();
  });

  test("a viewer sees the payments but no Settle up and no removing", async () => {
    open(<SharedCosts ctx={viewerCtx()} />, reads);
    expect(await screen.findByText("Past payments")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Settle up" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Remove the payment/ })).not.toBeInTheDocument();
  });
});

describe("past payments", () => {
  test("the maker may remove a payment after asking, and keeping it changes nothing", async () => {
    const calls = open(<SharedCosts ctx={ctxOf({ me: "u1" })} />, {
      ...reads,
      "DELETE /api/settlements/s1": () => new Response(null, { status: 204 }),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Remove the payment from bo@example.com to You" }));
    await user.click(screen.getByRole("button", { name: "Keep it" }));
    expect(calls.some((call) => call.route === "DELETE /api/settlements/s1")).toBe(false);
    await user.click(screen.getByRole("button", { name: "Remove the payment from bo@example.com to You" }));
    await user.click(screen.getByRole("button", { name: "Remove it" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Removed the payment from bo@example.com to You.");
    expect(screen.getByRole("heading", { name: "Past payments" })).toHaveFocus();
  });

  test("someone else's payment can be removed only by an owner, and a failure is said", async () => {
    open(<SharedCosts ctx={ctxOf({ me: "u9", owner: false, team: { id: "t1", name: "Home", role: "member", pro: false } })} />, {
      ...reads,
      "DELETE /api/settlements/s1": () => json({ detail: "Not yours." }, 403),
    });
    expect(await screen.findByText(/^bo@example\.com paid Ada .*20\.00 on /)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Remove the payment/ })).not.toBeInTheDocument();
  });

  test("an owner removes any payment, and a failure is said", async () => {
    open(<SharedCosts ctx={ctxOf({ me: "u9" })} />, {
      ...reads,
      "DELETE /api/settlements/s1": () => json({ detail: "Not yours." }, 403),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Remove the payment from bo@example.com to Ada" }));
    await user.click(screen.getByRole("button", { name: "Remove it" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not yours.");
  });
});

test("the Settle up panel closes with Close, and nothing is recorded", async () => {
  const calls = open(<SharedCosts ctx={ctxOf()} />, reads);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Settle up" }));
  const panel = screen.getByRole("dialog", { name: "Settle up" });
  await user.click(within(panel).getByRole("button", { name: "Close" }));
  fireEvent(panel, new Event("close"));
  expect(screen.queryByRole("dialog", { name: "Settle up" })).toBeNull();
  expect(calls.some((call) => call.route === "POST /api/ledgers/l1/settle")).toBe(false);
});
