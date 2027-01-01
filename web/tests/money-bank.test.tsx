import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";
import { BankImport } from "@/components/money/bank-import";
import type { BankLook, BankPlan } from "@/lib/api";
import { json, open } from "./server";
import { ctxOf, viewerCtx } from "./money-fixtures";

const LOOK = "POST /api/ledgers/l1/csv/look";
const IMPORT = "POST /api/ledgers/l1/csv/import";
const plan: BankPlan = { day: 0, text: 1, amount: 2, order: null, also: [], categories: {}, spending_category: "c1", income_category: "c3" };
const look: BankLook = {
  columns: [
    { title: "Date", samples: ["05/01/2027"] },
    { title: "Details", samples: ["Tea"] },
    { title: "Amount", samples: ["-12.50"] },
  ],
  rows: 3,
  plan,
  needs_order: false,
  counts: { new: 1, already_here: 1, invalid: 1 },
  lines: [
    { row: 0, day: "2027-01-05", what: "Tea", kind: "spending", amount: "-12.50", category: "c2", status: "new", problem: null },
    { row: 1, day: "2027-01-06", what: "Bus", kind: "spending", amount: "-4.00", category: null, status: "already_here", problem: null },
    { row: 2, day: null, what: "", kind: null, amount: null, category: null, status: "invalid", problem: "The amount is missing." },
  ],
};
const file = () => new File(["csv"], "bank.csv", { type: "text/csv" });

/** The plan a look or an import was sent with: four bytes of length, then the JSON plan, then the file. */
async function planSent(body: unknown): Promise<unknown> {
  const bytes = await new Promise<ArrayBuffer>((done) => {
    const reader = new FileReader();
    reader.onload = () => done(reader.result as ArrayBuffer);
    reader.readAsArrayBuffer(body as Blob);
  });
  const length = new DataView(bytes).getUint32(0);
  const text = new TextDecoder().decode(bytes.slice(4, 4 + length));
  return text === "" ? null : JSON.parse(text);
}

async function choose(user: ReturnType<typeof userEvent.setup>, chosen = file()) {
  await user.upload(await screen.findByLabelText("Bank file (CSV)"), chosen);
}

afterEach(() => vi.restoreAllMocks());

describe("choosing a bank file", () => {
  test("the file is read, the counts are said, and the columns start from the guess", async () => {
    const calls = open(<BankImport ctx={ctxOf()} />, { [LOOK]: () => json(look) });
    await choose(userEvent.setup());
    expect(await screen.findByText("3 rows: 1 new, 1 already here, 1 not valid.")).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Column of the days" })).toHaveValue("0");
    expect(screen.getByRole("combobox", { name: "Column of the text" })).toHaveValue("1");
    expect(screen.getByRole("radio", { name: "One amount column, where a minus is spending" })).toBeChecked();
    expect(await planSent(calls.find((call) => call.route === LOOK)?.body)).toEqual(null);
  });

  test("a viewer cannot pick a file", async () => {
    open(<BankImport ctx={viewerCtx()} />, { [LOOK]: () => json(look) });
    expect(await screen.findByText("Only members can import a bank file.")).toBeInTheDocument();
    expect(screen.queryByLabelText("Bank file (CSV)")).not.toBeInTheDocument();
  });

  test("the file is being read, and a file that cannot be read is said", async () => {
    open(<BankImport ctx={ctxOf()} />, { [LOOK]: () => json({ detail: "The file is too big." }, 413) });
    await choose(userEvent.setup());
    expect(await screen.findByRole("alert")).toHaveTextContent("The file is too big.");
  });

  test("while the file is read, that is said", async () => {
    open(<BankImport ctx={ctxOf()} />, { [LOOK]: () => new Promise<Response>(() => {}) });
    await choose(userEvent.setup());
    expect(await screen.findByText("Reading the file")).toBeInTheDocument();
  });

  test("no file picked sends nothing", async () => {
    const calls = open(<BankImport ctx={ctxOf()} />, { [LOOK]: () => json(look) });
    await screen.findByLabelText("Bank file (CSV)");
    const input = screen.getByLabelText("Bank file (CSV)");
    input.dispatchEvent(new Event("change", { bubbles: true }));
    expect(calls.some((call) => call.route === LOOK)).toBe(false);
  });
});

