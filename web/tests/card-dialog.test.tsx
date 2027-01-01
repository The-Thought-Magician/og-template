import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentProps } from "react";
import { expect, test, vi } from "vitest";
import { CardDialog } from "@/components/boards/card-dialog";
import { SessionProvider } from "@/components/session";
import type { Board, Card } from "@/lib/api";
import { config, json, serve, user } from "./server";

const people = [
  { user_id: "u1", name: "Ada", email: "ada@example.com", role: "owner" as const },
  { user_id: "u2", name: null, email: "bo@example.com", role: "member" as const },
];
const plan: Board = {
  id: "b1",
  title: "Plan",
  colour: "blue",
  archived: false,
  template: false,
  shared: false,
  team_id: "t1",
  role: "member",
  lists: [
    { id: "l1", title: "To do" },
    { id: "l2", title: "Doing" },
  ],
  labels: [{ id: "x1", name: "Urgent", colour: "red" }],
  people,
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

type Props = ComponentProps<typeof CardDialog>;
type Routes = Parameters<typeof serve>[0];

/** Runs a change the way the page does, and answers whether it worked. */
const attempt = async (change: () => Promise<unknown>) => {
  try {
    await change();
    return true;
  } catch {
    return false;
  }
};

/** A reading that the test answers by hand, when it chooses. */
function held() {
  let send!: (response: Response) => void;
  const pending = new Promise<Response>((resolve) => {
    send = resolve;
  });
  return { answer: () => pending, send };
}

function mount(routes: Routes = {}, base: Partial<Props> = {}, extra: object = {}) {
  const calls = serve({
    "GET /api/config": () => json({ ...config, ...extra }),
    "GET /api/auth/me": () => json(user),
    "GET /api/teams/t1/boards": () => json([]),
    "GET /api/cards/c1": () => json(sheet()),
    ...routes,
  });
  const onClose = vi.fn();
  const change = vi.fn(attempt);
  const move = vi.fn(async () => "");
  let current: Props = { board: plan, cardId: "c1", version: 1, act: change, move, onClose, ...base };
  const page = (props: Props) => (
    <SessionProvider>
      <CardDialog {...props} />
    </SessionProvider>
  );
  const view = render(page(current));
  return {
    calls,
    onClose,
    move,
    change,
    rerender(over: Partial<Props>) {
      current = { ...current, ...over };
      view.rerender(page(current));
    },
  };
}

const dialog = () => screen.findByRole("dialog", { name: "Write the plan" });
const cancel = (element: HTMLElement) => fireEvent(element, new Event("cancel", { cancelable: true }));

test("opens as a dialog named by the card's title", async () => {
  mount();
  expect(await dialog()).toBeInTheDocument();
});

test("closes with Close, tells the page, and gives focus back to the card that opened it", async () => {
  const opener = document.createElement("button");
  document.body.append(opener);
  opener.focus();
  const { onClose } = mount();
  await dialog();
  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(onClose).toHaveBeenCalledTimes(1);
  expect(opener).toHaveFocus();
  opener.remove();
});

test("the status line stays for screen readers, and leaves no gap while it is empty", async () => {
  mount();
  expect(within(await dialog()).getByRole("status")).toHaveClass("empty:hidden");
});

test("closes with Escape", async () => {
  const { onClose } = mount();
  cancel(await dialog());
  expect(onClose).toHaveBeenCalledTimes(1);
});

test("Escape with unsaved text asks, and every Escape in a row asks again without closing", async () => {
  const { onClose } = mount();
  await userEvent.click(await screen.findByRole("button", { name: "Edit the description" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Description" }), " more");
  await userEvent.keyboard("{Escape}");
  await userEvent.keyboard("{Escape}");
  await userEvent.keyboard("{Escape}");
  expect(screen.getByText("Leave without saving the description?")).toBeInTheDocument();
  expect(await dialog()).toHaveAttribute("open");
  expect(onClose).not.toHaveBeenCalled();
});

test("Escape a moment after the last typed letter still asks, before the page has drawn the new text", async () => {
  const { onClose } = mount();
  await userEvent.click(await screen.findByRole("button", { name: "Edit the description" }));
  const field = screen.getByRole("textbox", { name: "Description" }) as HTMLTextAreaElement;
  const setValue = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!;
  // The letter arrives outside act, so only the page's own microtasks run before Escape.
  setValue.call(field, "Write more");
  field.dispatchEvent(new Event("input", { bubbles: true }));
  for (let step = 0; step < 5; step++) await Promise.resolve();
  fireEvent.keyDown(document, { key: "Escape" });
  expect(onClose).not.toHaveBeenCalled();
  expect(await dialog()).toHaveAttribute("open");
  expect(screen.getByText("Leave without saving the description?")).toBeInTheDocument();
});

test("one Escape without unsaved text closes the card at once", async () => {
  const { onClose } = mount();
  await dialog();
  await userEvent.keyboard("{Escape}");
  expect(onClose).toHaveBeenCalledTimes(1);
});

test("Escape while text is being composed does nothing", async () => {
  const { onClose } = mount();
  await dialog();
  fireEvent.keyDown(document, { key: "Escape", isComposing: true });
  expect(onClose).not.toHaveBeenCalled();
  expect(await dialog()).toHaveAttribute("open");
});

test("Escape that another handler already prevented does nothing", async () => {
  const took = (event: KeyboardEvent) => event.preventDefault();
  document.addEventListener("keydown", took);
  const { onClose } = mount();
  await dialog();
  fireEvent.keyDown(document, { key: "Escape" });
  document.removeEventListener("keydown", took);
  expect(onClose).not.toHaveBeenCalled();
  expect(await dialog()).toHaveAttribute("open");
});

test("closes on a click on the backdrop, but not on a click on the card", async () => {
  const { onClose } = mount();
  const element = await dialog();
  await userEvent.click(screen.getByRole("heading", { name: "Write the plan" }));
  expect(onClose).not.toHaveBeenCalled();
  await userEvent.click(element);
  expect(onClose).toHaveBeenCalledTimes(1);
});

test("closes while the card is still loading, without asking", async () => {
  const { onClose } = mount({ "GET /api/cards/c1": held().answer });
  cancel(await screen.findByRole("dialog"));
  expect(onClose).toHaveBeenCalledTimes(1);
});

test("asks before closing with a description that is not saved, and closes when told to leave", async () => {
  const { onClose } = mount();
  await userEvent.click(await screen.findByRole("button", { name: "Edit the description" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Description" }), " more");
  cancel(await dialog());
  expect(screen.getByText("Leave without saving the description?")).toBeInTheDocument();
  expect(onClose).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Keep editing" }));
  expect(screen.queryByText("Leave without saving the description?")).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  await userEvent.click(screen.getByRole("button", { name: "Leave without saving" }));
  expect(onClose).toHaveBeenCalledTimes(1);
});

test("closes without asking when the description is the saved one", async () => {
  const { onClose } = mount();
  await userEvent.click(await screen.findByRole("button", { name: "Edit the description" }));
  cancel(await dialog());
  expect(onClose).toHaveBeenCalledTimes(1);
});

test("does not ask about a description that was being edited for another card", async () => {
  const { onClose, rerender } = mount({ "GET /api/cards/c2": () => json(sheet({ id: "c2", title: "Second card" })) });
  await userEvent.click(await screen.findByRole("button", { name: "Edit the description" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Description" }), " more");
  rerender({ cardId: "c2" });
  await screen.findByRole("dialog", { name: "Second card" });
  cancel(screen.getByRole("dialog"));
  expect(onClose).toHaveBeenCalledTimes(1);
});

test("shows the files only while files are on", async () => {
  mount({}, {}, { files: true });
  expect(await screen.findByRole("heading", { name: "Files" })).toBeInTheDocument();
});

test("has no files section while files are off", async () => {
  mount();
  await dialog();
  expect(screen.queryByRole("heading", { name: "Files" })).toBeNull();
});
