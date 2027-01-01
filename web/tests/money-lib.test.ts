import { afterEach, describe, expect, test, vi } from "vitest";
import type { BudgetRow, Entry, EntryIn, Person } from "@/lib/api";
import * as files from "@/lib/files";
import {
  amountText,
  budgetNote,
  budgetWords,
  leftToShare,
  removeBudgetQuestion,
  sharingWords,
  changesOf,
  currencyCode,
  draftPatch,
  dayWords,
  emptyForm,
  personName,
  entriesQuery,
  entryIn,
  formEntry,
  formOf,
  groupByDay,
  kindOf,
  ledgerContext,
  monthOf,
  monthWords,
  moneyWords,
  parseAmount,
  parseUnits,
  mappingOf,
  payerName,
  planOf,
  safeLink,
  sendReceipt,
  shiftMonth,
  splitOf,
  todayText,
  totalsOf,
  validMonth,
} from "@/lib/money";
import { json, serve } from "./server";
import { entryOf } from "./money-fixtures";

afterEach(() => {
  vi.restoreAllMocks();
});

const entry = (patch: Partial<Entry>): Entry => ({
  id: "e1",
  kind: "spending",
  amount: 100,
  day: "2027-01-05",
  category_id: "c1",
  what: "Tea",
  note: null,
  paid_by: null,
  made_by: null,
  receipt_id: null,
  source: "hand",
  state: "ok",
  claimed_by: null,
  claim_reason: null,
  shares: [],
  ...patch,
});

const row: BudgetRow = { category_id: "c1", title: "Food", colour: "blue", archived: false, budget: 2000, carried: 0, spent: 1200, left: 800, near: false, over: false, budget_id: "b1", carry_over: false, from: "2027-01" };

describe("money typed and shown", () => {
  test("a currency code is three capital letters", () => {
    expect(currencyCode(" inr ")).toBe("INR");
    expect(currencyCode("IN")).toBeNull();
    expect(currencyCode("US1")).toBeNull();
  });

  test("typed money becomes whole units with the ledger's places", () => {
    expect(parseAmount("12.5", 2)).toBe(1250);
    expect(parseAmount(" 1,200.50 ", 2)).toBe(120050);
    expect(parseAmount(".5", 2)).toBe(50);
    expect(parseAmount("007", 0)).toBe(7);
    expect(parseAmount("1000000000000000", 0)).toBe(1e15);
  });

  test("typed money that is not an amount is refused", () => {
    expect(parseAmount("abc", 2)).toBeNull();
    expect(parseAmount("", 2)).toBeNull();
    expect(parseAmount(".", 2)).toBeNull();
    expect(parseAmount("1.234", 2)).toBeNull();
    expect(parseAmount("12345678901234567", 0)).toBeNull();
    expect(parseAmount("0.00", 2)).toBeNull();
    expect(parseAmount("1000000000000001", 0)).toBeNull();
  });

  test("a share may be zero, and still not a float or an empty text", () => {
    expect(parseUnits("0", 2)).toBe(0);
    expect(parseUnits(" 0.00 ", 2)).toBe(0);
    expect(parseUnits("0.001", 2)).toBeNull();
    expect(parseUnits("", 2)).toBeNull();
    expect(parseUnits("1000000000000001", 0)).toBeNull();
  });

  test("units go back to text with the point in place", () => {
    expect(amountText(1250, 2)).toBe("12.50");
    expect(amountText(5, 2)).toBe("0.05");
    expect(amountText(1200, 0)).toBe("1200");
  });

  test("money in words uses the currency and its places", () => {
    expect(moneyWords(120000, "INR", 2)).toMatch(/1,200\.00/);
    expect(moneyWords(1200, "JPY", 0)).toMatch(/1,200/);
  });
});

