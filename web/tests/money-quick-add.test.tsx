import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { QuickAdd } from "@/components/money/quick-add";
import * as files from "@/lib/files";
import { config, json, open } from "./server";
import { categories, ctxOf, entryOf, ledgerOut } from "./money-fixtures";

const DAY = "2027-01-05";
const SAVED = "money.last-category.l1";
const ADD = "POST /api/ledgers/l1/entries";
const created = () => json(entryOf({ what: "Tea" }), 201);
const FILES = { "GET /api/config": () => json({ ...config, files: true }) };
const draft = { kind: "spending", amount: 20000, day: null, category: "c2", what: "Lunch", paid_by: "u2", split: null };

beforeEach(() => localStorage.clear());
afterEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

describe("the form when it opens", () => {
  test("the amount box has focus, so a reader types at once", async () => {
    open(<QuickAdd ctx={ctxOf()} day={DAY} onAdded={vi.fn()} />, { ...FILES, [ADD]: created });
    const amount = await screen.findByRole("textbox", { name: "Amount" });
    await waitFor(() => expect(amount).toHaveFocus());
  });

  test("the reader is the one who paid, so a new entry needs no change", async () => {
    open(<QuickAdd ctx={ctxOf()} day={DAY} onAdded={vi.fn()} />, { ...FILES, [ADD]: created });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "More" }));
    expect(screen.getByRole("combobox", { name: "Who paid" })).toHaveValue("u1");
  });
});