describe("the lines", () => {
  test("each line has its status in words, and a problem is said", async () => {
    open(<BankImport ctx={ctxOf()} />, { [LOOK]: () => json(look) });
    await choose(userEvent.setup());
    expect(await screen.findByRole("table", { name: "Lines of the file" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "New" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "Already here" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "Not valid. The amount is missing." })).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Category of row 1" })).toHaveValue("c2");
    expect(screen.queryByRole("combobox", { name: "Category of row 3" })).not.toBeInTheDocument();
  });

  test("a line already here is taken only when ticked, and the file is read again with it", async () => {
    const calls = open(<BankImport ctx={ctxOf()} />, { [LOOK]: [() => json(look), () => json({ ...look, counts: { new: 2, already_here: 0, invalid: 1 } })] });
    const user = userEvent.setup();
    await choose(user);
    await user.click(await screen.findByRole("checkbox", { name: "Take it anyway" }));
    await user.click(screen.getByRole("button", { name: "Look at the file again" }));
    await screen.findByText("3 rows: 2 new, 0 already here, 1 not valid.");
    const again = calls.filter((call) => call.route === LOOK).at(-1);
    expect(await planSent(again?.body)).toMatchObject({ day: 0, text: 1, amount: 2, also: [1] });
  });

  test("a line's category is sent, and a line with the default sends none", async () => {
    const calls = open(<BankImport ctx={ctxOf()} />, { [LOOK]: [() => json(look), () => json(look)] });
    const user = userEvent.setup();
    await choose(user);
    const category = await screen.findByRole("combobox", { name: "Category of row 1" });
    await user.selectOptions(category, "c1");
    await user.selectOptions(category, "");
    await user.selectOptions(category, "c1");
    await user.click(screen.getByRole("button", { name: "Look at the file again" }));
    await screen.findByText("3 rows: 1 new, 1 already here, 1 not valid.");
    expect(await planSent(calls.filter((call) => call.route === LOOK).at(-1)?.body)).toMatchObject({ categories: { "0": "c1" } });
  });

  test("a long file says that only its first lines are shown", async () => {
    open(<BankImport ctx={ctxOf()} />, { [LOOK]: () => json({ ...look, rows: 250 }) });
    await choose(userEvent.setup());
    expect(await screen.findByText("Only the first 3 lines are shown. The counts are for all 250 rows.")).toBeInTheDocument();
  });

  test("an income line gets the income categories, and a line with no category gets the default", async () => {
    open(<BankImport ctx={ctxOf()} />, {
      [LOOK]: () => json({ ...look, lines: [{ row: 0, day: "2027-01-05", what: "Pay", kind: "income", amount: "900.00", category: null, status: "new", problem: null }] }),
    });
    await choose(userEvent.setup());
    const category = await screen.findByRole("combobox", { name: "Category of row 1" });
    expect(category).toHaveValue("");
    expect(within(category).getByRole("option", { name: "Income (the default)" })).toBeInTheDocument();
    expect(within(category).getByRole("option", { name: "Pay" }).parentElement).toBeTruthy();
  });
});

describe("the small details", () => {
  test("a single row is said in the singular, a blank column and a line with no problem are shown", async () => {
    open(<BankImport ctx={ctxOf()} />, {
      [LOOK]: () =>
        json({
          ...look,
          rows: 1,
          columns: [...look.columns, { title: "Notes", samples: [] }],
          lines: [{ row: 0, day: null, what: "", kind: null, amount: null, category: null, status: "invalid", problem: null }],
          counts: { new: 0, already_here: 0, invalid: 1 },
        }),
    });
    await choose(userEvent.setup());
    expect(await screen.findByText("1 row: 0 new, 0 already here, 1 not valid.")).toBeInTheDocument();
    expect(screen.getAllByRole("option", { name: "Notes (empty)" })).toHaveLength(3);
    expect(screen.getByRole("cell", { name: "Not valid." })).toBeInTheDocument();
  });

  test("a line already here that is unticked is left out again", async () => {
    open(<BankImport ctx={ctxOf()} />, { [LOOK]: () => json(look) });
    const user = userEvent.setup();
    await choose(user);
    const take = await screen.findByRole("checkbox", { name: "Take it anyway" });
    await user.click(take);
    expect(take).toBeChecked();
    await user.click(take);
    expect(take).not.toBeChecked();
  });
});