describe("months and days", () => {
  test("today is the person's own day", () => {
    expect(todayText(new Date(2027, 0, 5, 12))).toBe("2027-01-05");
    expect(todayText(new Date(2027, 11, 31, 23))).toBe("2027-12-31");
    expect(todayText()).toMatch(/^\d{4}-\d{2}-\d{2}$/);
  });

  test("a month in the address is checked", () => {
    expect(validMonth("2027-01")).toBe(true);
    expect(validMonth("2027-13")).toBe(false);
    expect(validMonth(null)).toBe(false);
    expect(monthOf("2027-01-20")).toBe("2027-01");
  });

  test("months move by whole months across years", () => {
    expect(shiftMonth("2027-01", -1)).toBe("2026-12");
    expect(shiftMonth("2027-12", 1)).toBe("2028-01");
    expect(shiftMonth("2027-01", 13)).toBe("2028-02");
  });

  test("a month and a day are said in words, in UTC", () => {
    expect(monthWords("2027-01")).toContain("2027");
    expect(dayWords("2027-01-01")).toContain("2027");
  });
});

describe("the lists", () => {
  test("the query has only the filters that are set", () => {
    expect(entriesQuery({ month: "2027-01", category: "", text: "tea" }, 50)).toBe("offset=50&limit=50&month=2027-01&text=tea");
    expect(entriesQuery({}, 0, 1)).toBe("offset=0&limit=1");
  });

  test("entries group into runs of one day", () => {
    const groups = groupByDay([entry({ id: "a", day: "2027-01-05" }), entry({ id: "b", day: "2027-01-05" }), entry({ id: "c", day: "2027-01-04" })]);
    expect(groups.map((group) => [group.day, group.entries.length])).toEqual([
      ["2027-01-05", 2],
      ["2027-01-04", 1],
    ]);
  });

  test("a day's totals say what went out and what came in", () => {
    expect(totalsOf([entry({ amount: 100 }), entry({ kind: "income", amount: 30 }), entry({ amount: 5 })])).toEqual({ out: 105, in: 30 });
  });

  test("a person is named by the name, else the email", () => {
    expect(personName({ name: "Ada", email: "ada@example.com" })).toBe("Ada");
    expect(personName({ name: null, email: "bo@example.com" })).toBe("bo@example.com");
  });

  test("who paid is named, or said to be not recorded or gone", () => {
    const people: Person[] = [
      { user_id: "u1", name: "Ada", email: "ada@example.com", role: "owner" },
      { user_id: "u2", name: null, email: "bo@example.com", role: "member" },
    ];
    expect(payerName(people, null)).toBe("Not recorded");
    expect(payerName(people, "u1")).toBe("Ada");
    expect(payerName(people, "u2")).toBe("bo@example.com");
    expect(payerName(people, "u1", "u1")).toBe("You");
    expect(payerName(people, "u9")).toBe("Someone who left");
  });

  test("a category's kind is found, or unknown", () => {
    const categories = [{ id: "c1", kind: "spending" as const }];
    expect(kindOf(categories, "c1")).toBe("spending");
    expect(kindOf(categories, "c9")).toBeNull();
  });
});

