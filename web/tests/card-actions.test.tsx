import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentProps } from "react";
import { expect, test, vi } from "vitest";
import { CardDialog } from "@/components/boards/card-dialog";
import { SessionProvider } from "@/components/session";
import type { Board, Card } from "@/lib/api";
import { config, json, serve, user } from "./server";

const people = [{ user_id: "u1", name: "Ada", email: "ada@example.com", role: "owner" as const }];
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
  labels: [],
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

const attempt = async (change: () => Promise<unknown>) => {
  try {
    await change();
    return true;
  } catch {
    return false;
  }
};
const saved = () => new Response(null, { status: 204 });
const refused = (detail: string, status: number) => () => json({ detail }, status);

function mount(routes: Routes = {}, base: Partial<Props> = {}) {
  const calls = serve({
    "GET /api/config": () => json(config),
    "GET /api/auth/me": () => json(user),
    "GET /api/teams/t1/boards": () => json([{ id: "b1", title: "Plan", colour: "blue", archived: false }]),
    "GET /api/cards/c1": () => json(sheet()),
    ...routes,
  });
  const move = vi.fn(async () => "");
  const onClose = vi.fn();
  const props: Props = { board: plan, cardId: "c1", version: 1, act: vi.fn(attempt), move, onClose, ...base };
  const view = render(
    <SessionProvider>
      <CardDialog {...props} />
    </SessionProvider>,
  );
  return { calls, move, onClose, unmount: view.unmount };
}

const sent = (calls: ReturnType<typeof mount>["calls"]) => calls.filter((call) => !call.route.startsWith("GET"));
const actions = () => screen.findByRole("region", { name: "Move and archive" });
const viewer = { ...plan, role: "viewer" as const };

test("moves the card to a place on its board, through the form", async () => {
  const { move } = mount();
  await userEvent.selectOptions(await screen.findByRole("combobox", { name: "List" }), "l2");
  await userEvent.click(screen.getByRole("button", { name: "Move" }));
  expect(move).toHaveBeenCalledWith("c1", "l2", null);
});

test("an archived card has no move form", async () => {
  mount({ "GET /api/cards/c1": () => json(sheet({ archived: true })) });
  await actions();
  expect(screen.queryByRole("form", { name: "Move the card" })).toBeNull();
});

test("archives a card and says so", async () => {
  const { calls } = mount({ "POST /api/cards/c1": saved });
  await userEvent.click(await screen.findByRole("button", { name: "Archive" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Archived the card.");
  expect(sent(calls)[0].body).toEqual({ archived: true });
});

test("says why a card could not be archived", async () => {
  mount({ "POST /api/cards/c1": refused("Another change came first. Read the card again.", 409) });
  await userEvent.click(await screen.findByRole("button", { name: "Archive" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
});

test("brings an archived card back, and says so", async () => {
  const { calls } = mount({
    "GET /api/cards/c1": () => json(sheet({ archived: true })),
    "POST /api/cards/c1": saved,
  });
  await userEvent.click(await screen.findByRole("button", { name: "Bring back" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Brought the card back.");
  expect(sent(calls)[0].body).toEqual({ archived: false });
});

test("says why a card could not be brought back", async () => {
  mount({
    "GET /api/cards/c1": () => json(sheet({ archived: true })),
    "POST /api/cards/c1": refused("The list is archived.", 409),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Bring back" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The list is archived.");
});

test("deletes an archived card only after asking, then closes the dialog", async () => {
  const { calls, onClose } = mount({
    "GET /api/cards/c1": () => json(sheet({ archived: true })),
    "DELETE /api/cards/c1": saved,
  });
  await userEvent.click(await screen.findByRole("button", { name: "Delete the card" }));
  const question = screen.getByRole("group", { name: "Delete this card for good? This cannot be undone." });
  await userEvent.click(within(question).getByRole("button", { name: "Yes, delete" }));
  await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  expect(sent(calls)[0].route).toBe("DELETE /api/cards/c1");
});

test("keeps an archived card when the deletion is not wanted", async () => {
  const { calls, onClose } = mount({
    "GET /api/cards/c1": () => json(sheet({ archived: true })),
    "DELETE /api/cards/c1": saved,
  });
  await userEvent.click(await screen.findByRole("button", { name: "Delete the card" }));
  await userEvent.click(screen.getByRole("button", { name: "Keep it" }));
  expect(sent(calls)).toEqual([]);
  expect(onClose).not.toHaveBeenCalled();
});

test("says why a card could not be deleted, and stays open", async () => {
  const { onClose } = mount({
    "GET /api/cards/c1": () => json(sheet({ archived: true })),
    "DELETE /api/cards/c1": refused("Only an archived card can be deleted.", 409),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Delete the card" }));
  await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Only an archived card can be deleted.");
  expect(onClose).not.toHaveBeenCalled();
});

test("a card that is not archived cannot be deleted from here", async () => {
  mount();
  await actions();
  expect(screen.queryByRole("button", { name: "Delete the card" })).toBeNull();
});

test("a viewer has no move form and no archive control, and sees that an archived card is archived", async () => {
  mount({ "GET /api/cards/c1": () => json(sheet({ archived: true })) }, { board: viewer });
  expect(await screen.findByText("This card is archived.")).toBeInTheDocument();
  expect(screen.queryByRole("form", { name: "Move the card" })).toBeNull();
  expect(screen.queryByRole("button", { name: /Bring back|Archive|Delete/ })).toBeNull();
});

test("a viewer of a live card sees no move or archive control", async () => {
  mount({}, { board: viewer });
  await waitFor(() => expect(screen.getByRole("dialog")).toBeInTheDocument());
  expect(screen.queryByRole("region", { name: "Move and archive" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Archive" })).toBeNull();
});

test("says that the card was moved, and keeps focus in the dialog on the part's heading", async () => {
  mount();
  await userEvent.selectOptions(await screen.findByRole("combobox", { name: "List" }), "l2");
  await userEvent.click(screen.getByRole("button", { name: "Move" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Moved the card.");
  expect(screen.getByRole("heading", { name: "Move and archive" })).toHaveFocus();
});

test("shows the sentence that a failed move answers, and keeps focus in the dialog", async () => {
  const move = vi.fn(async () => "The list is archived.");
  mount({}, { move });
  await userEvent.selectOptions(await screen.findByRole("combobox", { name: "List" }), "l2");
  await userEvent.click(screen.getByRole("button", { name: "Move" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The list is archived.");
  expect(screen.getByRole("status")).toBeEmptyDOMElement();
  expect(screen.getByRole("heading", { name: "Move and archive" })).toHaveFocus();
});

test("a move that takes the card away does not fail when the dialog has gone", async () => {
  const move = vi.fn(async () => {
    view.unmount();
    return "";
  });
  const view = mount({}, { move });
  await userEvent.selectOptions(await screen.findByRole("combobox", { name: "List" }), "l2");
  await userEvent.click(screen.getByRole("button", { name: "Move" }));
  await waitFor(() => expect(move).toHaveBeenCalledTimes(1));
});

test("Archive is disabled while its change is being sent", async () => {
  let finish!: () => void;
  const pending = new Promise<void>((resolve) => {
    finish = resolve;
  });
  const act = vi.fn(async () => {
    await pending;
    return true;
  });
  mount({}, { act });
  await userEvent.click(await screen.findByRole("button", { name: "Archive" }));
  expect(screen.getByRole("button", { name: "Archive" })).toBeDisabled();
  finish();
  await waitFor(() => expect(screen.getByRole("button", { name: "Archive" })).toBeEnabled());
});