describe("the category that is picked", () => {
  test("the first spending category is picked when nothing was used before", async () => {
    open(<QuickAdd ctx={ctxOf()} day={DAY} onAdded={vi.fn()} />, { ...FILES, [ADD]: created });
    expect(await screen.findByRole("combobox", { name: "Category" })).toHaveValue("c1");
  });

  test("the category used last is picked again", async () => {
    localStorage.setItem(SAVED, "c2");
    open(<QuickAdd ctx={ctxOf()} day={DAY} onAdded={vi.fn()} />, { ...FILES, [ADD]: created });
    expect(await screen.findByRole("combobox", { name: "Category" })).toHaveValue("c2");
  });

  test("a category used last that is archived or gone is not picked", async () => {
    localStorage.setItem(SAVED, "c4");
    open(<QuickAdd ctx={ctxOf()} day={DAY} onAdded={vi.fn()} />, { ...FILES, [ADD]: created });
    expect(await screen.findByRole("combobox", { name: "Category" })).toHaveValue("c1");
  });

  test("a ledger with no spending category has no category picked, and says so on add", async () => {
    const income = ctxOf({ ledger: { ...ledgerOut, categories: [categories[2]] } });
    const calls = open(<QuickAdd ctx={income} day={DAY} onAdded={vi.fn()} />, { ...FILES, [ADD]: created });
    const user = userEvent.setup();
    await user.type(await screen.findByRole("textbox", { name: "Amount" }), "5");
    await user.type(screen.getByRole("textbox", { name: "What" }), "Bus");
    await user.click(screen.getByRole("button", { name: "Add it" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Pick a category.");
    expect(calls.some((call) => call.route === ADD)).toBe(false);
  });
});

describe("adding an entry", () => {
  test("an entry is added with its amount in units, and the form is cleared but keeps the category", async () => {
    localStorage.setItem(SAVED, "c2");
    const onAdded = vi.fn();
    const calls = open(<QuickAdd ctx={ctxOf()} day={DAY} onAdded={onAdded} />, { ...FILES, [ADD]: created });
    const user = userEvent.setup();
    await user.type(await screen.findByRole("textbox", { name: "Amount" }), "12.50");
    await user.type(screen.getByRole("textbox", { name: "What" }), "Tea");
    await user.click(screen.getByRole("button", { name: "Add it" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Added Tea.");
    expect(calls.find((call) => call.route === ADD)?.body).toEqual({ kind: "spending", amount: 1250, day: DAY, category: "c2", what: "Tea", note: null, paid_by: "u1", receipt: null, split: null });
    expect(onAdded).toHaveBeenCalledOnce();
    expect(localStorage.getItem(SAVED)).toBe("c2");
    expect(screen.getByRole("textbox", { name: "Amount" })).toHaveValue("");
    expect(screen.getByRole("textbox", { name: "What" })).toHaveValue("");
    expect(screen.getByRole("combobox", { name: "Category" })).toHaveValue("c2");
  });

  test("an amount that is not valid, and a name that is only spaces, are said before anything is sent", async () => {
    const calls = open(<QuickAdd ctx={ctxOf()} day={DAY} onAdded={vi.fn()} />, { ...FILES, [ADD]: created });
    const user = userEvent.setup();
    await user.type(await screen.findByRole("textbox", { name: "Amount" }), "abc");
    await user.type(screen.getByRole("textbox", { name: "What" }), "Tea");
    await user.click(screen.getByRole("button", { name: "Add it" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Type an amount above zero, with at most 2 decimal places.");
    await user.clear(screen.getByRole("textbox", { name: "Amount" }));
    await user.type(screen.getByRole("textbox", { name: "Amount" }), "3");
    await user.clear(screen.getByRole("textbox", { name: "What" }));
    await user.type(screen.getByRole("textbox", { name: "What" }), "   ");
    await user.click(screen.getByRole("button", { name: "Add it" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Say what it was for.");
    expect(calls.some((call) => call.route === ADD)).toBe(false);
  });

  test("the day and the category picked by hand are sent", async () => {
    const calls = open(<QuickAdd ctx={ctxOf()} day={DAY} onAdded={vi.fn()} />, { ...FILES, [ADD]: created });
    const user = userEvent.setup();
    await user.selectOptions(await screen.findByRole("combobox", { name: "Category" }), "c2");
    await user.click(screen.getByRole("button", { name: "More" }));
    fireEvent.change(screen.getByLabelText("Day"), { target: { value: "2027-01-09" } });
    await user.type(screen.getByRole("textbox", { name: "Amount" }), "7");
    await user.type(screen.getByRole("textbox", { name: "What" }), "Tea");
    await user.click(screen.getByRole("button", { name: "Add it" }));
    await screen.findByRole("status");
    expect(calls.find((call) => call.route === ADD)?.body).toMatchObject({ category: "c2", day: "2027-01-09" });
  });

  test("a refused entry says why and keeps what was typed", async () => {
    open(<QuickAdd ctx={ctxOf()} day={DAY} onAdded={vi.fn()} />, { [ADD]: () => json({ detail: "The amount is too big." }, 422) });
    const user = userEvent.setup();
    await user.type(await screen.findByRole("textbox", { name: "Amount" }), "12");
    await user.type(screen.getByRole("textbox", { name: "What" }), "Tea");
    await user.click(screen.getByRole("button", { name: "Add it" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The amount is too big.");
    expect(screen.getByRole("textbox", { name: "What" })).toHaveValue("Tea");
    expect(screen.getByRole("button", { name: "Add it" })).toBeEnabled();
  });

  test("the button is off while the entry is sent, so it cannot be sent twice", async () => {
    let finish: (response: Response) => void = () => {};
    const calls = open(<QuickAdd ctx={ctxOf()} day={DAY} onAdded={vi.fn()} />, { [ADD]: () => new Promise<Response>((done) => (finish = done)) });
    const user = userEvent.setup();
    await user.type(await screen.findByRole("textbox", { name: "Amount" }), "1");
    await user.type(screen.getByRole("textbox", { name: "What" }), "Tea");
    await user.click(screen.getByRole("button", { name: "Add it" }));
    expect(screen.getByRole("button", { name: "Add it" })).toBeDisabled();
    finish(created());
    expect(await screen.findByRole("status")).toHaveTextContent("Added Tea.");
    expect(calls.filter((call) => call.route === ADD)).toHaveLength(1);
  });
});

describe("the more fields", () => {
  test("More shows the day, who paid, the note, the split and the receipt, and Less hides them", async () => {
    open(<QuickAdd ctx={ctxOf()} day={DAY} onAdded={vi.fn()} />, { ...FILES, [ADD]: created });
    const user = userEvent.setup();
    const more = await screen.findByRole("button", { name: "More" });
    expect(more).toHaveAttribute("aria-expanded", "false");
    await user.click(more);
    expect(screen.getByLabelText("Day")).toHaveValue(DAY);
    expect(screen.getByRole("combobox", { name: "Who paid" })).toBeInTheDocument();
    expect(screen.getByLabelText("Note")).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Split this entry" })).toBeInTheDocument();
    expect(screen.getByLabelText("Receipt")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Less" }));
    expect(screen.queryByLabelText("Note")).not.toBeInTheDocument();
  });

  test("who paid, the note and the split are sent", async () => {
    const calls = open(<QuickAdd ctx={ctxOf()} day={DAY} onAdded={vi.fn()} />, { ...FILES, [ADD]: created });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "More" }));
    await user.selectOptions(screen.getByRole("combobox", { name: "Who paid" }), "u2");
    await user.type(screen.getByLabelText("Note"), "Hot");
    await user.click(screen.getByRole("checkbox", { name: "Split this entry" }));
    await user.type(screen.getByRole("textbox", { name: "What" }), "Tea");
    await user.type(screen.getByRole("textbox", { name: "Amount" }), "4");
    await user.click(screen.getByRole("button", { name: "Add it" }));
    await screen.findByRole("status");
    expect(calls.find((call) => call.route === ADD)?.body).toMatchObject({
      paid_by: "u2",
      note: "Hot",
      split: { mode: "equal", people: [{ user: "u1" }, { user: "u2" }] },
    });
  });

  test("a receipt is sent as a file, shown by its name, and added with the entry", async () => {
    const calls = open(<QuickAdd ctx={ctxOf()} day={DAY} onAdded={vi.fn()} />, {
      ...FILES,
      "POST /api/files": () => json({ file: { id: "f1" }, upload: { url: "https://store.example/up", headers: {} } }, 201),
      "POST /api/files/f1/finish": () => json({ id: "f1" }),
      [ADD]: created,
    });
    const put = vi.spyOn(files, "put").mockResolvedValue(undefined);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "More" }));
    await user.upload(screen.getByLabelText("Receipt"), new File(["x"], "bill.pdf", { type: "application/pdf" }));
    expect(await screen.findByText("Attached: bill.pdf")).toBeInTheDocument();
    expect(put).toHaveBeenCalledOnce();
    await user.type(screen.getByRole("textbox", { name: "Amount" }), "2");
    await user.type(screen.getByRole("textbox", { name: "What" }), "Bus");
    await user.click(screen.getByRole("button", { name: "Add it" }));
    await screen.findByRole("status");
    expect(calls.find((call) => call.route === ADD)?.body).toMatchObject({ receipt: "f1" });
  });

  test("a receipt that fails to send is said, and the form keeps going", async () => {
    vi.spyOn(files, "put").mockRejectedValue(new Error("The storage refused the upload. Try again."));
    const user = userEvent.setup();
    open(<QuickAdd ctx={ctxOf()} day={DAY} onAdded={vi.fn()} />, {
      ...FILES,
      "POST /api/files": () => json({ file: { id: "f1" }, upload: { url: "https://store.example/up", headers: {} } }, 201),
      "DELETE /api/files/f1": () => new Response(null, { status: 204 }),
    });
    await user.click(await screen.findByRole("button", { name: "More" }));
    await user.upload(screen.getByLabelText("Receipt"), new File(["x"], "bill.pdf", { type: "application/pdf" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The storage refused the upload. Try again.");
    expect(screen.getByRole("button", { name: "Add it" })).toBeEnabled();
  });

  test("without file storage there is no receipt field", async () => {
    open(<QuickAdd ctx={ctxOf()} day={DAY} onAdded={vi.fn()} />, { [ADD]: created });
    await userEvent.setup().click(await screen.findByRole("button", { name: "More" }));
    expect(screen.getByLabelText("Note")).toBeInTheDocument();
    expect(screen.queryByLabelText("Receipt")).not.toBeInTheDocument();
  });

  test("choosing no file sends nothing", async () => {
    const calls = open(<QuickAdd ctx={ctxOf()} day={DAY} onAdded={vi.fn()} />, { ...FILES, [ADD]: created });
    await userEvent.setup().click(await screen.findByRole("button", { name: "More" }));
    fireEvent.change(screen.getByLabelText("Receipt"), { target: { files: [] } });
    expect(calls.some((call) => call.route.startsWith("POST /api/files"))).toBe(false);
  });
});

describe("writing it in words", () => {
  test("a note fills the form, and the person still adds it", async () => {
    const calls = open(<QuickAdd ctx={ctxOf({ ai: true })} day={DAY} onAdded={vi.fn()} />, {
      "POST /api/ledgers/l1/read": () => json(draft),
      [ADD]: created,
    });
    const user = userEvent.setup();
    await user.type(await screen.findByRole("textbox", { name: "What happened, in words" }), "lunch 200 with bo");
    await user.click(screen.getByRole("button", { name: "Write it in words" }));
    expect(await screen.findByText("The form is filled in. Check it, then add it.")).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Amount" })).toHaveValue("200.00");
    expect(screen.getByRole("textbox", { name: "What" })).toHaveValue("Lunch");
    expect(screen.getByRole("combobox", { name: "Category" })).toHaveValue("c2");
    expect(calls.find((call) => call.route === "POST /api/ledgers/l1/read")?.body).toEqual({ text: "lunch 200 with bo" });
    expect(calls.some((call) => call.route === ADD)).toBe(false);
  });

  test("a note that cannot be read is said", async () => {
    open(<QuickAdd ctx={ctxOf({ ai: true })} day={DAY} onAdded={vi.fn()} />, { "POST /api/ledgers/l1/read": () => json({ detail: "The note could not be read." }, 502) });
    const user = userEvent.setup();
    await user.type(await screen.findByRole("textbox", { name: "What happened, in words" }), "lunch");
    await user.click(screen.getByRole("button", { name: "Write it in words" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The note could not be read.");
  });

  test("the words box is not there when AI is off", async () => {
    open(<QuickAdd ctx={ctxOf()} day={DAY} onAdded={vi.fn()} />, { ...FILES, [ADD]: created });
    expect(await screen.findByRole("button", { name: "Add it" })).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "What happened, in words" })).not.toBeInTheDocument();
  });
});
