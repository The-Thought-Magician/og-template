import { render, screen } from "@testing-library/react";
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
  { user_id: "u3", name: "Cy", email: "cy@example.com", role: "viewer" as const },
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
  lists: [{ id: "l1", title: "To do" }],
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

test("puts a person on the card, by name or by email when there is no name", async () => {
  const { calls } = mount({ "POST /api/cards/c1/people/u2": saved });
  await userEvent.click(await screen.findByRole("checkbox", { name: "bo@example.com" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Added bo@example.com to the card.");
  expect(sent(calls)[0].route).toBe("POST /api/cards/c1/people/u2");
});

test("takes a person off the card", async () => {
  const { calls } = mount({
    "GET /api/cards/c1": () => json(sheet({ people_ids: ["u1"] })),
    "DELETE /api/cards/c1/people/u1": saved,
  });
  expect(await screen.findByRole("checkbox", { name: "Ada" })).toBeChecked();
  await userEvent.click(screen.getByRole("checkbox", { name: "Ada" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Took Ada off the card.");
  expect(sent(calls)[0].route).toBe("DELETE /api/cards/c1/people/u1");
});

test("says why a person could not be put on the card, and leaves the box unticked", async () => {
  mount({ "POST /api/cards/c1/people/u2": () => json({ detail: "That person is not in this team." }, 422) });
  await userEvent.click(await screen.findByRole("checkbox", { name: "bo@example.com" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("That person is not in this team.");
  expect(screen.getByRole("checkbox", { name: "bo@example.com" })).not.toBeChecked();
});

test("a viewer sees who is on the card and has no checkboxes", async () => {
  mount({ "GET /api/cards/c1": () => json(sheet({ people_ids: ["u1", "u2"] })) }, { board: viewer });
  expect(await screen.findByText("Ada, bo@example.com")).toBeInTheDocument();
  expect(screen.queryByRole("checkbox")).toBeNull();
});

test("a viewer sees that nobody is on the card", async () => {
  mount({}, { board: viewer });
  expect(await screen.findByText("Nobody is on this card.")).toBeInTheDocument();
});
