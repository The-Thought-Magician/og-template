import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentProps } from "react";
import { expect, test, vi } from "vitest";
import { CardDialog } from "@/components/boards/card-dialog";
import { SessionProvider } from "@/components/session";
import type { Board, Card } from "@/lib/api";
import { config, json, serve, user } from "./server";

const plan: Board = {
  id: "b1",
  title: "Plan",
  colour: "blue",
  archived: false,
  template: false,
  shared: false,
  team_id: "t1",
  role: "member",
  lists: [{ id: "l1", title: "To do" }],
  labels: [],
  people: [{ user_id: "u1", name: "Ada", email: "ada@example.com", role: "owner" as const }],
  cards: [],
};
const sheet = (over: Partial<Card> = {}): Card => ({
  id: "c1",
  list_id: "l1",
  title: "Write the plan",
  due_at: null,
  due_done: false,
  label_ids: [],
  people_ids: [],
  checklist: { done: 0, total: 0 },
  comment_count: 0,
  file_count: 0,
  has_description: false,
  board_id: "b1",
  description: "",
  archived: false,
  checklists: [],
  links: [],
  comments: [],
  files: [],
  activity: [],
  ...over,
});

const attempt = async (change: () => Promise<unknown>) => {
  try {
    await change();
    return true;
  } catch {
    return false;
  }
};

type Props = ComponentProps<typeof CardDialog>;

function mount(card: Card = sheet(), base: Partial<Props> = {}) {
  serve({
    "GET /api/config": () => json(config),
    "GET /api/auth/me": () => json(user),
    "GET /api/teams/t1/boards": () => json([]),
    "GET /api/cards/c1": () => json(card),
  });
  const onClose = vi.fn();
  const props: Props = { board: plan, cardId: "c1", version: 1, act: vi.fn(attempt), move: vi.fn(async () => ""), onClose, ...base };
  const view = render(
    <SessionProvider>
      <CardDialog {...props} />
    </SessionProvider>,
  );
  return { onClose, unmount: view.unmount };
}

const dialog = () => screen.findByRole("dialog", { name: "Write the plan" });
const cancel = (element: HTMLElement) => fireEvent(element, new Event("cancel", { cancelable: true }));
/** An element on the page that can take the focus, as the card that opened the dialog is. */
function element(tag: "button" | "input") {
  const made = document.createElement(tag);
  document.body.append(made);
  return made;
}

test("gives focus back to the card when the page takes the dialog away without a close event", async () => {
  const opener = element("button");
  opener.focus();
  const { unmount, onClose } = mount();
  await dialog();
  unmount();
  expect(opener).toHaveFocus();
  expect(onClose).not.toHaveBeenCalled();
  opener.remove();
});

test("gives focus back once: after a close, going away later does not take the focus again", async () => {
  const opener = element("button");
  const other = element("input");
  opener.focus();
  const { unmount } = mount();
  await dialog();
  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(opener).toHaveFocus();
  other.focus();
  unmount();
  expect(other).toHaveFocus();
  opener.remove();
  other.remove();
});

/** The title button of a card on the board, as the lists show it. */
function titleButton(cardId: string) {
  const made = document.createElement("button");
  made.setAttribute("data-card-title", cardId);
  document.body.append(made);
  return made;
}

test("when the card that opened the dialog is gone, focus goes to the card's title button where it is now", async () => {
  const opener = element("button");
  opener.focus();
  const { onClose } = mount();
  await dialog();
  opener.remove();
  const title = titleButton("c1");
  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(onClose).toHaveBeenCalledTimes(1);
  expect(title).toHaveFocus();
  title.remove();
});

test("when the card is gone too, focus goes to the page's heading on closing", async () => {
  const opener = element("button");
  opener.focus();
  const heading = document.createElement("h1");
  heading.tabIndex = -1;
  document.body.append(heading);
  mount();
  await dialog();
  opener.remove();
  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(heading).toHaveFocus();
  heading.remove();
});

test("when the going-away card is no longer on the page, focus goes to the page's heading", async () => {
  const opener = element("button");
  opener.focus();
  const heading = document.createElement("h1");
  heading.tabIndex = -1;
  document.body.append(heading);
  const { unmount } = mount();
  await dialog();
  opener.remove();
  unmount();
  expect(heading).toHaveFocus();
  heading.remove();
});

test("when the page goes away with no heading, title or opener left, it does not throw", async () => {
  const opener = element("button");
  opener.focus();
  const { unmount } = mount();
  await dialog();
  opener.remove();
  expect(() => unmount()).not.toThrow();
});

