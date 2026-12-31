import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import { TableView } from "@/components/boards/table";
import type { Board, CardSummary } from "@/lib/api";

const card = (over: Partial<CardSummary> & { id: string; list_id: string; title: string }): CardSummary => ({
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

const hour = 3_600_000;
const ada = { user_id: "u1", name: "Ada Lovelace", email: "ada@example.com", role: "member" as const };
const bob = { user_id: "u2", name: null, email: "bob@example.com", role: "viewer" as const };

// The lists are not in alphabetical order: Doing comes first on the board, Backlog second.
const lists = [
  { id: "l1", title: "Doing" },
  { id: "l2", title: "Backlog" },
];

// The board keeps its cards in the order of their lists, then their positions.
const cards = [
  card({ id: "a", list_id: "l1", title: "Write", label_ids: ["x"], people_ids: ["u1", "u2"], due_at: new Date(Date.now() - hour).toISOString(), checklist: { done: 2, total: 5 } }),
  card({ id: "c", list_id: "l1", title: "Ship", people_ids: ["u1"], due_at: new Date(Date.now() + 2 * hour).toISOString() }),
  card({ id: "b", list_id: "l2", title: "Test" }),
  card({ id: "d", list_id: "l2", title: "Thank", due_at: new Date(Date.now() + 120 * hour).toISOString(), due_done: true }),
];

const plan = (shown: CardSummary[] = cards): Board => ({
  id: "b1",
  title: "Plan",
  colour: "blue",
  archived: false,
  template: false,
  shared: false,
  team_id: "t1",
  role: "viewer",
  lists,
  labels: [{ id: "x", name: "Urgent", colour: "red" }],
  people: [ada, bob],
  cards: shown,
});

/** The titles in the order the table shows them. */
function titles() {
  return within(screen.getByRole("table")).getAllByRole("rowheader").map((cell) => cell.textContent);
}

test("shows every card in the order of the board, under a caption with the board's name", () => {
  render(<TableView board={plan()} onOpen={vi.fn()} />);
  expect(screen.getByRole("table", { name: "Cards on Plan" })).toBeInTheDocument();
  expect(titles()).toEqual(["Write", "Ship", "Test", "Thank"]);
});

test("the table scrolls sideways inside its own area", () => {
  render(<TableView board={plan()} onOpen={vi.fn()} />);
  expect(screen.getByRole("table").parentElement).toHaveClass("overflow-x-auto");
});

test("a due date is followed by a comma and then the due state", () => {
  render(<TableView board={plan()} onOpen={vi.fn()} />);
  const write = within(screen.getByRole("rowheader", { name: "Write" }).closest("tr")!);
  expect(write.getByText("Late").closest("td")).toHaveTextContent(/\d{4}, \d{1,2}:\d{2}\s?[AP]M, Late$/);
});

test("every cell of a row has the same vertical padding, so that the titles do not sit lower", () => {
  render(<TableView board={plan()} onOpen={vi.fn()} />);
  const row = screen.getByRole("rowheader", { name: "Write" }).closest("tr")!;
  for (const cell of Array.from(row.children)) expect(cell).toHaveClass("py-2");
});

test("the sort buttons are plain header text that underline on hover and focus", () => {
  render(<TableView board={plan()} onOpen={vi.fn()} />);
  expect(screen.getByRole("button", { name: "Due" })).toHaveClass("hover:underline", "focus:underline");
});

test("a card title opens that card", async () => {
  const onOpen = vi.fn();
  render(<TableView board={plan()} onOpen={onOpen} />);
  await userEvent.click(screen.getByRole("button", { name: "Ship" }));
  expect(onOpen).toHaveBeenCalledWith("c");
});

test("shows the list, label names, people by name or email, checklist progress and the due state in words", () => {
  render(<TableView board={plan()} onOpen={vi.fn()} />);
  const write = within(screen.getByRole("rowheader", { name: "Write" }).closest("tr")!);
  expect(write.getByText("Doing")).toBeInTheDocument();
  expect(write.getByText("Urgent")).toBeInTheDocument();
  expect(write.getByText("Ada Lovelace, bob@example.com")).toBeInTheDocument();
  expect(write.getByText("2 of 5")).toBeInTheDocument();
  expect(write.getByText("Late")).toBeInTheDocument();

  const ship = within(screen.getByRole("rowheader", { name: "Ship" }).closest("tr")!);
  expect(ship.getByText("Ada Lovelace")).toBeInTheDocument();
  expect(ship.getByText("Due soon")).toBeInTheDocument();
  expect(ship.getByText("None")).toBeInTheDocument();

  const thank = within(screen.getByRole("rowheader", { name: "Thank" }).closest("tr")!);
  expect(thank.getByText("Done")).toBeInTheDocument();
  expect(thank.getByText("Nobody")).toBeInTheDocument();

  const test = within(screen.getByRole("rowheader", { name: "Test" }).closest("tr")!);
  expect(test.getByText("No date")).toBeInTheDocument();
});

test("the first click on a column sorts it ascending, the next descending, and aria-sort says so", async () => {
  render(<TableView board={plan()} onOpen={vi.fn()} />);
  const header = screen.getByRole("columnheader", { name: "Title" });
  expect(header).not.toHaveAttribute("aria-sort");

  await userEvent.click(screen.getByRole("button", { name: "Title" }));
  expect(titles()).toEqual(["Ship", "Test", "Thank", "Write"]);
  expect(header).toHaveAttribute("aria-sort", "ascending");

  await userEvent.click(screen.getByRole("button", { name: "Title" }));
  expect(titles()).toEqual(["Write", "Thank", "Test", "Ship"]);
  expect(header).toHaveAttribute("aria-sort", "descending");
});

test("sorting by list follows the position of the lists, not their names", async () => {
  render(<TableView board={plan()} onOpen={vi.fn()} />);
  await userEvent.click(screen.getByRole("button", { name: "List" }));
  // Doing is first on the board, so its cards come first; Backlog would come first by name.
  expect(titles()).toEqual(["Write", "Ship", "Test", "Thank"]);
  expect(screen.getByRole("columnheader", { name: "List" })).toHaveAttribute("aria-sort", "ascending");

  await userEvent.click(screen.getByRole("button", { name: "List" }));
  expect(titles()).toEqual(["Test", "Thank", "Write", "Ship"]);
});

test("sorting by due date keeps a card without a date last, in both directions", async () => {
  render(<TableView board={plan()} onOpen={vi.fn()} />);
  await userEvent.click(screen.getByRole("button", { name: "Due" }));
  expect(titles()).toEqual(["Write", "Ship", "Thank", "Test"]);

  await userEvent.click(screen.getByRole("button", { name: "Due" }));
  expect(titles()).toEqual(["Thank", "Ship", "Write", "Test"]);
});

test("a column that is not the sorted one has no sort mark, and sorting another column moves the mark", async () => {
  render(<TableView board={plan()} onOpen={vi.fn()} />);
  await userEvent.click(screen.getByRole("button", { name: "Title" }));
  await userEvent.click(screen.getByRole("button", { name: "Due" }));
  expect(screen.getByRole("columnheader", { name: "Title" })).not.toHaveAttribute("aria-sort");
  expect(screen.getByRole("columnheader", { name: "Due" })).toHaveAttribute("aria-sort", "ascending");
});

test("a board with no cards says so in the table", () => {
  render(<TableView board={plan([])} onOpen={vi.fn()} />);
  expect(screen.getByText("No cards.")).toBeInTheDocument();
  expect(screen.queryAllByRole("rowheader")).toHaveLength(0);
});
