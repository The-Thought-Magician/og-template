import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { SharedBoardView } from "@/components/boards/shared-board";
import type { SharedBoard } from "@/lib/api";

// A board shared by its link: its lists, cards and labels, all read only.
const shared: SharedBoard = {
  title: "Shop opening",
  colour: "green",
  lists: [
    { id: "l1", title: "To do" },
    { id: "l2", title: "Done" },
  ],
  labels: [
    { id: "lb1", name: "Urgent", colour: "red" },
    { id: "lb2", name: "Design", colour: "blue" },
  ],
  cards: [
    {
      id: "c1",
      list_id: "l1",
      title: "Order the sign",
      description: "Two quotes are in.",
      due_at: "2027-01-05T09:00:00Z",
      due_done: false,
      label_ids: ["lb1"],
      people: ["Ada"],
      checklists: [{ title: "Before ordering", items: [{ text: "Measure the wall", done: true }, { text: "Ask the landlord", done: false }] }],
      comments: [{ name: "Ada", text: "Looks good", created_at: "2026-12-30T10:00:00Z" }],
      links: [{ name: "Quote", url: "https://example.com/quote" }],
      files: 1,
    },
    {
      id: "c2",
      list_id: "l2",
      title: "Sign the lease",
      description: "",
      due_at: "2026-12-31T09:00:00Z",
      due_done: true,
      label_ids: [],
      people: [],
      checklists: [],
      comments: [],
      links: [],
      files: 0,
    },
    {
      id: "c3",
      list_id: "l1",
      title: "Call the electrician",
      description: "",
      due_at: null,
      due_done: false,
      label_ids: [],
      people: [],
      checklists: [],
      comments: [],
      links: [],
      files: 2,
    },
  ],
};

test("shows each list with its cards, their labels and their due dates", async () => {
  render(<SharedBoardView board={shared} />);
  const todo = screen.getByRole("region", { name: "To do" });
  expect(screen.getByRole("heading", { name: "Shop opening" })).toBeInTheDocument();
  expect(todo).toHaveTextContent("Order the sign");
  expect(todo).toHaveTextContent("Call the electrician");
  expect(todo).toHaveTextContent("Urgent");
  expect(todo).toHaveTextContent("Due: ");
  expect(screen.getByRole("region", { name: "Done" })).toHaveTextContent("Done: ");
});

test("opens a card in a dialog with its parts, and gives the focus back when it closes", async () => {
  render(<SharedBoardView board={shared} />);
  await userEvent.click(screen.getByRole("button", { name: "Order the sign" }));
  const dialog = screen.getByRole("dialog", { name: "Order the sign" });
  expect(dialog).toHaveTextContent("Two quotes are in.");
  expect(dialog).toHaveTextContent("People: Ada");
  expect(dialog).toHaveTextContent("Looks good");
  expect(screen.getByRole("link", { name: "Quote" })).toHaveAttribute("href", "https://example.com/quote");
  expect(dialog).toHaveTextContent("1 file");
  expect(screen.getByRole("checkbox", { name: "Measure the wall" })).toBeChecked();
  expect(screen.getByRole("checkbox", { name: "Measure the wall" })).toBeDisabled();
  expect(screen.getByRole("checkbox", { name: "Ask the landlord" })).not.toBeChecked();

  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Order the sign" })).toHaveFocus();
});

test("a card with little in it shows only what it has, and a count of files", async () => {
  render(<SharedBoardView board={shared} />);
  await userEvent.click(screen.getByRole("button", { name: "Call the electrician" }));
  const dialog = screen.getByRole("dialog", { name: "Call the electrician" });
  expect(dialog).toHaveTextContent("2 files");
  expect(dialog).not.toHaveTextContent("People:");
  expect(dialog).not.toHaveTextContent("Comments");
  expect(dialog).not.toHaveTextContent("Links");
});

test("a card that is done shows Done for its date", async () => {
  render(<SharedBoardView board={shared} />);
  await userEvent.click(screen.getByRole("button", { name: "Sign the lease" }));
  expect(screen.getByRole("dialog", { name: "Sign the lease" })).toHaveTextContent("Done: ");
});

test("a click on the backdrop closes the card, and a click inside it does not", async () => {
  render(<SharedBoardView board={shared} />);
  await userEvent.click(screen.getByRole("button", { name: "Order the sign" }));
  const dialog = screen.getByRole("dialog", { name: "Order the sign" });
  await userEvent.click(screen.getByRole("heading", { name: "Order the sign" }));
  expect(dialog).toBeInTheDocument();
  await userEvent.click(dialog);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});
