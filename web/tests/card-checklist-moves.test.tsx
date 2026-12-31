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
  lists: [{ id: "l1", title: "To do" }],
  labels: [],
  people,
  cards: [],
};
const packing = {
  id: "k1",
  title: "Packing",
  items: [
    { id: "i1", text: "Tent", done: true },
    { id: "i2", text: "Stove", done: false },
    { id: "i3", text: "Map", done: false },
  ],
};
const sheet = (over: Partial<Card> = {}): Card => ({
  id: "c1",
  list_id: "l1",
  title: "Write the plan",
  due_at: null,
  due_done: false,
  label_ids: [],
  people_ids: [],
  checklist: { done: 1, total: 3 },
  comment_count: 0,
  file_count: 0,
  has_description: false,
  board_id: "b1",
  description: "",
  archived: false,
  checklists: [packing],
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
type Routes = Parameters<typeof serve>[0];

const saved = () => new Response(null, { status: 204 });
const refused = (detail: string, status: number) => () => json({ detail }, status);

function mount(routes: Routes = {}, base: Partial<Props> = {}) {
  const calls = serve({
    "GET /api/config": () => json(config),
    "GET /api/auth/me": () => json(user),
    "GET /api/teams/t1/boards": () => json([]),
    "GET /api/cards/c1": () => json(sheet()),
    ...routes,
  });
  const props: Props = { board: plan, cardId: "c1", version: 1, act: vi.fn(attempt), move: vi.fn(async () => ""), onClose: vi.fn(), ...base };
  render(
    <SessionProvider>
      <CardDialog {...props} />
    </SessionProvider>,
  );
  return { calls };
}

const sent = (calls: ReturnType<typeof mount>["calls"]) => calls.filter((call) => !call.route.startsWith("GET"));
/** Opens one item for changes. */
const edit = async (text: string) => userEvent.click(await screen.findByRole("button", { name: `Edit the item ${text}` }));

test("moves an item up, in front of the item above it", async () => {
  const { calls } = mount({ "POST /api/items/i2": saved });
  await edit("Stove");
  await userEvent.click(screen.getByRole("button", { name: "Move Stove up" }));
  await waitFor(() => expect(sent(calls)).toHaveLength(1));
  expect(sent(calls)[0]).toMatchObject({ route: "POST /api/items/i2", body: { before: "i1" } });
});

test("moves an item down, past the item below it", async () => {
  const { calls } = mount({ "POST /api/items/i1": saved });
  await edit("Tent");
  await userEvent.click(screen.getByRole("button", { name: "Move Tent down" }));
  await waitFor(() => expect(sent(calls)).toHaveLength(1));
  expect(sent(calls)[0]).toMatchObject({ route: "POST /api/items/i1", body: { before: "i3" } });
});

test("moves an item that is next to last down to the end", async () => {
  const { calls } = mount({ "POST /api/items/i2": saved });
  await edit("Stove");
  await userEvent.click(screen.getByRole("button", { name: "Move Stove down" }));
  await waitFor(() => expect(sent(calls)).toHaveLength(1));
  expect(sent(calls)[0].body).toEqual({ before: null });
});

test("never sends an item as its own before", async () => {
  const { calls } = mount({ "POST /api/items/i1": saved, "POST /api/items/i2": saved, "POST /api/items/i3": saved });
  await edit("Tent");
  await userEvent.click(screen.getByRole("button", { name: "Move Tent down" }));
  await waitFor(() => expect(sent(calls)).toHaveLength(1));
  await edit("Stove");
  await userEvent.click(screen.getByRole("button", { name: "Move Stove down" }));
  await waitFor(() => expect(sent(calls)).toHaveLength(2));
  await edit("Map");
  await userEvent.click(screen.getByRole("button", { name: "Move Map up" }));
  await waitFor(() => expect(sent(calls)).toHaveLength(3));
  for (const call of sent(calls)) expect(call.body).not.toMatchObject({ before: call.route.split("/").pop() });
});

test("the first item cannot move up and the last cannot move down", async () => {
  mount();
  await edit("Tent");
  expect(screen.getByRole("button", { name: "Move Tent up" })).toBeDisabled();
  await edit("Map");
  expect(screen.getByRole("button", { name: "Move Map down" })).toBeDisabled();
});

test("says why an item could not be moved", async () => {
  mount({ "POST /api/items/i2": refused("Another change came first. Read the card again.", 409) });
  await edit("Stove");
  await userEvent.click(screen.getByRole("button", { name: "Move Stove up" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
});

test("says why an item could not be moved down", async () => {
  mount({ "POST /api/items/i1": refused("Another change came first. Read the card again.", 409) });
  await edit("Tent");
  await userEvent.click(screen.getByRole("button", { name: "Move Tent down" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
});

test("deletes an item only after asking, and moves focus to its checklist", async () => {
  const { calls } = mount({ "DELETE /api/items/i2": saved });
  await edit("Stove");
  await userEvent.click(screen.getByRole("button", { name: "Delete the item Stove" }));
  const question = screen.getByRole("group", { name: "Delete the item Stove? This cannot be undone." });
  await userEvent.click(within(question).getByRole("button", { name: "Yes, delete" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Deleted the item.");
  expect(sent(calls)[0].route).toBe("DELETE /api/items/i2");
  await waitFor(() => expect(screen.getByRole("heading", { name: "Packing" })).toHaveFocus());
});
