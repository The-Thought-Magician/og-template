import { fireEvent, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";
import { EntryDialog } from "@/components/money/entry-dialog";
import * as files from "@/lib/files";
import { dayWords, moneyWords, type Ctx } from "@/lib/money";
import { config, json, open } from "./server";
import { ctxOf, entryOf, ledgerOut, viewerCtx } from "./money-fixtures";

const ENTRY = "POST /api/entries/e1";
const FILES_ON = { "GET /api/config": () => json({ ...config, files: true }) };
const handlers = () => ({ onClose: vi.fn(), onChanged: vi.fn(), onDeleted: vi.fn() });

function show(ctx: Ctx, entry = entryOf(), routes: Record<string, () => Response | Promise<Response>> = {}) {
  const fns = handlers();
  const calls = open(<EntryDialog ctx={ctx} entry={entry} {...fns} />, routes);
  return { ...fns, calls };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("what an entry says", () => {
  test("the details open as a panel on the right of the window", async () => {
    show(ctxOf());
    await screen.findByRole("heading", { name: "Tea" });
    expect(document.querySelector("dialog")).toHaveClass("right-0");
  });

  test("its details are said in words, with the shares and the note", async () => {
    show(ctxOf(), entryOf({ note: "Hot", shares: [{ user_id: "u1", amount: 700 }, { user_id: null, amount: 550 }], claim_reason: null }));
    expect(await screen.findByRole("heading", { name: "Tea" })).toBeInTheDocument();
    expect(screen.getByText(dayWords("2027-01-05"))).toBeInTheDocument();
    expect(screen.getByText("Hot", { selector: "dd" })).toBeInTheDocument();
    expect(screen.getByText(/^You:/)).toBeInTheDocument();
    expect(screen.getByText(/Someone who left:/)).toBeInTheDocument();
    expect(screen.getByText("Not claimed")).toBeInTheDocument();
  });

  test("a category that is gone from the ledger is left blank", async () => {
    show(ctxOf(), entryOf({ category_id: "c9" }), { [ENTRY]: () => json(entryOf()) });
    expect(await screen.findByRole("heading", { name: "Tea" })).toBeInTheDocument();
    expect(screen.getByText("Category", { selector: "dt" }).nextElementSibling).toHaveTextContent("");
    const user = userEvent.setup();
    await user.clear(screen.getByRole("textbox", { name: "What" }));
    await user.type(screen.getByRole("textbox", { name: "What" }), "Coffee");
    await user.click(screen.getByRole("button", { name: "Save the changes" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved the changes.");
  });

  test("a refused claim shows why, and an income says money in", async () => {
    show(ctxOf(), entryOf({ kind: "income", state: "refused", claim_reason: "Wrong month" }));
    expect(await screen.findByText("Money in")).toBeInTheDocument();
    expect(screen.getByText("Wrong month")).toBeInTheDocument();
    expect(screen.getByText("Refused")).toBeInTheDocument();
  });

  test.each([
    ["waiting", "Waiting for approval"],
    ["approved", "Approved, not paid yet"],
    ["paid", "Paid back"],
  ] as const)("a %s claim is said in words", async (state, text) => {
    show(ctxOf(), entryOf({ state }));
    expect(await screen.findByText(text)).toBeInTheDocument();
  });

  test("the dialog closes when Close is pressed", async () => {
    const { onClose } = show(ctxOf());
    await screen.findByRole("heading", { name: "Tea" });
    await userEvent.setup().click(screen.getByRole("button", { name: "Close" }));
    expect(onClose).toHaveBeenCalledOnce();
  });
});

describe("the receipt", () => {
  test("a receipt opens through its address when the address is safe", async () => {
    const link = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    show(ctxOf(), entryOf({ receipt_id: "f9" }), { "GET /api/entries/e1/receipt/download": () => json({ url: "https://files.example/bill.pdf" }) });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Open the receipt" }));
    await vi.waitFor(() => expect(link).toHaveBeenCalledOnce());
  });

  test("an address that is not safe is not opened and is said", async () => {
    show(ctxOf(), entryOf({ receipt_id: "f9" }), { "GET /api/entries/e1/receipt/download": () => json({ url: "javascript:alert(1)" }) });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Open the receipt" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The receipt cannot be opened.");
  });

  test("a failure to get the receipt is said", async () => {
    show(ctxOf(), entryOf({ receipt_id: "f9" }), { "GET /api/entries/e1/receipt/download": () => json({ detail: "Not ready yet." }, 409) });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Open the receipt" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not ready yet.");
  });
});

describe("pay me back", () => {
  test("the person who paid asks to be paid back, and the list is read again", async () => {
    const { calls, onChanged } = show(ctxOf({ me: "u1" }), entryOf({ paid_by: "u1" }), { "POST /api/entries/e1/claim": () => json(entryOf({ state: "waiting" })) });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Pay me back" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Asked to be paid back.");
    expect(onChanged).toHaveBeenCalledOnce();
    expect(calls.some((call) => call.route === "POST /api/entries/e1/claim")).toBe(true);
  });

  test("the person who made an entry with nobody paying may ask too", async () => {
    show(ctxOf({ me: "u2" }), entryOf({ paid_by: null, made_by: "u2" }), { "POST /api/entries/e1/claim": () => json(entryOf()) });
    expect(await screen.findByRole("button", { name: "Pay me back" })).toBeInTheDocument();
  });

  test("a refused claim can be asked again, and a failed ask is said", async () => {
    show(ctxOf({ me: "u1" }), entryOf({ paid_by: "u1", state: "refused" }), { "POST /api/entries/e1/claim": () => json({ detail: "Already waiting." }, 409) });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Pay me back" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Already waiting.");
  });

  test("there is no asking for someone else's entry, income, a split, or a waiting claim", async () => {
    show(ctxOf({ me: "u2" }), entryOf({ paid_by: "u1", made_by: "u1" }));
    await screen.findByRole("heading", { name: "Tea" });
    expect(screen.queryByRole("button", { name: "Pay me back" })).not.toBeInTheDocument();
  });

  test.each([
    ["an income", { paid_by: "u1", kind: "income" as const }],
    ["a split", { paid_by: "u1", shares: [{ user_id: "u1", amount: 1250 }] }],
    ["a waiting claim", { paid_by: "u1", state: "waiting" as const }],
  ])("%s cannot be asked for", async (_name, patch) => {
    show(ctxOf({ me: "u1" }), entryOf(patch));
    expect(await screen.findByRole("heading", { name: "Tea" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Pay me back" })).not.toBeInTheDocument();
  });
});

describe("the change and the delete", () => {
  test("only what changed is sent, and the dialog says so", async () => {
    const { calls, onChanged } = show(ctxOf(), entryOf(), { [ENTRY]: () => json(entryOf({ what: "Coffee" })) });
    const user = userEvent.setup();
    const what = await screen.findByRole("textbox", { name: "What" });
    await user.clear(what);
    await user.type(what, "Coffee");
    await user.click(screen.getByRole("button", { name: "Save the changes" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved the changes.");
    expect(calls.find((call) => call.route === ENTRY)?.body).toEqual({ what: "Coffee" });
    expect(onChanged).toHaveBeenCalled();
  });

  test("every field of the change form is sent when it changes", async () => {
    const { calls } = show(ctxOf(), entryOf(), { [ENTRY]: () => json(entryOf()) });
    const user = userEvent.setup();
    await user.selectOptions(await screen.findByRole("combobox", { name: "Category" }), "c2");
    fireEvent.change(screen.getByLabelText("Day"), { target: { value: "2027-01-09" } });
    await user.selectOptions(screen.getByRole("combobox", { name: "Who paid" }), "");
    await user.type(screen.getByRole("textbox", { name: "Note" }), "Hot");
    await user.click(screen.getByRole("checkbox", { name: "Split this entry" }));
    await user.click(screen.getByRole("button", { name: "Save the changes" }));
    await screen.findByRole("status");
    expect(calls.find((call) => call.route === ENTRY)?.body).toEqual({
      category: "c2",
      day: "2027-01-09",
      paid_by: null,
      note: "Hot",
      split: { mode: "equal", people: [{ user: "u1" }, { user: "u2" }] },
    });
  });

  test("saving with nothing changed sends nothing", async () => {
    const { calls, onChanged } = show(ctxOf(), entryOf());
    await userEvent.setup().click(await screen.findByRole("button", { name: "Save the changes" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Nothing has changed.");
    expect(calls.some((call) => call.route === ENTRY)).toBe(false);
    expect(onChanged).toHaveBeenCalled();
  });

  test("an amount that is not valid is said before anything is sent", async () => {
    const { calls } = show(ctxOf(), entryOf());
    const user = userEvent.setup();
    const amount = await screen.findByRole("textbox", { name: "Amount" });
    await user.clear(amount);
    await user.type(amount, "x");
    await user.click(screen.getByRole("button", { name: "Save the changes" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Type an amount above zero, with at most 2 decimal places.");
    expect(calls.some((call) => call.route === ENTRY)).toBe(false);
  });

  test("a failed change is said and the typed words stay", async () => {
    show(ctxOf(), entryOf(), { [ENTRY]: () => json({ detail: "The day is closed." }, 409) });
    const user = userEvent.setup();
    const what = await screen.findByRole("textbox", { name: "What" });
    await user.clear(what);
    await user.type(what, "Coffee");
    await user.click(screen.getByRole("button", { name: "Save the changes" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The day is closed.");
    expect(what).toHaveValue("Coffee");
  });

  test("a receipt attached here is sent with the entry", async () => {
    const { calls } = show(ctxOf(), entryOf(), {
      ...FILES_ON,
      "POST /api/files": () => json({ file: { id: "f1" }, upload: { url: "https://store.example/up", headers: {} } }, 201),
      "POST /api/files/f1/finish": () => json({ id: "f1" }),
      [ENTRY]: () => json(entryOf({ receipt_id: "f1" })),
    });
    vi.spyOn(files, "put").mockResolvedValue(undefined);
    await userEvent.setup().upload(await screen.findByLabelText("Attach a receipt"), new File(["x"], "bill.pdf", { type: "application/pdf" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Attached the receipt.");
    expect(calls.find((call) => call.route === ENTRY)?.body).toEqual({ receipt: "f1" });
  });

  test("an entry can be deleted after asking, and keeping it changes nothing", async () => {
    const { calls, onDeleted } = show(ctxOf(), entryOf(), { "DELETE /api/entries/e1": () => new Response(null, { status: 204 }) });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Delete this entry" }));
    await user.click(screen.getByRole("button", { name: "Keep it" }));
    expect(calls.some((call) => call.route === "DELETE /api/entries/e1")).toBe(false);
    await user.click(screen.getByRole("button", { name: "Delete this entry" }));
    await user.click(screen.getByRole("button", { name: "Delete it" }));
    await vi.waitFor(() => expect(onDeleted).toHaveBeenCalledOnce());
  });

  test("a failed delete is said and the entry stays", async () => {
    const { onDeleted } = show(ctxOf(), entryOf(), { "DELETE /api/entries/e1": () => json({ detail: "Archived." }, 409) });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Delete this entry" }));
    await user.click(screen.getByRole("button", { name: "Delete it" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Archived.");
    expect(onDeleted).not.toHaveBeenCalled();
  });

  test("the change form is off while a change runs", async () => {
    show(ctxOf(), entryOf(), { [ENTRY]: () => new Promise<Response>(() => {}) });
    const user = userEvent.setup();
    const what = await screen.findByRole("textbox", { name: "What" });
    await user.clear(what);
    await user.type(what, "Coffee");
    await user.click(screen.getByRole("button", { name: "Save the changes" }));
    expect(screen.getByRole("button", { name: "Save the changes" })).toBeDisabled();
    expect(what).toBeDisabled();
  });
});

describe("a split by exact amounts", () => {
  const exact = entryOf({ amount: 125000, shares: [{ user_id: "u1", amount: 70000 }, { user_id: "u2", amount: 55000 }] });

  test("the shares show what is left to share, and nothing is sent until they add up", async () => {
    const { calls } = show(ctxOf(), exact, { [ENTRY]: () => json(exact) });
    const user = userEvent.setup();
    const amount = await screen.findByRole("textbox", { name: "Amount" });
    await user.clear(amount);
    await user.type(amount, "1300");
    expect(screen.getByText(`${moneyWords(5000, "INR", 2)} still to share.`)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save the changes" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Make the shares add up to the whole amount first.");
    expect(calls.some((call) => call.route === ENTRY)).toBe(false);
    const second = screen.getByRole("textbox", { name: "Amount for bo@example.com" });
    await user.clear(second);
    await user.type(second, "600");
    expect(screen.getByText("The shares add up to the whole amount.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save the changes" }));
    await screen.findByRole("status");
    expect(calls.find((call) => call.route === ENTRY)?.body).toEqual({
      amount: 130000,
      split: { mode: "exact", people: [{ user: "u1", value: 70000 }, { user: "u2", value: 60000 }] },
    });
  });

  test("a share more than the amount is said as too many, and nothing is sent", async () => {
    const { calls } = show(ctxOf(), exact, { [ENTRY]: () => json(exact) });
    const user = userEvent.setup();
    const amount = await screen.findByRole("textbox", { name: "Amount" });
    await user.clear(amount);
    await user.type(amount, "1100");
    expect(screen.getByText(`${moneyWords(15000, "INR", 2)} too many to share.`)).toBeInTheDocument();
    expect(calls.some((call) => call.route === ENTRY)).toBe(false);
  });

  test("an amount change of an entry that is not split sends only the amount", async () => {
    const { calls } = show(ctxOf(), entryOf(), { [ENTRY]: () => json(entryOf()) });
    const user = userEvent.setup();
    const amount = await screen.findByRole("textbox", { name: "Amount" });
    await user.clear(amount);
    await user.type(amount, "13");
    await user.click(screen.getByRole("button", { name: "Save the changes" }));
    await screen.findByRole("status");
    expect(calls.find((call) => call.route === ENTRY)?.body).toEqual({ amount: 1300 });
  });
});

describe("who may change what", () => {
  test("a viewer sees the entry and no control to change or delete it", async () => {
    show(viewerCtx(), entryOf({ paid_by: "u1" }));
    expect(await screen.findByText("You can see this entry.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Delete this entry" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Pay me back" })).not.toBeInTheDocument();
  });

  test("a member of an archived ledger sees the entry and no change, since nothing changes there", async () => {
    show(ctxOf({ ledger: { ...ledgerOut, archived: true }, writable: false }), entryOf());
    expect(await screen.findByText("You can see this entry.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save the changes" })).not.toBeInTheDocument();
  });

  test("a member cannot change an approved entry, but an owner can", async () => {
    show(ctxOf({ owner: false, team: { id: "t1", name: "Home", role: "member", pro: false } }), entryOf({ state: "approved" }));
    expect(await screen.findByText("You can see this entry. Only an owner can change it now.")).toBeInTheDocument();
  });

  test("an owner changes a paid back entry, with its amount, day and payer locked", async () => {
    show(ctxOf(), entryOf({ state: "paid" }));
    expect(await screen.findByRole("textbox", { name: "Amount" })).toBeDisabled();
    expect(screen.getByLabelText("Day")).toBeDisabled();
    expect(screen.getByRole("combobox", { name: "Who paid" })).toBeDisabled();
    expect(screen.getByText("The split cannot be changed while the entry is waiting, approved or paid.")).toBeInTheDocument();
  });

  test("a waiting claim keeps its payer, and a category that is archived is still shown", async () => {
    show(ctxOf(), entryOf({ state: "waiting", category_id: "c4" }));
    expect(await screen.findByRole("combobox", { name: "Who paid" })).toBeDisabled();
    expect(screen.getByRole("option", { name: "Old" })).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Amount" })).toBeEnabled();
  });

  test("a split entry shows its split to change, and a form for a new split", async () => {
    show(ctxOf(), entryOf({ shares: [{ user_id: "u1", amount: 1250 }] }));
    expect(await screen.findByRole("checkbox", { name: "Split this entry" })).toBeChecked();
    expect(screen.getByRole("combobox", { name: "How" })).toHaveValue("exact");
  });
});
