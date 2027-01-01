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
const section = () => screen.findByRole("region", { name: "Checklists" });

test("shows each checklist with how many items are done", async () => {
  mount();
  expect(await screen.findByRole("heading", { name: "Packing" })).toBeInTheDocument();
  expect(screen.getByText("1 of 3 done")).toBeInTheDocument();
});

test("adds a checklist with a title, and says so", async () => {
  const { calls } = mount({ "POST /api/cards/c1/checklists": () => json({ id: "k2", title: "Food", items: [] }, 201) });
  await userEvent.click(await screen.findByRole("button", { name: "New checklist" }));
  await userEvent.type(await screen.findByRole("textbox", { name: "Title of the new checklist" }), "Food");
  await userEvent.click(screen.getByRole("button", { name: "Add the checklist" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Added the checklist.");
  expect(sent(calls)[0].body).toEqual({ title: "Food" });
});

test("says why a checklist could not be added", async () => {
  mount({ "POST /api/cards/c1/checklists": refused("A card holds 20 checklists.", 409) });
  await userEvent.click(await screen.findByRole("button", { name: "New checklist" }));
  await userEvent.type(await screen.findByRole("textbox", { name: "Title of the new checklist" }), "Food");
  await userEvent.click(screen.getByRole("button", { name: "Add the checklist" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("A card holds 20 checklists.");
});

test("renames a checklist once a new title is typed", async () => {
  const { calls } = mount({ "POST /api/checklists/k1": saved });
  await userEvent.click(await screen.findByRole("button", { name: "Edit the checklist Packing" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Title of Packing" }), " 2");
  await userEvent.click(screen.getByRole("button", { name: "Save the checklist title" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Saved the checklist title.");
  expect(sent(calls)[0].body).toEqual({ title: "Packing 2" });
  expect(screen.getByRole("heading", { name: "Packing" })).toBeInTheDocument();
});

test("says why a checklist could not be renamed, and keeps the new title", async () => {
  mount({ "POST /api/checklists/k1": refused("Another change came first. Read the card again.", 409) });
  await userEvent.click(await screen.findByRole("button", { name: "Edit the checklist Packing" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Title of Packing" }), " 2");
  await userEvent.click(screen.getByRole("button", { name: "Save the checklist title" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
  expect(screen.getByRole("textbox", { name: "Title of Packing" })).toHaveValue("Packing 2");
});

test("cancels a rename of a checklist without sending anything", async () => {
  const { calls } = mount();
  await userEvent.click(await screen.findByRole("button", { name: "Edit the checklist Packing" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Title of Packing" }), " 2");
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.getByRole("heading", { name: "Packing" })).toBeInTheDocument();
  expect(sent(calls)).toEqual([]);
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

test("a card without checklists says so", async () => {
  mount({ "GET /api/cards/c1": () => json(sheet({ checklists: [] })) });
  expect(await section()).toHaveTextContent("No checklists yet.");
});

test("the new checklist row opens from its button, and Cancel shuts it without a change", async () => {
  const { calls } = mount();
  expect(screen.queryByRole("textbox", { name: "Title of the new checklist" })).not.toBeInTheDocument();
  await userEvent.click(await screen.findByRole("button", { name: "New checklist" }));
  const form = screen.getByRole("form", { name: "Add a checklist" });
  await userEvent.type(screen.getByRole("textbox", { name: "Title of the new checklist" }), "Food");
  await userEvent.click(within(form).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("textbox", { name: "Title of the new checklist" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "New checklist" })).toHaveFocus();
  expect(sent(calls)).toHaveLength(0);
});

test("a checklist that is added shuts its row, and the focus goes back to New checklist", async () => {
  mount({ "POST /api/cards/c1/checklists": () => json({ id: "k2", title: "Food", items: [] }, 201) });
  await userEvent.click(await screen.findByRole("button", { name: "New checklist" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Title of the new checklist" }), "Food");
  await userEvent.click(screen.getByRole("button", { name: "Add the checklist" }));
  await waitFor(() => expect(screen.queryByRole("textbox", { name: "Title of the new checklist" })).not.toBeInTheDocument());
  expect(screen.getByRole("button", { name: "New checklist" })).toHaveFocus();
});
