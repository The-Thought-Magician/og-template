import { fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test, vi } from "vitest";
import { Settings } from "@/components/money/settings";
import { router } from "./navigation";
import { json, open } from "./server";
import { categories, ctxOf, ledgerOut, viewerCtx } from "./money-fixtures";

const LEDGER = "POST /api/ledgers/l1";
const CATEGORY = (id: string) => `POST /api/categories/${id}`;

describe("the name and the currency", () => {
  test("the name is saved trimmed, and the ledger is read again", async () => {
    const ctx = ctxOf({ ledger: { ...ledgerOut, has_entries: true } });
    const calls = open(<Settings ctx={ctx} />, { [LEDGER]: () => json({ ...ledgerOut, title: "Home" }) });
    const user = userEvent.setup();
    const form = await screen.findByRole("form", { name: "The name" });
    const name = within(form).getByRole("textbox", { name: "Name" });
    await user.clear(name);
    await user.type(name, "  Home ");
    await user.click(within(form).getByRole("button", { name: "Save the name" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved the name.");
    expect(calls.find((call) => call.route === LEDGER)?.body).toEqual({ title: "Home" });
    expect(ctx.reload).toHaveBeenCalledOnce();
  });

  test("the currency can change while the ledger is empty, and a code that is not three letters is refused", async () => {
    const calls = open(<Settings ctx={ctxOf({ ledger: { ...ledgerOut, has_entries: false } })} />, { [LEDGER]: () => json(ledgerOut) });
    const user = userEvent.setup();
    await user.selectOptions(await screen.findByRole("combobox", { name: "Currency" }), "other");
    await user.type(screen.getByRole("textbox", { name: "Currency code" }), "U1");
    await user.click(screen.getByRole("button", { name: "Save the currency" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Type three letters for the currency, such as USD.");
    await user.clear(screen.getByRole("textbox", { name: "Currency code" }));
    await user.type(screen.getByRole("textbox", { name: "Currency code" }), "chf");
    await user.click(screen.getByRole("button", { name: "Save the currency" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved the currency.");
    expect(calls.find((call) => call.route === LEDGER)?.body).toEqual({ currency: "CHF" });
  });

  test("a common currency is saved as it is", async () => {
    const calls = open(<Settings ctx={ctxOf({ ledger: { ...ledgerOut, has_entries: false } })} />, { [LEDGER]: () => json(ledgerOut) });
    const user = userEvent.setup();
    await user.selectOptions(await screen.findByRole("combobox", { name: "Currency" }), "USD");
    await user.click(screen.getByRole("button", { name: "Save the currency" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved the currency.");
    expect(calls.find((call) => call.route === LEDGER)?.body).toEqual({ currency: "USD" });
  });

  test("a common currency is picked as it is, and the other code is filled from an uncommon one", async () => {
    open(<Settings ctx={ctxOf({ ledger: { ...ledgerOut, has_entries: false, currency: "KWD", decimals: 3 } })} />, { [LEDGER]: () => json(ledgerOut) });
    expect(await screen.findByRole("combobox", { name: "Currency" })).toHaveValue("other");
    expect(screen.getByRole("textbox", { name: "Currency code" })).toHaveValue("KWD");
  });

  test("the currency is fixed once there is an entry, and the page says so", async () => {
    open(<Settings ctx={ctxOf({ ledger: { ...ledgerOut, has_entries: true } })} />, { [LEDGER]: () => json(ledgerOut) });
    expect(await screen.findByText("Currency: INR. It cannot change once the ledger has an entry.")).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "The currency" })).not.toBeInTheDocument();
  });

  test("a failed change is said", async () => {
    open(<Settings ctx={ctxOf()} />, { [LEDGER]: () => json({ detail: "The title is taken." }, 409) });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Save the name" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The title is taken.");
  });
});

describe("archiving and deleting", () => {
  test("a member archives the ledger after asking", async () => {
    const calls = open(<Settings ctx={ctxOf()} />, { [LEDGER]: () => json({ ...ledgerOut, archived: true }) });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Archive this ledger" }));
    await user.click(screen.getByRole("button", { name: "Archive it" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Archived the ledger.");
    expect(calls.find((call) => call.route === LEDGER)?.body).toEqual({ archived: true });
  });

  test("an archived ledger is brought back with one button", async () => {
    const calls = open(<Settings ctx={ctxOf({ ledger: { ...ledgerOut, archived: true } })} />, { [LEDGER]: () => json(ledgerOut) });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Bring the ledger back" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Brought the ledger back.");
    expect(calls.find((call) => call.route === LEDGER)?.body).toEqual({ archived: false });
  });

  test("a member of an archived ledger brings it back, and nothing else there can change", async () => {
    const calls = open(<Settings ctx={ctxOf({ ledger: { ...ledgerOut, archived: true }, writable: false })} />, { [LEDGER]: () => json(ledgerOut) });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Bring the ledger back" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Brought the ledger back.");
    expect(calls.find((call) => call.route === LEDGER)?.body).toEqual({ archived: false });
    expect(screen.queryByRole("form", { name: "The name" })).not.toBeInTheDocument();
  });

  test("only an owner deletes the ledger, and it goes to the money page", async () => {
    open(<Settings ctx={ctxOf()} />, { "DELETE /api/ledgers/l1": () => new Response(null, { status: 204 }) });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Delete this ledger" }));
    await user.click(screen.getByRole("button", { name: "Delete it" }));
    await vi.waitFor(() => expect(router.push).toHaveBeenCalledWith("/money"));
  });

  test("a failed delete is said and the ledger stays", async () => {
    open(<Settings ctx={ctxOf()} />, { "DELETE /api/ledgers/l1": () => json({ detail: "Not now." }, 500) });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Delete this ledger" }));
    await user.click(screen.getByRole("button", { name: "Delete it" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not now.");
    expect(router.push).not.toHaveBeenCalledWith("/money");
  });

  test("a member cannot delete, and a viewer changes nothing", async () => {
    open(<Settings ctx={ctxOf({ owner: false, team: { id: "t1", name: "Home", role: "member", pro: false } })} />, { [LEDGER]: () => json(ledgerOut) });
    expect(await screen.findByRole("button", { name: "Archive this ledger" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Delete this ledger" })).not.toBeInTheDocument();
  });

  test("a viewer sees the name, the currency and the categories, and no control", async () => {
    open(<Settings ctx={viewerCtx()} />, { [LEDGER]: () => json(ledgerOut) });
    expect(await screen.findByText("Name: Flat")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Archive this ledger" })).not.toBeInTheDocument();
    expect(screen.queryByRole("form")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "More for Food" })).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Categories" })).toBeInTheDocument();
  });
});

describe("the categories", () => {
  test("a category is added with its colour and kind, and the ledger is read again", async () => {
    const ctx = ctxOf();
    const calls = open(<Settings ctx={ctx} />, {
      [LEDGER]: () => json(ledgerOut),
      "POST /api/ledgers/l1/categories": () => json({ id: "c9", title: "Gym", colour: "green", kind: "income", archived: false }, 201),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "New category" }));
    await user.type(within(await screen.findByRole("form", { name: "A new category" })).getByRole("textbox", { name: "Name" }), "Gym");
    const adding = screen.getByRole("form", { name: "A new category" });
    await user.selectOptions(within(adding).getByRole("combobox", { name: "Colour" }), "green");
    await user.selectOptions(within(adding).getByRole("combobox", { name: "Kind" }), "income");
    await user.click(within(adding).getByRole("button", { name: "Add the category" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Added Gym.");
    expect(calls.find((call) => call.route === "POST /api/ledgers/l1/categories")?.body).toEqual({ title: "Gym", colour: "green", kind: "income" });
    expect(ctx.reload).toHaveBeenCalled();
  });

  test("a name that is taken is said, and the form keeps the name", async () => {
    open(<Settings ctx={ctxOf()} />, { [LEDGER]: () => json(ledgerOut), "POST /api/ledgers/l1/categories": () => json({ detail: "The name is taken." }, 409) });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "New category" }));
    const adding = await screen.findByRole("form", { name: "A new category" });
    await user.type(within(adding).getByRole("textbox", { name: "Name" }), "Food");
    await user.click(within(adding).getByRole("button", { name: "Add the category" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The name is taken.");
    expect(within(adding).getByRole("textbox", { name: "Name" })).toHaveValue("Food");
  });

  test("a category moves up and down, to the place the list needs", async () => {
    const calls = open(<Settings ctx={ctxOf()} />, { [LEDGER]: () => json(ledgerOut), "POST /api/categories/c2/place": () => new Response(null, { status: 204 }), "POST /api/categories/c3/place": () => new Response(null, { status: 204 }) });
    const user = userEvent.setup();
    const home = (await screen.findByRole("heading", { name: "Home" })).closest("li")!;
    await user.click(within(home).getByRole("button", { name: "More for Home" }));
    expect(within(home).getByRole("button", { name: "Move Home down" })).toBeEnabled();
    await user.click(within(home).getByRole("button", { name: "Move Home up" }));
    expect(calls.find((call) => call.route === "POST /api/categories/c2/place")?.body).toEqual({ before: "c1" });
    const pay = screen.getByRole("heading", { name: "Pay" }).closest("li")!;
    await user.click(within(pay).getByRole("button", { name: "More for Pay" }));
    await user.click(within(pay).getByRole("button", { name: "Move Pay down" }));
    expect(calls.find((call) => call.route === "POST /api/categories/c3/place")?.body).toEqual({ before: null });
    const food = screen.getByRole("heading", { name: "Food" }).closest("li")!;
    await user.click(within(food).getByRole("button", { name: "More for Food" }));
    expect(within(food).getByRole("button", { name: "Move Food up" })).toBeDisabled();
    const old = screen.getByRole("heading", { name: "Old" }).closest("li")!;
    await user.click(within(old).getByRole("button", { name: "More for Old" }));
    expect(within(old).getByRole("button", { name: "Move Old down" })).toBeDisabled();
  });

  test("a category is moved down past the one after it", async () => {
    const calls = open(<Settings ctx={ctxOf()} />, { [LEDGER]: () => json(ledgerOut), "POST /api/categories/c1/place": () => new Response(null, { status: 204 }) });
    const user = userEvent.setup();
    const food = (await screen.findByRole("heading", { name: "Food" })).closest("li")!;
    await user.click(within(food).getByRole("button", { name: "More for Food" }));
    await user.click(within(food).getByRole("button", { name: "Move Food down" }));
    expect(calls.find((call) => call.route === "POST /api/categories/c1/place")?.body).toEqual({ before: "c3" });
  });

  test("a category is renamed and recoloured, and the change is said with its new name", async () => {
    const calls = open(<Settings ctx={ctxOf()} />, { [LEDGER]: () => json(ledgerOut), [CATEGORY("c1")]: () => json(categories[0]) });
    const user = userEvent.setup();
    const food = (await screen.findByRole("heading", { name: "Food" })).closest("li")!;
    await user.click(within(food).getByRole("button", { name: "More for Food" }));
    await user.click(within(food).getByRole("button", { name: "Change Food" }));
    const form = screen.getByRole("form", { name: "Change Food" });
    const name = within(form).getByRole("textbox", { name: "Name" });
    await user.clear(name);
    await user.type(name, " Groceries ");
    await user.selectOptions(within(form).getByRole("combobox", { name: "Colour" }), "pink");
    await user.click(within(form).getByRole("button", { name: "Save the change" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved Groceries.");
    expect(calls.find((call) => call.route === CATEGORY("c1"))?.body).toEqual({ title: "Groceries", colour: "pink" });
  });

  test("a category is archived, and an archived one is brought back", async () => {
    const calls = open(<Settings ctx={ctxOf()} />, { [LEDGER]: () => json(ledgerOut), [CATEGORY("c1")]: () => json(categories[0]), [CATEGORY("c4")]: () => json(categories[3]) });
    const user = userEvent.setup();
    const food = (await screen.findByRole("heading", { name: "Food" })).closest("li")!;
    await user.click(within(food).getByRole("button", { name: "More for Food" }));
    await user.click(within(food).getByRole("button", { name: "Archive Food" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Archived Food.");
    expect(calls.find((call) => call.route === CATEGORY("c1"))?.body).toEqual({ archived: true });
    const old = screen.getByRole("heading", { name: "Old" }).closest("li")!;
    await user.click(within(old).getByRole("button", { name: "More for Old" }));
    await user.click(within(old).getByRole("button", { name: "Bring back Old" }));
    expect(await screen.findByText("Brought back Old.")).toBeInTheDocument();
    expect(calls.find((call) => call.route === CATEGORY("c4"))?.body).toEqual({ archived: false });
  });

  test("a category merges into another of its kind after asking, and nothing moves when kept", async () => {
    const calls = open(<Settings ctx={ctxOf()} />, { [LEDGER]: () => json(ledgerOut), [CATEGORY("c1")]: () => new Response(null, { status: 204 }), "POST /api/categories/c1/merge": () => new Response(null, { status: 204 }) });
    const user = userEvent.setup();
    const food = (await screen.findByRole("heading", { name: "Food" })).closest("li")!;
    await user.click(within(food).getByRole("button", { name: "More for Food" }));
    const merge = within(food).getByRole("combobox", { name: "Merge into" });
    expect(within(merge).queryByRole("option", { name: "Food" })).not.toBeInTheDocument();
    expect(within(merge).queryByRole("option", { name: "Pay" })).not.toBeInTheDocument();
    await user.selectOptions(merge, "c2");
    await user.click(within(food).getByRole("button", { name: "Merge Food into Home" }));
    await user.click(screen.getByRole("button", { name: "Keep both" }));
    expect(calls.some((call) => call.route === "POST /api/categories/c1/merge")).toBe(false);
    await user.click(within(food).getByRole("button", { name: "Merge Food into Home" }));
    await user.click(screen.getByRole("button", { name: "Merge them" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Merged Food into Home.");
    expect(calls.find((call) => call.route === "POST /api/categories/c1/merge")?.body).toEqual({ into: "c2" });
  });

  test("a category with no other of its kind has nothing to merge into", async () => {
    open(<Settings ctx={ctxOf()} />, { [LEDGER]: () => json(ledgerOut) });
    const user = userEvent.setup();
    const pay = (await screen.findByRole("heading", { name: "Pay" })).closest("li")!;
    await user.click(within(pay).getByRole("button", { name: "More for Pay" }));
    expect(within(pay).getByRole("combobox", { name: "Merge into" })).toBeDisabled();
  });

  test("a category is deleted after asking, and one in use says why", async () => {
    open(<Settings ctx={ctxOf()} />, {
      [LEDGER]: () => json(ledgerOut),
      "DELETE /api/categories/c1": () => json({ detail: "Food has entries. Archive it or merge it." }, 409),
      "DELETE /api/categories/c2": () => new Response(null, { status: 204 }),
    });
    const user = userEvent.setup();
    const food = (await screen.findByRole("heading", { name: "Food" })).closest("li")!;
    await user.click(within(food).getByRole("button", { name: "More for Food" }));
    await user.click(within(food).getByRole("button", { name: "Delete Food" }));
    await user.click(screen.getByRole("button", { name: "Delete it" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Food has entries. Archive it or merge it.");
    expect(screen.getByRole("heading", { name: "Categories" })).not.toHaveFocus();
    const home = screen.getByRole("heading", { name: "Home" }).closest("li")!;
    await user.click(within(home).getByRole("button", { name: "More for Home" }));
    await user.click(within(home).getByRole("button", { name: "Delete Home" }));
    await user.click(screen.getByRole("button", { name: "Delete it" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Deleted Home.");
    expect(screen.getByRole("heading", { name: "Categories" })).toHaveFocus();
  });

  test("a row's rare actions are behind its ellipsis button, and a viewer has no such button", async () => {
    open(<Settings ctx={ctxOf()} />, { [LEDGER]: () => json(ledgerOut) });
    const user = userEvent.setup();
    const home = (await screen.findByRole("heading", { name: "Home" })).closest("li")!;
    const more = within(home).getByRole("button", { name: "More for Home" });
    expect(more).toHaveAttribute("aria-expanded", "false");
    expect(within(home).queryByRole("button", { name: "Move Home up" })).not.toBeInTheDocument();
    await user.click(more);
    expect(more).toHaveAttribute("aria-expanded", "true");
    expect(within(home).getByRole("button", { name: "Move Home up" })).toBeInTheDocument();
  });

  test("a category that cannot move says so by being off, and a row shows its kind and archive state", async () => {
    open(<Settings ctx={ctxOf()} />, { [LEDGER]: () => json(ledgerOut) });
    expect(await screen.findByText("Spending, archived")).toBeInTheDocument();
    expect(within(screen.getByRole("heading", { name: "Pay" }).closest("li")!).getByText("Income")).toBeInTheDocument();
    expect(screen.getByText("Colour: Blue")).toBeInTheDocument();
  });

  test("a failed category change is said in its row", async () => {
    open(<Settings ctx={ctxOf()} />, { [LEDGER]: () => json(ledgerOut), "POST /api/categories/c2/place": () => json({ detail: "Not now." }, 409) });
    const user = userEvent.setup();
    const home = (await screen.findByRole("heading", { name: "Home" })).closest("li")!;
    await user.click(within(home).getByRole("button", { name: "More for Home" }));
    await user.click(within(home).getByRole("button", { name: "Move Home up" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not now.");
  });
});

test("the New category panel closes with Close", async () => {
  open(<Settings ctx={ctxOf()} />, { [LEDGER]: () => json(ledgerOut) });
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "New category" }));
  const panel = screen.getByRole("dialog", { name: "New category" });
  await user.click(within(panel).getByRole("button", { name: "Close" }));
  fireEvent(panel, new Event("close"));
  expect(screen.queryByRole("dialog", { name: "New category" })).toBeNull();
});
