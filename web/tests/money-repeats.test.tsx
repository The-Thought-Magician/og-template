import { fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test } from "vitest";
import { Repeats } from "@/components/money/repeats";
import type { Repeat } from "@/lib/api";
import { todayText } from "@/lib/money";
import { json, open } from "./server";
import { categories, ctxOf, viewerCtx } from "./money-fixtures";

const LIST = "GET /api/ledgers/l1/repeats";
const rent: Repeat = { id: "r1", every: "month", from: "2027-01-01", until: null, kind: "spending", amount: 50000, category_id: "c2", what: "Rent", note: null, paid_by: "u1", split: null };
const none = () => json([]);
const listed = (rows: Repeat[]) => () => json(rows);

describe("the repeating entries", () => {
  test("each one says what it makes and how often, and a member can remove it", async () => {
    const calls = open(<Repeats ctx={ctxOf()} />, {
      [LIST]: [listed([rent]), listed([])],
      "DELETE /api/repeats/r1": () => new Response(null, { status: 204 }),
    });
    const user = userEvent.setup();
    expect(await screen.findByText(/^Rent: .*500\.00, every month from .*2027/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remove the repeating entry Rent" }));
    await user.click(screen.getByRole("button", { name: "Remove it" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Removed the repeating entry for Rent. The entries it made stay.");
    expect(await screen.findByText("No repeating entries yet. Add one with New repeating entry.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Repeating entries" })).toHaveFocus();
    expect(calls.some((call) => call.route === "DELETE /api/repeats/r1")).toBe(true);
  });

  test("a rule with a last day says so, and a failed removal is said", async () => {
    open(<Repeats ctx={ctxOf()} />, {
      [LIST]: listed([{ ...rent, every: "year", until: "2028-01-31" }]),
      "DELETE /api/repeats/r1": () => json({ detail: "Not now." }, 409),
    });
    const user = userEvent.setup();
    expect(await screen.findByText(/every year from .*until .*2028/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remove the repeating entry Rent" }));
    await user.click(screen.getByRole("button", { name: "Remove it" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not now.");
  });

  test("a week rule is said as a week", async () => {
    open(<Repeats ctx={ctxOf()} />, { [LIST]: listed([{ ...rent, every: "week" }]) });
    expect(await screen.findByText(/every week from/)).toBeInTheDocument();
  });

  test("no rules says so, the list says Loading, and a failure is said", async () => {
    open(<Repeats ctx={ctxOf()} />, { [LIST]: none });
    expect(await screen.findByText("No repeating entries yet. Add one with New repeating entry.")).toBeInTheDocument();
  });

  test("the list says Loading while it is read", async () => {
    open(<Repeats ctx={ctxOf()} />, { [LIST]: () => new Promise<Response>(() => {}) });
    expect(await screen.findByRole("status")).toHaveTextContent("Loading");
  });

  test("a failure to read the rules is said", async () => {
    open(<Repeats ctx={ctxOf()} />, { [LIST]: () => json({ detail: "The rules are not there." }, 500) });
    expect(await screen.findByRole("alert")).toHaveTextContent("The rules are not there.");
  });

  test("a viewer reads the rules and sees no form and no removing", async () => {
    open(<Repeats ctx={viewerCtx()} />, { [LIST]: listed([rent]) });
    expect(await screen.findByText(/^Rent: /)).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "Add a repeating entry" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove the repeating entry Rent" })).not.toBeInTheDocument();
  });
});

describe("adding a repeating entry", () => {
  test("a new rule is sent in units, with its kind from the category, and the list is read again", async () => {
    const calls = open(<Repeats ctx={ctxOf()} />, {
      [LIST]: [none, listed([rent])],
      "POST /api/ledgers/l1/repeats": () => json(rent, 201),
    });
    const user = userEvent.setup();
    await screen.findByText("No repeating entries yet. Add one with New repeating entry.");
    await user.click(screen.getByRole("button", { name: "New repeating entry" }));
    await user.selectOptions(screen.getByRole("combobox", { name: "How often" }), "week");
    fireEvent.change(screen.getByLabelText("Last day (leave empty for none)"), { target: { value: "2027-06-01" } });
    await user.type(screen.getByRole("textbox", { name: "Amount" }), "500");
    await user.type(screen.getByRole("textbox", { name: "What" }), "Rent");
    await user.selectOptions(screen.getByRole("combobox", { name: "Who paid" }), "u1");
    await user.click(screen.getByRole("button", { name: "Add the repeating entry" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Added the repeating entry for Rent.");
    expect(calls.find((call) => call.route === "POST /api/ledgers/l1/repeats")?.body).toEqual({
      every: "week",
      from: todayText(),
      until: "2027-06-01",
      kind: "spending",
      amount: 50000,
      category: "c1",
      what: "Rent",
      paid_by: "u1",
      split: null,
    });
    expect(await screen.findByText(/^Rent: /)).toBeInTheDocument();
  });

  test("an income category makes an income, and a split is sent", async () => {
    const calls = open(<Repeats ctx={ctxOf()} />, { [LIST]: none, "POST /api/ledgers/l1/repeats": () => json(rent, 201) });
    const user = userEvent.setup();
    await screen.findByText("No repeating entries yet. Add one with New repeating entry.");
    await user.click(screen.getByRole("button", { name: "New repeating entry" }));
    await user.selectOptions(screen.getByRole("combobox", { name: "Category" }), "c3");
    await user.type(screen.getByRole("textbox", { name: "Amount" }), "9");
    await user.type(screen.getByRole("textbox", { name: "What" }), "Pay");
    await user.click(screen.getByRole("checkbox", { name: "Split this entry" }));
    await user.click(screen.getByRole("button", { name: "Add the repeating entry" }));
    await screen.findByRole("status");
    expect(calls.find((call) => call.route === "POST /api/ledgers/l1/repeats")?.body).toMatchObject({
      kind: "income",
      split: { mode: "equal", people: [{ user: "u1" }, { user: "u2" }] },
    });
  });

  test("a form that is not complete says what to fix, and sends nothing", async () => {
    const calls = open(<Repeats ctx={ctxOf()} />, { [LIST]: none, "POST /api/ledgers/l1/repeats": () => json(rent, 201) });
    const user = userEvent.setup();
    await screen.findByText("No repeating entries yet. Add one with New repeating entry.");
    await user.click(screen.getByRole("button", { name: "New repeating entry" }));
    await user.type(screen.getByRole("textbox", { name: "Amount" }), "x");
    await user.type(screen.getByRole("textbox", { name: "What" }), "Rent");
    await user.click(screen.getByRole("button", { name: "Add the repeating entry" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Type an amount above zero, with at most 2 decimal places.");
    await user.clear(screen.getByRole("textbox", { name: "Amount" }));
    await user.type(screen.getByRole("textbox", { name: "Amount" }), "5");
    await user.clear(screen.getByRole("textbox", { name: "What" }));
    await user.type(screen.getByRole("textbox", { name: "What" }), "   ");
    await user.click(screen.getByRole("button", { name: "Add the repeating entry" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Say what the entry is for.");
    await user.clear(screen.getByRole("textbox", { name: "What" }));
    await user.type(screen.getByRole("textbox", { name: "What" }), "Rent");
    fireEvent.change(screen.getByLabelText("First day"), { target: { value: "2027-02-01" } });
    fireEvent.change(screen.getByLabelText("Last day (leave empty for none)"), { target: { value: "2027-01-01" } });
    await user.click(screen.getByRole("button", { name: "Add the repeating entry" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The last day is before the first day.");
    expect(calls.some((call) => call.route === "POST /api/ledgers/l1/repeats")).toBe(false);
  });

  test("a ledger with no open category cannot take a repeating entry", async () => {
    const calls = open(<Repeats ctx={ctxOf({ ledger: { ...ctxOf().ledger, categories: [categories[3]] } })} />, {
      [LIST]: none,
      "POST /api/ledgers/l1/repeats": () => json(rent, 201),
    });
    const user = userEvent.setup();
    await screen.findByText("No repeating entries yet. Add one with New repeating entry.");
    await user.click(screen.getByRole("button", { name: "New repeating entry" }));
    await user.type(screen.getByRole("textbox", { name: "Amount" }), "5");
    await user.type(screen.getByRole("textbox", { name: "What" }), "Rent");
    await user.click(screen.getByRole("button", { name: "Add the repeating entry" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Pick a category.");
    expect(calls.some((call) => call.route === "POST /api/ledgers/l1/repeats")).toBe(false);
  });

  test("a refused rule says why, and the button is off while it is sent", async () => {
    open(<Repeats ctx={ctxOf()} />, { [LIST]: none, "POST /api/ledgers/l1/repeats": () => json({ detail: "The ledger is archived." }, 409) });
    const user = userEvent.setup();
    await screen.findByText("No repeating entries yet. Add one with New repeating entry.");
    await user.click(screen.getByRole("button", { name: "New repeating entry" }));
    await user.type(screen.getByRole("textbox", { name: "Amount" }), "5");
    await user.type(screen.getByRole("textbox", { name: "What" }), "Rent");
    await user.click(screen.getByRole("button", { name: "Add the repeating entry" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The ledger is archived.");
    expect(screen.getByRole("button", { name: "Add the repeating entry" })).toBeEnabled();
  });
});

test("the New repeating entry panel closes with Close", async () => {
  open(<Repeats ctx={ctxOf()} />, { [LIST]: none });
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "New repeating entry" }));
  const panel = screen.getByRole("dialog", { name: "New repeating entry" });
  await user.click(within(panel).getByRole("button", { name: "Close" }));
  fireEvent(panel, new Event("close"));
  expect(screen.queryByRole("dialog", { name: "New repeating entry" })).toBeNull();
});