describe("budgets in words", () => {
  test("a budget says what is spent, of what, and what is left", () => {
    expect(budgetWords(row, "JPY", 0)).toMatch(/1,200 of .*2,000, .*800 left/);
  });

  test("carried money is part of what is available", () => {
    expect(budgetWords({ ...row, carried: 500, spent: 2300, left: 200 }, "JPY", 0)).toMatch(/2,300 of .*2,500, .*200 left/);
  });

  test("what is left to share is worked out for exact amounts only", () => {
    expect(leftToShare(null, 100)).toBeNull();
    expect(leftToShare({ mode: "equal", people: [{ user: "u1" }] }, 100)).toBeNull();
    expect(leftToShare({ mode: "exact", people: [{ user: "u1", value: 70 }, { user: "u2", value: null }] }, 100)).toBe(30);
    expect(sharingWords(30, "INR", 2)).toBe(`${moneyWords(30, "INR", 2)} still to share.`);
    expect(sharingWords(-30, "INR", 2)).toBe(`${moneyWords(30, "INR", 2)} too many to share.`);
    expect(sharingWords(0, "INR", 2)).toBe("The shares add up to the whole amount.");
  });

  test("removing a budget says since when it holds when it was set for an earlier month", () => {
    expect(removeBudgetQuestion(row, "2027-01")).toBe("Removing it takes it away from this month and every month after it, until the next budget.");
    const earlier = { ...row, from: "2026-11" };
    expect(removeBudgetQuestion(earlier, "2027-01")).toBe(`This budget holds since ${monthWords("2026-11")}. Removing it takes it away from every month since then.`);
  });

  test("over the budget is said as over", () => {
    expect(budgetWords({ ...row, spent: 2300, left: -300, over: true }, "JPY", 0)).toMatch(/300 over/);
  });

  test("a category with no budget says what was spent", () => {
    expect(budgetWords({ ...row, budget: null, left: null, spent: 40 }, "JPY", 0)).toMatch(/^Nothing set\. Spent .*40\.$/);
  });

  test("near and over are said in words", () => {
    expect(budgetNote({ ...row, over: true })).toBe("Over the budget.");
    expect(budgetNote({ ...row, near: true })).toBe("Close to the budget.");
    expect(budgetNote(row)).toBeNull();
  });
});