test("asks once about every unsaved part and names all of them", async () => {
  const comment = { id: "m1", user_id: "u1", name: "Ada", text: "First thought", created_at: "2026-05-04T09:00:00Z" };
  mount(sheet({ comments: [comment] }));
  await userEvent.click(await screen.findByRole("button", { name: "Edit the description" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Description" }), " more");
  await userEvent.type(screen.getByRole("textbox", { name: "Write a comment" }), "New");
  await userEvent.click(screen.getByRole("button", { name: "Edit the comment by Ada" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Edit the comment by Ada" }), " again");
  cancel(await dialog());
  expect(screen.getByRole("group", { name: "Leave without saving the description, the change to the comment by Ada and the new comment?" })).toBeInTheDocument();
  expect(screen.getAllByRole("group")).toHaveLength(1);
});

test("names a new comment alone, and stops asking once the comment is cleared", async () => {
  const { onClose } = mount();
  await userEvent.type(await screen.findByRole("textbox", { name: "Write a comment" }), "New");
  cancel(await dialog());
  expect(screen.getByRole("group", { name: "Leave without saving the new comment?" })).toBeInTheDocument();
  await userEvent.clear(screen.getByRole("textbox", { name: "Write a comment" }));
  expect(screen.queryByRole("group")).toBeNull();
  cancel(screen.getByRole("dialog"));
  expect(onClose).toHaveBeenCalledTimes(1);
});

const packing = { id: "k1", title: "Packing", items: [{ id: "i1", text: "Tent", done: false }] };
const asks = (name: string) => expect(screen.getByRole("group", { name: `Leave without saving ${name}?` })).toBeInTheDocument();

test("asks about an unsaved title, and stops once the title is back as it was", async () => {
  const { onClose } = mount();
  await userEvent.click(await screen.findByRole("button", { name: "Edit the title" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Title" }), "!");
  cancel(await dialog());
  asks("the title");
  await userEvent.type(screen.getByRole("textbox", { name: "Title" }), "{backspace}");
  expect(screen.queryByRole("group")).toBeNull();
  cancel(screen.getByRole("dialog"));
  expect(onClose).toHaveBeenCalledTimes(1);
});

test("asks about an unsaved due date", async () => {
  mount();
  await userEvent.click(await screen.findByRole("button", { name: "Edit the due date" }));
  fireEvent.change(screen.getByLabelText("Due date and time"), { target: { value: "2030-01-02T10:00" } });
  cancel(await dialog());
  asks("the due date");
});

test("does not ask about a due date that is still the one shown", async () => {
  const { onClose } = mount(sheet({ due_at: "2030-01-02T10:00:00.000Z" }));
  await userEvent.click(await screen.findByRole("button", { name: "Edit the due date" }));
  cancel(await dialog());
  expect(screen.queryByRole("group")).toBeNull();
  expect(onClose).toHaveBeenCalledTimes(1);
});

test("asks about a changed checklist title and a new checklist title", async () => {
  mount(sheet({ checklists: [packing] }));
  await userEvent.click(await screen.findByRole("button", { name: "Edit the checklist Packing" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Title of Packing" }), "!");
  cancel(await dialog());
  asks("the checklist title");
});

test("asks about a new checklist title", async () => {
  mount(sheet({ checklists: [] }));
  await userEvent.click(await screen.findByRole("button", { name: "New checklist" }));
  await userEvent.type(await screen.findByRole("textbox", { name: "Title of the new checklist" }), "Trip");
  cancel(await dialog());
  asks("the checklist title");
});

test("asks about a new checklist item, and about a changed one", async () => {
  mount(sheet({ checklists: [packing] }));
  await userEvent.type(await screen.findByRole("textbox", { name: "New item in Packing" }), "Map");
  cancel(await dialog());
  asks("the checklist item");
  await userEvent.clear(screen.getByRole("textbox", { name: "New item in Packing" }));
  await userEvent.click(screen.getByRole("button", { name: "Edit the item Tent" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Text of Tent" }), "s");
  cancel(screen.getByRole("dialog"));
  asks("the checklist item");
});

test("asks about a changed label name and a new label name, and names a label change once", async () => {
  const labels = [
    { id: "x", name: "Urgent", colour: "red" as const },
    { id: "y", name: "Later", colour: "blue" as const },
  ];
  mount(sheet(), { board: { ...plan, labels } });
  await userEvent.click(await screen.findByRole("button", { name: "Change the labels" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Name of Urgent" }), "!");
  await userEvent.type(screen.getByRole("textbox", { name: "Name of Later" }), "!");
  cancel(await dialog());
  expect(screen.getByRole("group", { name: "Leave without saving the label name?" })).toBeInTheDocument();
  await userEvent.clear(screen.getByRole("textbox", { name: "Name of Urgent" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Name of Urgent" }), "Urgent");
  await userEvent.clear(screen.getByRole("textbox", { name: "Name of Later" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Name of Later" }), "Later");
  expect(screen.queryByRole("group")).toBeNull();
  await userEvent.type(screen.getByRole("textbox", { name: "Name of the new label" }), "Hot");
  cancel(screen.getByRole("dialog"));
  asks("the label name");
});

test("does not ask about a changed comment that is put back as it was", async () => {
  const comment = { id: "m1", user_id: "u1", name: "Ada", text: "First thought", created_at: "2026-05-04T09:00:00Z" };
  const { onClose } = mount(sheet({ comments: [comment] }));
  await userEvent.click(await screen.findByRole("button", { name: "Edit the comment by Ada" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Edit the comment by Ada" }), "!");
  await userEvent.type(screen.getByRole("textbox", { name: "Edit the comment by Ada" }), "{backspace}");
  cancel(await dialog());
  expect(onClose).toHaveBeenCalledTimes(1);
});
