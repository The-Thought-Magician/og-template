import { fireEvent, render, screen, waitFor } from "@testing-library/react";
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
  const move = vi.fn();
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

test("says it is loading until the card has been read", async () => {
  const reading = held();
  mount({ "GET /api/cards/c1": reading.answer });
  expect(await screen.findByRole("dialog", { name: "Card" })).toHaveTextContent("Loading");
  reading.send(json(sheet()));
  await dialog();
  expect(screen.queryByText("Loading")).toBeNull();
});

test("says why the first reading failed", async () => {
  mount({ "GET /api/cards/c1": () => json({ detail: "The server is busy. Try again." }, 503) });
  expect(await screen.findByRole("alert")).toHaveTextContent("The server is busy. Try again.");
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

test("closes with Escape", async () => {
  const { onClose } = mount();
  cancel(await dialog());
  expect(onClose).toHaveBeenCalledTimes(1);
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

test("says the card is no longer here, and can be closed", async () => {
  const { onClose } = mount({ "GET /api/cards/c1": () => json({ detail: "Not found." }, 404) });
  expect(await screen.findByText("This card is no longer here.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(onClose).toHaveBeenCalled();
});

test("keeps the card on screen and says why when a later reading fails", async () => {
  const { rerender } = mount({
    "GET /api/cards/c1": [() => json(sheet()), () => json({ detail: "The server is busy. Try again." }, 503)],
  });
  await dialog();
  rerender({ version: 2 });
  expect(await screen.findByRole("alert")).toHaveTextContent("The server is busy. Try again.");
  expect(screen.getByRole("textbox", { name: "Title" })).toHaveValue("Write the plan");
});

test("reads the card again when the version changes", async () => {
  const { calls, rerender } = mount();
  await dialog();
  rerender({ version: 2 });
  await waitFor(() => expect(calls.filter((call) => call.route === "GET /api/cards/c1")).toHaveLength(2));
});

test("never shows a reading that answered before a newer one, even when it answers last", async () => {
  const older = held();
  const { rerender } = mount({ "GET /api/cards/c1": [older.answer, () => json(sheet({ title: "Newer" }))] });
  await screen.findByRole("dialog", { name: "Card" });
  rerender({ version: 2 });
  expect(await screen.findByRole("dialog", { name: "Newer" })).toBeInTheDocument();
  older.send(json(sheet({ title: "Older" })));
  await waitFor(() => expect(screen.getByRole("dialog", { name: "Newer" })).toBeInTheDocument());
  expect(screen.queryByRole("dialog", { name: "Older" })).toBeNull();
});

test("shows another card when the id changes, drops the text typed for the old one, and ignores its late reading", async () => {
  const late = held();
  const { rerender } = mount({
    "GET /api/cards/c1": [() => json(sheet()), late.answer],
    "GET /api/cards/c2": () => json(sheet({ id: "c2", title: "Second card" })),
  });
  await userEvent.type(await screen.findByRole("textbox", { name: "Title" }), " draft");
  rerender({ version: 2 });
  rerender({ cardId: "c2" });
  expect(await screen.findByRole("dialog", { name: "Second card" })).toBeInTheDocument();
  expect(screen.getByRole("textbox", { name: "Title" })).toHaveValue("Second card");
  late.send(json(sheet({ title: "Late" })));
  await waitFor(() => expect(screen.getByRole("dialog", { name: "Second card" })).toBeInTheDocument());
  expect(screen.queryByRole("dialog", { name: "Late" })).toBeNull();
});

test("keeps what is typed while the card is read again, and shows the new title when nothing is typed", async () => {
  const { rerender } = mount({
    "GET /api/cards/c1": [() => json(sheet()), () => json(sheet({ title: "Renamed elsewhere" }))],
  });
  await userEvent.type(await screen.findByRole("textbox", { name: "Title" }), " draft");
  await userEvent.type(screen.getByRole("textbox", { name: "Write a comment" }), "Half a thought");
  rerender({ version: 2 });
  await waitFor(() => expect(screen.getByRole("textbox", { name: "Write a comment" })).toHaveValue("Half a thought"));
  expect(screen.getByRole("textbox", { name: "Title" })).toHaveValue("Write the plan draft");
});

test("closes when the card has moved to another board", async () => {
  const { onClose, rerender } = mount({
    "GET /api/cards/c1": [() => json(sheet()), () => json(sheet({ board_id: "b2" }))],
  });
  await dialog();
  rerender({ version: 2 });
  await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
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

test("ignores a late failed reading of a card that is no longer shown", async () => {
  const late = held();
  const { rerender } = mount({
    "GET /api/cards/c1": late.answer,
    "GET /api/cards/c2": () => json(sheet({ id: "c2", title: "Second card" })),
  });
  await screen.findByRole("dialog", { name: "Card" });
  rerender({ cardId: "c2" });
  expect(await screen.findByRole("dialog", { name: "Second card" })).toBeInTheDocument();
  late.send(json({ detail: "The server is busy. Try again." }, 503));
  await waitFor(() => expect(screen.getByRole("dialog", { name: "Second card" })).toBeInTheDocument());
  expect(screen.queryByRole("alert")).toBeNull();
});
