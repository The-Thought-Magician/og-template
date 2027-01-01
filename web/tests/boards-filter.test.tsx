import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { expect, test, vi } from "vitest";
import { empty, type Filter, FilterBar, matches, NOBODY } from "@/components/boards/filter";
import type { Board, CardSummary } from "@/lib/api";
import { open } from "./server";

const hour = 3_600_000;
const now = new Date();
const inHours = (hours: number) => new Date(now.getTime() + hours * hour).toISOString();

const card = (over: Partial<CardSummary> & { id: string; title: string }): CardSummary => ({
  list_id: "l1",
  due_at: null,
  due_done: false,
  label_ids: [],
  people_ids: [],
  checklist: { done: 0, total: 0 },
  comment_count: 0,
  file_count: 0,
  has_description: false,
  ...over,
});

const ada = { user_id: "u1", name: "Ada Lovelace", email: "ada@example.com", role: "member" as const };
const bob = { user_id: "u2", name: null, email: "bob@example.com", role: "member" as const };

const cards: CardSummary[] = [
  card({ id: "a", title: "Write the notes", label_ids: ["x"], people_ids: ["u1"], due_at: inHours(-1) }),
  card({ id: "b", title: "Test the build", label_ids: ["y"], people_ids: ["u1", "u2"], due_at: inHours(2) }),
  card({ id: "c", title: "Ship it", label_ids: ["x", "y"], people_ids: [] }),
  card({ id: "d", title: "Thank everyone", people_ids: ["u2"], due_done: true, due_at: inHours(-1) }),
];

const board: Board = {
  id: "b1",
  title: "Plan",
  colour: "blue",
  archived: false,
  template: false,
  shared: false,
  team_id: "t1",
  role: "member",
  lists: [{ id: "l1", title: "To do" }],
  labels: [
    { id: "x", name: "Urgent", colour: "red" },
    { id: "y", name: "Later", colour: "green" },
  ],
  people: [ada, bob],
  cards,
};

/** The bar with the filter kept in state, as the page keeps it. `onChange` sees every new filter. */
function Bar({ start = board, onChange = vi.fn() }: { start?: Board; onChange?: (filter: Filter) => void }) {
  const [filter, setFilter] = useState(empty);
  return (
    <FilterBar
      board={start}
      filter={filter}
      onChange={(next) => {
        setFilter(next);
        onChange(next);
      }}
    />
  );
}

/** Opens the Filters button, as a person does to reach the choices. */
async function openFilters() {
  await userEvent.click(await screen.findByRole("button", { name: /^Filters/ }));
}

test("the count and the buttons share one row, which the search box shares too on a computer", async () => {
  open(<Bar />);
  const count = await screen.findByText(/^Showing /);
  const row = count.parentElement!.parentElement!;
  expect(count.parentElement).toContainElement(screen.getByRole("button", { name: /^Filters/ }));
  expect(row).toContainElement(screen.getByRole("searchbox", { name: "Search titles" }));
});

test("shows how many cards show, and Clear shows them all again", async () => {
  open(<Bar />);
  expect(await screen.findByText("Showing 4 of 4 cards.")).toBeInTheDocument();
  await userEvent.type(screen.getByRole("searchbox", { name: "Search titles" }), "ship");
  expect(screen.getByText("Showing 1 of 4 cards.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Clear" }));
  expect(screen.getByRole("searchbox", { name: "Search titles" })).toHaveValue("");
  expect(screen.getByText("Showing 4 of 4 cards.")).toBeInTheDocument();
});

test("finds titles whatever the case, and ignores spaces around the text", async () => {
  open(<Bar />);
  await userEvent.type(await screen.findByRole("searchbox", { name: "Search titles" }), "  TEST  ");
  expect(screen.getByText("Showing 1 of 4 cards.")).toBeInTheDocument();
});

test("says that descriptions are searched on the boards page, with a link there", async () => {
  open(<Bar />);
  await openFilters();
  expect(await screen.findByRole("link", { name: "boards page" })).toHaveAttribute("href", "/boards");
});

