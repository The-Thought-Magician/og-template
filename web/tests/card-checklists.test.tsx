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
    "GET /api/teams/t1/boards": () => json([]),
    "GET /api/cards/c1": () => json(sheet()),
    ...routes,
  });
  const props: Props = { board: plan, cardId: "c1", version: 1, act: vi.fn(attempt), move: vi.fn(), onClose: vi.fn(), ...base };
  render(
    <SessionProvider>
      <CardDialog {...props} />
    </SessionProvider>,
  );
  return { calls };
}

const sent = (calls: ReturnType<typeof mount>["calls"]) => calls.filter((call) => !call.route.startsWith("GET"));
const viewer = { ...plan, role: "viewer" as const };
const section = () => screen.findByRole("region", { name: "Checklists" });

test("shows each checklist with how many items are done", async () => {
  mount();
  expect(await screen.findByRole("heading", { name: "Packing" })).toBeInTheDocument();
  expect(screen.getByText("1 of 3 done")).toBeInTheDocument();
});

test("adds a checklist with a title, and says so", async () => {
  const { calls } = mount({ "POST /api/cards/c1/checklists": () => json({ id: "k2", title: "Food", items: [] }, 201) });
  await userEvent.type(await screen.findByRole("textbox", { name: "Title of the new checklist" }), "Food");
  await userEvent.click(screen.getByRole("button", { name: "Add the checklist" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Added the checklist.");
  expect(sent(calls)[0].body).toEqual({ title: "Food" });
});

test("says why a checklist could not be added", async () => {
  mount({ "POST /api/cards/c1/checklists": refused("A card holds 20 checklists.", 409) });
  await userEvent.type(await screen.findByRole("textbox", { name: "Title of the new checklist" }), "Food");
  await userEvent.click(screen.getByRole("button", { name: "Add the checklist" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("A card holds 20 checklists.");
});

test("adds an item to its checklist, and clears the field", async () => {
  const { calls } = mount({ "POST /api/checklists/k1/items": () => json({ id: "i4", text: "Rope", done: false }, 201) });
  await userEvent.type(await screen.findByRole("textbox", { name: "New item in Packing" }), "Rope");
  await userEvent.click(screen.getByRole("button", { name: "Add the item to Packing" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Added the item.");
  expect(sent(calls)[0].body).toEqual({ text: "Rope" });
  expect(screen.getByRole("textbox", { name: "New item in Packing" })).toHaveValue("");
});

test("says why an item could not be added", async () => {
  mount({ "POST /api/checklists/k1/items": refused("A checklist holds 100 items.", 409) });
  await userEvent.type(await screen.findByRole("textbox", { name: "New item in Packing" }), "Rope");
  await userEvent.click(screen.getByRole("button", { name: "Add the item to Packing" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("A checklist holds 100 items.");
  expect(screen.getByRole("textbox", { name: "New item in Packing" })).toHaveValue("Rope");
});

test("ticks and unticks an item", async () => {
  const { calls } = mount({ "POST /api/items/i2": saved });
  await userEvent.click(await screen.findByRole("checkbox", { name: "Stove" }));
  await waitFor(() => expect(sent(calls)).toHaveLength(1));
  expect(sent(calls)[0].body).toEqual({ done: true });
});

test("unticks an item that is done, and says so", async () => {
  const { calls } = mount({ "POST /api/items/i1": saved });
  await userEvent.click(await screen.findByRole("checkbox", { name: "Tent" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Unticked the item.");
  expect(sent(calls)[0].body).toEqual({ done: false });
});

test("renames an item once a new text is typed", async () => {
  const { calls } = mount({ "POST /api/items/i2": saved });
  await userEvent.type(await screen.findByRole("textbox", { name: "Text of Stove" }), " gas");
  await userEvent.click(screen.getByRole("button", { name: "Save the text of Stove" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Saved the item.");
  expect(sent(calls)[0].body).toEqual({ text: "Stove gas" });
});

test("moves an item up, in front of the item above it", async () => {
  const { calls } = mount({ "POST /api/items/i2": saved });
  await userEvent.click(await screen.findByRole("button", { name: "Move Stove up" }));
  await waitFor(() => expect(sent(calls)).toHaveLength(1));
  expect(sent(calls)[0]).toMatchObject({ route: "POST /api/items/i2", body: { before: "i1" } });
});

test("moves an item down, past the item below it", async () => {
  const { calls } = mount({ "POST /api/items/i1": saved });
  await userEvent.click(await screen.findByRole("button", { name: "Move Tent down" }));
  await waitFor(() => expect(sent(calls)).toHaveLength(1));
  expect(sent(calls)[0]).toMatchObject({ route: "POST /api/items/i1", body: { before: "i3" } });
});

test("moves an item that is next to last down to the end", async () => {
  const { calls } = mount({ "POST /api/items/i2": saved });
  await userEvent.click(await screen.findByRole("button", { name: "Move Stove down" }));
  await waitFor(() => expect(sent(calls)).toHaveLength(1));
  expect(sent(calls)[0].body).toEqual({ before: null });
});

test("never sends an item as its own before", async () => {
  const { calls } = mount({ "POST /api/items/i1": saved, "POST /api/items/i2": saved, "POST /api/items/i3": saved });
  await userEvent.click(await screen.findByRole("button", { name: "Move Tent down" }));
  await waitFor(() => expect(sent(calls)).toHaveLength(1));
  await userEvent.click(screen.getByRole("button", { name: "Move Stove down" }));
  await waitFor(() => expect(sent(calls)).toHaveLength(2));
  await userEvent.click(screen.getByRole("button", { name: "Move Map up" }));
  await waitFor(() => expect(sent(calls)).toHaveLength(3));
  for (const call of sent(calls)) expect(call.body).not.toMatchObject({ before: call.route.split("/").pop() });
});

test("the first item cannot move up and the last cannot move down", async () => {
  mount();
  expect(await screen.findByRole("button", { name: "Move Tent up" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Move Map down" })).toBeDisabled();
});

test("says why an item could not be moved", async () => {
  mount({ "POST /api/items/i2": refused("Another change came first. Read the card again.", 409) });
  await userEvent.click(await screen.findByRole("button", { name: "Move Stove up" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
});

test("deletes an item only after asking, and moves focus to its checklist", async () => {
  const { calls } = mount({ "DELETE /api/items/i2": saved });
  await userEvent.click(await screen.findByRole("button", { name: "Delete the item Stove" }));
  const question = screen.getByRole("group", { name: "Delete the item Stove? This cannot be undone." });
  await userEvent.click(within(question).getByRole("button", { name: "Yes, delete" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Deleted the item.");
  expect(sent(calls)[0].route).toBe("DELETE /api/items/i2");
  await waitFor(() => expect(screen.getByRole("heading", { name: "Packing" })).toHaveFocus());
});

test("deletes a checklist after asking, and moves focus to the checklists heading", async () => {
  const { calls } = mount({ "DELETE /api/checklists/k1": saved });
  await userEvent.click(await screen.findByRole("button", { name: "Delete the checklist Packing" }));
  await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Deleted the checklist.");
  expect(sent(calls)[0].route).toBe("DELETE /api/checklists/k1");
  await waitFor(() => expect(screen.getByRole("heading", { name: "Checklists" })).toHaveFocus());
});

test("a checklist that is not deleted stays, and says why", async () => {
  mount({ "DELETE /api/checklists/k1": refused("Another change came first. Read the card again.", 409) });
  await userEvent.click(await screen.findByRole("button", { name: "Delete the checklist Packing" }));
  await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
  expect(screen.getByRole("heading", { name: "Packing" })).toBeInTheDocument();
});

test("a viewer sees the items and their state, and no control", async () => {
  mount({}, { board: viewer });
  expect(await screen.findByText("Stove")).toBeInTheDocument();
  expect(screen.getByText("1 of 3 done")).toBeInTheDocument();
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(screen.queryByRole("button", { name: /Move|Delete/ })).toBeNull();
  expect(screen.queryByRole("textbox", { name: "New item in Packing" })).toBeNull();
});

test("a card without checklists says so", async () => {
  mount({ "GET /api/cards/c1": () => json(sheet({ checklists: [] })) });
  expect(await section()).toHaveTextContent("No checklists yet.");
});

test("says why an item could not be ticked, and leaves it as it was", async () => {
  mount({ "POST /api/items/i2": refused("Another change came first. Read the card again.", 409) });
  await userEvent.click(await screen.findByRole("checkbox", { name: "Stove" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
  expect(screen.getByRole("checkbox", { name: "Stove" })).not.toBeChecked();
});

test("says why an item could not be renamed, and keeps the new text", async () => {
  mount({ "POST /api/items/i2": refused("Another change came first. Read the card again.", 409) });
  await userEvent.type(await screen.findByRole("textbox", { name: "Text of Stove" }), " gas");
  await userEvent.click(screen.getByRole("button", { name: "Save the text of Stove" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
  expect(screen.getByRole("textbox", { name: "Text of Stove" })).toHaveValue("Stove gas");
});

test("says why an item could not be moved down", async () => {
  mount({ "POST /api/items/i1": refused("Another change came first. Read the card again.", 409) });
  await userEvent.click(await screen.findByRole("button", { name: "Move Tent down" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
});

test("says why an item could not be deleted, and keeps it", async () => {
  mount({ "DELETE /api/items/i2": refused("Another change came first. Read the card again.", 409) });
  await userEvent.click(await screen.findByRole("button", { name: "Delete the item Stove" }));
  await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
  expect(screen.getByRole("checkbox", { name: "Stove" })).toBeInTheDocument();
});

test("a keep-it answer on an item leaves the item as it was", async () => {
  const { calls } = mount({ "DELETE /api/items/i2": saved });
  await userEvent.click(await screen.findByRole("button", { name: "Delete the item Stove" }));
  await userEvent.click(screen.getByRole("button", { name: "Keep it" }));
  expect(sent(calls)).toEqual([]);
  expect(screen.getByRole("button", { name: "Delete the item Stove" })).toBeInTheDocument();
});