describe("the form and its changes", () => {
  test("a link opens only for the allowed schemes", () => {
    expect(safeLink("https://files.example/x")).toBe("https://files.example/x");
    expect(safeLink("mailto:ada@example.com")).toBe("mailto:ada@example.com");
    expect(safeLink("javascript:alert(1)")).toBeNull();
    expect(safeLink("not an address")).toBeNull();
  });

  test("a blank form keeps the day and the category", () => {
    expect(emptyForm("2027-01-05", "c1")).toEqual({ amount: "", what: "", category: "c1", day: "2027-01-05", paidBy: "", note: "", split: null, receipt: "" });
    expect(emptyForm("2027-01-05", "c1", "u1").paidBy).toBe("u1");
  });

  test("a form becomes an entry, trimmed, with blanks as null", () => {
    const form = { ...emptyForm("2027-01-05", "c1"), amount: "12.50", what: " Tea ", note: "  ", paidBy: "u1" };
    expect(formEntry(form, 2, "spending")).toEqual({
      entry: { kind: "spending", amount: 1250, day: "2027-01-05", category: "c1", what: "Tea", note: null, paid_by: "u1", receipt: null, split: null },
    });
  });

  test("a form with a receipt sends it, and nobody who paid is null", () => {
    const form = { ...emptyForm("2027-01-05", "c1"), amount: "3", what: "Bus" };
    expect(formEntry({ ...form, receipt: "f1" }, 0, "spending")).toMatchObject({ entry: { receipt: "f1", paid_by: null } });
  });

  test("a form that is not complete says what to fix", () => {
    const form = { ...emptyForm("2027-01-05", "c1"), amount: "1", what: "Tea" };
    expect(formEntry({ ...form, amount: "x" }, 2, "spending")).toEqual({ problem: "Type an amount above zero, with at most 2 decimal places." });
    expect(formEntry({ ...form, what: " " }, 2, "spending")).toEqual({ problem: "Say what it was for." });
    expect(formEntry({ ...form, category: "" }, 2, "spending")).toEqual({ problem: "Pick a category." });
    expect(formEntry({ ...form, day: "5/1" }, 2, "spending")).toEqual({ problem: "Pick a day." });
  });

  test("a read note fills only the fields it names", () => {
    const draft = { kind: "spending" as const, amount: 1250, day: null, category: "c2", what: "Lunch", paid_by: null, split: null };
    expect(draftPatch(draft, 2)).toEqual({ amount: "12.50", category: "c2", what: "Lunch", paidBy: "", split: null });
    expect(draftPatch({ ...draft, amount: null, day: "2027-01-02", category: null }, 2)).toEqual({ day: "2027-01-02", what: "Lunch", paidBy: "", split: null });
  });

  test("only the fields that changed are sent", () => {
    const before: EntryIn = { kind: "spending", amount: 100, day: "2027-01-05", category: "c1", what: "Tea", note: null, paid_by: null, receipt: null, split: null };
    expect(changesOf(before, { ...before, what: "Coffee", note: "Hot" })).toEqual({ what: "Coffee", note: "Hot" });
    expect(changesOf(before, { ...before })).toEqual({});
    const withoutNote: Partial<EntryIn> = { ...before };
    delete withoutNote.note;
    expect(changesOf(withoutNote as EntryIn, { ...withoutNote } as EntryIn)).toEqual({});
    expect(changesOf(before, { ...before, split: { mode: "equal", people: [{ user: "u1" }] } })).toEqual({ split: { mode: "equal", people: [{ user: "u1" }] } });
  });

  test("a split is shown as exact shares, and not when someone left", () => {
    expect(splitOf([])).toBeNull();
    expect(splitOf([{ user_id: "u1", amount: 60 }, { user_id: null, amount: 40 }])).toBeNull();
    expect(splitOf([{ user_id: "u1", amount: 60 }, { user_id: "u2", amount: 40 }])).toEqual({
      mode: "exact",
      people: [
        { user: "u1", value: 60 },
        { user: "u2", value: 40 },
      ],
    });
  });

  test("a receipt is sent as a file and finished", async () => {
    const calls = serve({
      "POST /api/files": () => json({ file: { id: "f1" }, upload: { url: "https://store.example/up", headers: {} } }, 201),
      "POST /api/files/f1/finish": () => json({ id: "f1" }),
    });
    const put = vi.spyOn(files, "put").mockResolvedValue(undefined);
    const file = new File(["x"], "bill.pdf", { type: "application/pdf" });
    const onProgress = vi.fn();
    await expect(sendReceipt(file, onProgress, new AbortController().signal)).resolves.toBe("f1");
    expect(put.mock.calls[0][0]).toEqual({ url: "https://store.example/up", headers: {} });
    expect(calls.map((call) => call.route)).toEqual(["POST /api/files", "POST /api/files/f1/finish"]);
  });

  test("a receipt that did not reach the storage is removed and the failure is kept", async () => {
    const calls = serve({
      "POST /api/files": () => json({ file: { id: "f1" }, upload: { url: "https://store.example/up", headers: {} } }, 201),
      "DELETE /api/files/f1": () => new Response(null, { status: 204 }),
    });
    vi.spyOn(files, "put").mockRejectedValue(new Error("The storage refused the upload. Try again."));
    const file = new File(["x"], "bill.pdf", { type: "application/pdf" });
    await expect(sendReceipt(file, vi.fn(), new AbortController().signal)).rejects.toThrow("The storage refused");
    expect(calls.at(-1)?.route).toBe("DELETE /api/files/f1");
  });

  test("a receipt that could not be removed still reports the upload failure", async () => {
    serve({
      "POST /api/files": () => json({ file: { id: "f1" }, upload: { url: "https://store.example/up", headers: {} } }, 201),
      "DELETE /api/files/f1": () => json({ detail: "Nope." }, 500),
    });
    vi.spyOn(files, "put").mockRejectedValue(new Error("The storage refused the upload. Try again."));
    const file = new File(["x"], "bill.pdf", { type: "application/pdf" });
    await expect(sendReceipt(file, vi.fn(), new AbortController().signal)).rejects.toThrow("The storage refused");
  });
});