test("a card with any one of the chosen labels shows", async () => {
  open(<Bar />);
  await openFilters();
  await userEvent.click(await screen.findByRole("checkbox", { name: "Urgent" }));
  expect(screen.getByText("Showing 2 of 4 cards.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("checkbox", { name: "Later" }));
  expect(screen.getByText("Showing 3 of 4 cards.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("checkbox", { name: "Urgent" }));
  expect(screen.getByText("Showing 2 of 4 cards.")).toBeInTheDocument();
});

test("a card with any one of the chosen people shows, and Nobody is the cards with nobody on them", async () => {
  open(<Bar />);
  await openFilters();
  await userEvent.click(await screen.findByRole("checkbox", { name: "bob@example.com" }));
  expect(screen.getByText("Showing 2 of 4 cards.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("checkbox", { name: "Nobody" }));
  expect(screen.getByText("Showing 3 of 4 cards.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("checkbox", { name: "bob@example.com" }));
  expect(screen.getByText("Showing 1 of 4 cards.")).toBeInTheDocument();
});

test("a card shows only when it has the text, a chosen label and a chosen person", async () => {
  open(<Bar />);
  await openFilters();
  const text = await screen.findByRole("searchbox", { name: "Search titles" });
  await userEvent.type(text, "test");
  await userEvent.click(screen.getByRole("checkbox", { name: "Later" }));
  await userEvent.click(screen.getByRole("checkbox", { name: "Ada Lovelace" }));
  expect(screen.getByText("Showing 1 of 4 cards.")).toBeInTheDocument();
  await userEvent.clear(text);
  await userEvent.type(text, "ship");
  expect(screen.getByText("Showing 0 of 4 cards.")).toBeInTheDocument();
});

test("a due choice shows the cards that are late, due soon or have no date, any of them", async () => {
  open(<Bar />);
  await openFilters();
  await userEvent.click(await screen.findByRole("checkbox", { name: "Late" }));
  expect(screen.getByText("Showing 1 of 4 cards.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("checkbox", { name: "Due soon" }));
  expect(screen.getByText("Showing 2 of 4 cards.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("checkbox", { name: "No date" }));
  expect(screen.getByText("Showing 3 of 4 cards.")).toBeInTheDocument();
});

test("the labels are offered only when the board has labels", async () => {
  open(<Bar start={{ ...board, labels: [] }} />);
  await openFilters();
  await screen.findByRole("checkbox", { name: "Late" });
  expect(screen.queryByRole("group", { name: "Labels" })).toBeNull();
  expect(screen.queryByRole("checkbox", { name: "Urgent" })).toBeNull();
});

test("the labels, people and due choices start behind a Filters button that says how many are on", async () => {
  open(<Bar />);
  const button = await screen.findByRole("button", { name: "Filters" });
  expect(button).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("checkbox", { name: "Urgent" })).toBeNull();
  await userEvent.click(button);
  expect(button).toHaveAttribute("aria-expanded", "true");
  const panel = document.getElementById(button.getAttribute("aria-controls") ?? "");
  expect(panel).toContainElement(screen.getByRole("checkbox", { name: "Urgent" }));
  await userEvent.click(screen.getByRole("checkbox", { name: "Urgent" }));
  await userEvent.click(screen.getByRole("checkbox", { name: "Late" }));
  expect(screen.getByRole("button", { name: "Filters, 2 on" })).toHaveAttribute("aria-expanded", "true");
  await userEvent.click(screen.getByRole("button", { name: "Filters, 2 on" }));
  expect(screen.queryByRole("checkbox", { name: "Urgent" })).toBeNull();
  expect(screen.getByRole("button", { name: "Filters, 2 on" })).toBeInTheDocument();
});

test("the Filters button says only Filters again when nothing is chosen", async () => {
  open(<Bar />);
  await openFilters();
  await userEvent.click(screen.getByRole("checkbox", { name: "Late" }));
  expect(screen.getByRole("button", { name: "Filters, 1 on" })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("checkbox", { name: "Late" }));
  expect(screen.getByRole("button", { name: "Filters" })).toBeInTheDocument();
});

test("Clear shows only while something is chosen or typed", async () => {
  open(<Bar />);
  const search = await screen.findByRole("searchbox", { name: "Search titles" });
  const row = search.closest("label")!.parentElement!;
  expect(within(row).queryByRole("button", { name: "Clear" })).toBeNull();
  await openFilters();
  await userEvent.click(screen.getByRole("checkbox", { name: "Late" }));
  expect(within(row).getByRole("button", { name: "Clear" })).toBeInTheDocument();
  await userEvent.click(within(row).getByRole("button", { name: "Clear" }));
  expect(within(row).queryByRole("button", { name: "Clear" })).toBeNull();
  await userEvent.type(search, "a");
  expect(within(row).getByRole("button", { name: "Clear" })).toBeInTheDocument();
});

test("the search, the count, the Filters button and Clear share one row", async () => {
  open(<Bar />);
  const search = await screen.findByRole("searchbox", { name: "Search titles" });
  await userEvent.type(search, "a");
  const row = search.closest("label")!.parentElement!;
  expect(within(row).getByText("Showing 1 of 4 cards.")).toBeInTheDocument();
  expect(within(row).getByRole("button", { name: "Filters" })).toBeInTheDocument();
  expect(within(row).getByRole("button", { name: "Clear" })).toBeInTheDocument();
});

test("each change of the filter is passed on as the whole new filter", async () => {
  const onChange = vi.fn();
  open(<Bar onChange={onChange} />);
  await userEvent.type(await screen.findByRole("searchbox", { name: "Search titles" }), "a");
  expect(onChange).toHaveBeenLastCalledWith({ ...empty, text: "a" });
  await openFilters();
  await userEvent.click(screen.getByRole("checkbox", { name: "Late" }));
  expect(onChange).toHaveBeenLastCalledWith({ ...empty, text: "a", due: ["late"] });
});

test("matches checks the text, each kind of choice and the due states on their own", () => {
  const [written, tested, shipped, thanked] = cards;
  expect(matches(shipped, empty, now)).toBe(true);
  expect(matches(shipped, { ...empty, text: "SHIP" }, now)).toBe(true);
  expect(matches(shipped, { ...empty, text: "write" }, now)).toBe(false);
  expect(matches(shipped, { ...empty, labels: ["y"] }, now)).toBe(true);
  expect(matches(shipped, { ...empty, labels: ["z"] }, now)).toBe(false);
  expect(matches(shipped, { ...empty, people: [NOBODY] }, now)).toBe(true);
  expect(matches(written, { ...empty, people: [NOBODY] }, now)).toBe(false);
  expect(matches(written, { ...empty, people: ["u1"] }, now)).toBe(true);
  expect(matches(tested, { ...empty, people: ["u1"] }, now)).toBe(true);
  expect(matches(thanked, { ...empty, people: ["u1"] }, now)).toBe(false);
  expect(matches(written, { ...empty, due: ["late"] }, now)).toBe(true);
  expect(matches(tested, { ...empty, due: ["late"] }, now)).toBe(false);
  expect(matches(tested, { ...empty, due: ["soon"] }, now)).toBe(true);
  expect(matches(thanked, { ...empty, due: ["late"] }, now)).toBe(false);
  expect(matches(shipped, { ...empty, due: ["none"] }, now)).toBe(true);
  expect(matches(written, { ...empty, due: ["none"] }, now)).toBe(false);
});