describe("the columns", () => {
  test("a column changed is read again with the new plan", async () => {
    const calls = open(<BankImport ctx={ctxOf()} />, { [LOOK]: [() => json(look), () => json(look)] });
    const user = userEvent.setup();
    await choose(user);
    await screen.findByText("3 rows: 1 new, 1 already here, 1 not valid.");
    await user.selectOptions(screen.getByRole("combobox", { name: "Column of the text" }), "0");
    await user.selectOptions(screen.getByRole("combobox", { name: "Column of the amounts" }), "2");
    await user.selectOptions(screen.getByRole("combobox", { name: "Category for spending without one" }), "c2");
    await user.selectOptions(screen.getByRole("combobox", { name: "Category for income without one" }), "c3");
    await user.click(screen.getByRole("button", { name: "Look at the file again" }));
    await screen.findByText("3 rows: 1 new, 1 already here, 1 not valid.");
    expect(await planSent(calls.filter((call) => call.route === LOOK).at(-1)?.body)).toEqual({
      day: 0,
      text: 0,
      amount: 2,
      spending_category: "c2",
      income_category: "c3",
    });
  });

  test("money in and money out in two columns are sent as two columns", async () => {
    const calls = open(<BankImport ctx={ctxOf()} />, { [LOOK]: [() => json(look), () => json(look)] });
    const user = userEvent.setup();
    await choose(user);
    await screen.findByText("3 rows: 1 new, 1 already here, 1 not valid.");
    await user.click(screen.getByRole("radio", { name: "Money in and money out in two columns" }));
    expect(screen.queryByRole("combobox", { name: "Column of the amounts" })).not.toBeInTheDocument();
    await user.selectOptions(screen.getByRole("combobox", { name: "Column of money in" }), "2");
    await user.selectOptions(screen.getByRole("combobox", { name: "Column of money out" }), "1");
    await user.click(screen.getByRole("button", { name: "Look at the file again" }));
    await screen.findByText("3 rows: 1 new, 1 already here, 1 not valid.");
    const sent = await planSent(calls.filter((call) => call.route === LOOK).at(-1)?.body);
    expect(sent).toMatchObject({ day: 0, text: 1, in: 2, out: 1 });
    expect(sent).not.toHaveProperty("amount");
  });

  test("a plan with a column missing is said, and nothing is read", async () => {
    const calls = open(<BankImport ctx={ctxOf()} />, { [LOOK]: () => json({ ...look, plan: null }) });
    const user = userEvent.setup();
    await choose(user);
    await screen.findByRole("table", { name: "Lines of the file" });
    await user.selectOptions(screen.getByRole("combobox", { name: "Column of the days" }), "");
    await user.click(screen.getByRole("button", { name: "Look at the file again" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Pick the column of the days and the column of the text.");
    expect(calls.filter((call) => call.route === LOOK)).toHaveLength(1);
  });

  test("a failed look again is said", async () => {
    open(<BankImport ctx={ctxOf()} />, { [LOOK]: [() => json(look), () => json({ detail: "The file is not CSV." }, 422)] });
    const user = userEvent.setup();
    await choose(user);
    await screen.findByRole("table", { name: "Lines of the file" });
    await user.click(screen.getByRole("button", { name: "Look at the file again" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The file is not CSV.");
  });

  test("a file whose days need an order cannot be imported until the order is chosen", async () => {
    const calls = open(<BankImport ctx={ctxOf()} />, {
      [LOOK]: [() => json({ ...look, needs_order: true }), () => json({ ...look, needs_order: true })],
      [IMPORT]: () => json({ imported: 2, left_out: { already_here: 1, invalid: 1 } }, 201),
    });
    const user = userEvent.setup();
    await choose(user);
    await screen.findByRole("table", { name: "Lines of the file" });
    await user.click(screen.getByRole("button", { name: "Import the lines" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Say which day order the file uses.");
    expect(calls.some((call) => call.route === IMPORT)).toBe(false);
    await user.selectOptions(screen.getByRole("combobox", { name: "Day order" }), "mdy");
    await user.click(screen.getByRole("button", { name: "Import the lines" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Imported 2 lines. Left out: 1 already here, 1 not valid.");
    expect(calls.find((call) => call.route === IMPORT)).toBeDefined();
  });
});

describe("the import", () => {
  test("the lines are imported with their plan and the result is said, and the page is cleared", async () => {
    const calls = open(<BankImport ctx={ctxOf()} />, {
      [LOOK]: () => json(look),
      [IMPORT]: () => json({ imported: 1, left_out: { already_here: 1, invalid: 1 } }, 201),
    });
    const user = userEvent.setup();
    await choose(user);
    await screen.findByRole("table", { name: "Lines of the file" });
    await user.click(screen.getByRole("button", { name: "Import the lines" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Imported 1 line. Left out: 1 already here, 1 not valid.");
    expect(await planSent(calls.find((call) => call.route === IMPORT)?.body)).toEqual({ day: 0, text: 1, amount: 2, spending_category: "c1", income_category: "c3" });
    expect(screen.queryByRole("table", { name: "Lines of the file" })).not.toBeInTheDocument();
  });

  test("a failed import is said and the lines stay", async () => {
    open(<BankImport ctx={ctxOf()} />, { [LOOK]: () => json(look), [IMPORT]: () => json({ detail: "The ledger is full." }, 409) });
    const user = userEvent.setup();
    await choose(user);
    await screen.findByRole("table", { name: "Lines of the file" });
    await user.click(screen.getByRole("button", { name: "Import the lines" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The ledger is full.");
    expect(screen.getByRole("table", { name: "Lines of the file" })).toBeInTheDocument();
  });

  test("an import with a plan missing a column is refused before it is sent", async () => {
    const calls = open(<BankImport ctx={ctxOf()} />, { [LOOK]: () => json({ ...look, plan: null }), [IMPORT]: () => json({}, 201) });
    const user = userEvent.setup();
    await choose(user);
    await screen.findByRole("table", { name: "Lines of the file" });
    await user.click(screen.getByRole("radio", { name: "One amount column, where a minus is spending" }));
    await user.click(screen.getByRole("button", { name: "Import the lines" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Pick the column of the days and the column of the text.");
    expect(calls.some((call) => call.route === IMPORT)).toBe(false);
  });
});