describe("an entry as its form", () => {
  test("an entry's form starts from the entry, and its API form is what it was saved as", () => {
    const saved = entryOf({ note: "Hot", paid_by: "u1", receipt_id: "f1", shares: [{ user_id: "u1", amount: 700 }, { user_id: "u2", amount: 550 }] });
    expect(formOf(saved, 2)).toEqual({
      amount: "12.50", what: "Tea", category: "c1", day: "2027-01-05", paidBy: "u1", note: "Hot",
      split: { mode: "exact", people: [{ user: "u1", value: 700 }, { user: "u2", value: 550 }] }, receipt: "f1",
    });
    expect(entryIn(saved)).toEqual({ kind: "spending", amount: 1250, day: "2027-01-05", category: "c1", what: "Tea", note: "Hot", paid_by: "u1", receipt: "f1", split: { mode: "exact", people: [{ user: "u1", value: 700 }, { user: "u2", value: 550 }] } });
    expect(formOf(entryOf(), 2)).toMatchObject({ paidBy: "u1", note: "", receipt: "", split: null });
    expect(formOf(entryOf({ paid_by: null }), 2).paidBy).toBe("");
  });
});

describe("a bank file's columns", () => {
  const mapping = { day: "0", text: "1", mode: "one" as const, amount: "2", inn: "", out: "", order: "" as const, also: [], categories: {}, spending: "", income: "" };

  test("a plan starts from the columns the server guessed, or from nothing", () => {
    expect(mappingOf({ day: 0, text: 1, amount: 2, order: "dmy", also: [3], categories: { "4": "c2" }, spending_category: "c1", income_category: "c3" })).toEqual({
      day: "0", text: "1", mode: "one", amount: "2", inn: "", out: "", order: "dmy", also: [3], categories: { "4": "c2" }, spending: "c1", income: "c3",
    });
    expect(mappingOf({ day: 0, text: 1, in: 2, out: 3 })).toMatchObject({ mode: "two", amount: "", inn: "2", out: "3" });
    expect(mappingOf(null)).toEqual({ day: "", text: "", mode: "two", amount: "", inn: "", out: "", order: "", also: [], categories: {}, spending: "", income: "" });
  });

  test("the plan is the columns chosen, and the rest is left out", () => {
    expect(planOf(mapping)).toEqual({ plan: { day: 0, text: 1, amount: 2 } });
    expect(planOf({ ...mapping, mode: "two", amount: "", inn: "2", out: "3", order: "mdy", also: [5], categories: { "7": "c2" }, spending: "c1", income: "c3" })).toEqual({
      plan: { day: 0, text: 1, in: 2, out: 3, order: "mdy", also: [5], categories: { "7": "c2" }, spending_category: "c1", income_category: "c3" },
    });
  });

  test("a plan that lacks a column says which one", () => {
    expect(planOf({ ...mapping, day: "" })).toEqual({ problem: "Pick the column of the days and the column of the text." });
    expect(planOf({ ...mapping, amount: "" })).toEqual({ problem: "Pick the column of the amounts." });
    expect(planOf({ ...mapping, mode: "two", amount: "", inn: "2", out: "" })).toEqual({ problem: "Pick the money in and money out columns." });
  });
});

describe("the ledger and its team", () => {
  test("the ledger's team and its people are found", async () => {
    const calls = serve({
      "GET /api/ledgers/l1": () => json({ id: "l1", title: "Flat", currency: "INR", decimals: 2, archived: false, has_entries: false, categories: [], team_id: "t1", role: "member" }),
      "GET /api/teams/t1": () => json({ id: "t1", name: "Home", role: "member", pro: false, people: [{ user_id: "u1", name: "Ada", email: "ada@example.com", role: "owner" }] }),
    });
    const found = await ledgerContext("l1");
    expect(found?.team.id).toBe("t1");
    expect(found?.people[0].name).toBe("Ada");
    expect(found?.ledger.title).toBe("Flat");
    expect(calls.map((call) => call.route)).toEqual(["GET /api/ledgers/l1", "GET /api/teams/t1"]);
  });

  test("a ledger the person cannot see is not found", async () => {
    serve({ "GET /api/ledgers/l1": () => json({ detail: "Not found." }, 404) });
    expect(await ledgerContext("l1")).toBeNull();
  });

  test("a failure other than not found is thrown", async () => {
    serve({ "GET /api/ledgers/l1": () => json({ detail: "The server is busy." }, 500) });
    await expect(ledgerContext("l1")).rejects.toMatchObject({ status: 500 });
  });
});
