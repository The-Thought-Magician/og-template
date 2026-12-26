import { render, screen, waitFor } from "@testing-library/react";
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
const viewer = { ...plan, role: "viewer" as const };
/** Opens one item for changes. */
const edit = async (text: string) => userEvent.click(await screen.findByRole("button", { name: `Edit the item ${text}` }));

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

test("shows each item as a checkbox with its text and one Edit button", async () => {
  mount();
  expect(await screen.findByRole("checkbox", { name: "Stove" })).not.toBeChecked();
  expect(screen.getByRole("button", { name: "Edit the item Stove" })).toHaveTextContent("Edit");
  expect(screen.queryByRole("textbox", { name: "Text of Stove" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Move Stove up" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Delete the item Stove" })).toBeNull();
});

test("Edit opens the text field with Save, Cancel, Up, Down and Delete for that item only", async () => {
  mount();
  await edit("Stove");
  expect(screen.getByRole("textbox", { name: "Text of Stove" })).toHaveValue("Stove");
  expect(screen.getByRole("button", { name: "Save the text of Stove" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Move Stove up" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Move Stove down" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Delete the item Stove" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Edit the item Tent" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Move Tent up" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Delete the item Tent" })).toBeNull();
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
  await edit("Stove");
  await userEvent.type(screen.getByRole("textbox", { name: "Text of Stove" }), " gas");
  await userEvent.click(screen.getByRole("button", { name: "Save the text of Stove" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Saved the item.");
  expect(sent(calls)[0].body).toEqual({ text: "Stove gas" });
  expect(screen.queryByRole("textbox", { name: "Text of Stove" })).toBeNull();
});

test("Cancel leaves the item as it was and sends nothing", async () => {
  const { calls } = mount();
  await edit("Stove");
  await userEvent.type(screen.getByRole("textbox", { name: "Text of Stove" }), " gas");
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.getByRole("checkbox", { name: "Stove" })).toBeInTheDocument();
  expect(sent(calls)).toEqual([]);
});

test("says why an item could not be deleted, and keeps it", async () => {
  mount({ "DELETE /api/items/i2": refused("Another change came first. Read the card again.", 409) });
  await edit("Stove");
  await userEvent.click(screen.getByRole("button", { name: "Delete the item Stove" }));
  await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
  expect(screen.getByRole("textbox", { name: "Text of Stove" })).toBeInTheDocument();
});

test("a keep-it answer on an item leaves the item as it was", async () => {
  const { calls } = mount({ "DELETE /api/items/i2": saved });
  await edit("Stove");
  await userEvent.click(screen.getByRole("button", { name: "Delete the item Stove" }));
  await userEvent.click(screen.getByRole("button", { name: "Keep it" }));
  expect(sent(calls)).toEqual([]);
  expect(screen.getByRole("button", { name: "Delete the item Stove" })).toBeInTheDocument();
});

test("a viewer sees the items and their state, and no control", async () => {
  mount({}, { board: viewer });
  expect(await screen.findByText("Stove")).toBeInTheDocument();
  expect(screen.getByText("1 of 3 done")).toBeInTheDocument();
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(screen.queryByRole("button", { name: /Move|Delete|Edit/ })).toBeNull();
  expect(screen.queryByRole("textbox", { name: "New item in Packing" })).toBeNull();
});

test("says why an item could not be ticked, and leaves it as it was", async () => {
  mount({ "POST /api/items/i2": refused("Another change came first. Read the card again.", 409) });
  await userEvent.click(await screen.findByRole("checkbox", { name: "Stove" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
  expect(screen.getByRole("checkbox", { name: "Stove" })).not.toBeChecked();
});

test("says why an item could not be renamed, and keeps the new text", async () => {
  mount({ "POST /api/items/i2": refused("Another change came first. Read the card again.", 409) });
  await edit("Stove");
  await userEvent.type(screen.getByRole("textbox", { name: "Text of Stove" }), " gas");
  await userEvent.click(screen.getByRole("button", { name: "Save the text of Stove" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
  expect(screen.getByRole("textbox", { name: "Text of Stove" })).toHaveValue("Stove gas");
});
