import { render, screen } from "@testing-library/react";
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
const heading = () => screen.findByRole("heading", { level: 2, name: "Write the plan" });
const viewer = { ...plan, role: "viewer" as const };

test("shows the title as the heading, with an Edit button beside it and no title field", async () => {
  mount();
  expect(await heading()).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Edit the title" })).toBeInTheDocument();
  expect(screen.queryByRole("textbox", { name: "Title" })).toBeNull();
});

test("Edit opens the title field with the title in it, focused", async () => {
  mount();
  await userEvent.click(await screen.findByRole("button", { name: "Edit the title" }));
  expect(screen.getByRole("textbox", { name: "Title" })).toHaveValue("Write the plan");
  expect(screen.getByRole("textbox", { name: "Title" })).toHaveFocus();
});

test("saves the edited title, says so, and shows the field no more", async () => {
  const { calls } = mount({ "POST /api/cards/c1": saved });
  await userEvent.click(await screen.findByRole("button", { name: "Edit the title" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Title" }), " v2");
  await userEvent.click(screen.getByRole("button", { name: "Save the title" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Saved the title.");
  expect(screen.queryByRole("textbox", { name: "Title" })).toBeNull();
  expect(sent(calls)[0].body).toEqual({ title: "Write the plan v2" });
});

test("says why a title was not saved, and keeps the edit", async () => {
  mount({ "POST /api/cards/c1": refused("Titles are 1 to 200 characters.", 422) });
  await userEvent.click(await screen.findByRole("button", { name: "Edit the title" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Title" }), "!");
  await userEvent.click(screen.getByRole("button", { name: "Save the title" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Titles are 1 to 200 characters.");
  expect(screen.getByRole("textbox", { name: "Title" })).toHaveValue("Write the plan!");
});

test("Cancel closes the title field and sends nothing", async () => {
  const { calls } = mount();
  await userEvent.click(await screen.findByRole("button", { name: "Edit the title" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Title" }), " nope");
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("textbox", { name: "Title" })).toBeNull();
  expect(sent(calls)).toEqual([]);
});

test("Save waits for a changed title, so Enter with no change sends nothing", async () => {
  const { calls } = mount();
  await userEvent.click(await screen.findByRole("button", { name: "Edit the title" }));
  expect(screen.getByRole("button", { name: "Save the title" })).toBeDisabled();
  screen.getByRole("textbox", { name: "Title" }).focus();
  await userEvent.keyboard("{Enter}");
  expect(sent(calls)).toEqual([]);
});

test("a viewer sees the title and no Edit button", async () => {
  mount({}, { board: viewer });
  expect(await heading()).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Edit the title" })).toBeNull();
});
