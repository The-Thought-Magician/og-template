import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentProps } from "react";
import { expect, test, vi } from "vitest";
import { CardDialog } from "@/components/boards/card-dialog";
import { SessionProvider } from "@/components/session";
import type { Board, Card } from "@/lib/api";
import { config, json, serve, user } from "./server";

const people = [
  { user_id: "u1", name: "Ada", email: "ada@example.com", role: "member" as const },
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
  lists: [{ id: "l1", title: "To do" }],
  labels: [],
  people,
  cards: [],
};
const comments = [
  { id: "m1", user_id: "u1", name: "Ada", text: "First thought", created_at: "2026-05-01T10:00:00Z" },
  { id: "m2", user_id: "u2", name: null, text: "Second\nthought", created_at: "2026-05-02T10:00:00Z" },
  { id: "m3", user_id: "u9", name: null, text: "Left the team", created_at: "2026-05-03T10:00:00Z" },
];
const sheet = (over: Partial<Card> = {}): Card => ({
  id: "c1",
  list_id: "l1",
  title: "Write the plan",
  due_at: null,
  due_done: false,
  label_ids: [],
  people_ids: [],
  checklist: { done: 0, total: 0 },
  comment_count: comments.length,
  file_count: 0,
  has_description: false,
  board_id: "b1",
  description: "",
  archived: false,
  checklists: [],
  links: [],
  comments,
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
const comment = () => screen.findByRole("region", { name: "Comments" });
const owner = { ...plan, role: "owner" as const };
const viewer = { ...plan, role: "viewer" as const };

test("shows the comments oldest first, with their writers and their text", async () => {
  mount();
  const items = within(await comment()).getAllByRole("listitem");
  expect(items.map((item) => item.textContent)).toEqual([
    expect.stringContaining("First thought"),
    expect.stringContaining("Second"),
    expect.stringContaining("Left the team"),
  ]);
  expect(items[0]).toHaveTextContent("Ada");
  expect(items[1]).toHaveTextContent("bo@example.com");
  expect(items[2]).toHaveTextContent("Former member");
  expect(items[1].querySelector("p.whitespace-pre-wrap")?.textContent).toBe("Second\nthought");
});

test("says when there are no comments yet", async () => {
  mount({ "GET /api/cards/c1": () => json(sheet({ comments: [] })) });
  expect(await screen.findByText("No comments yet.")).toBeInTheDocument();
});

test("adds a comment, clears the box, and says so", async () => {
  const { calls } = mount({
    "POST /api/cards/c1/comments": () => json({ id: "m4", user_id: "u1", name: "Ada", text: "New", created_at: "2026-05-04T10:00:00Z" }, 201),
  });
  await userEvent.type(await screen.findByRole("textbox", { name: "Write a comment" }), "New");
  await userEvent.click(screen.getByRole("button", { name: "Add the comment" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Added the comment.");
  expect(sent(calls)[0].body).toEqual({ text: "New" });
  expect(screen.getByRole("textbox", { name: "Write a comment" })).toHaveValue("");
});

test("says why a comment could not be added, and keeps the text", async () => {
  mount({ "POST /api/cards/c1/comments": refused("A comment holds 20,000 characters at most.", 422) });
  await userEvent.type(await screen.findByRole("textbox", { name: "Write a comment" }), "Long");
  await userEvent.click(screen.getByRole("button", { name: "Add the comment" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("A comment holds 20,000 characters at most.");
  expect(screen.getByRole("textbox", { name: "Write a comment" })).toHaveValue("Long");
});

test("the writer edits their own comment, and it is saved", async () => {
  const { calls } = mount({ "POST /api/comments/m1": saved });
  await userEvent.click(await screen.findByRole("button", { name: "Edit the comment by Ada" }));
  const box = screen.getByRole("textbox", { name: "Edit the comment by Ada" });
  expect(box).toHaveValue("First thought");
  await userEvent.type(box, " again");
  await userEvent.click(screen.getByRole("button", { name: "Save the comment" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Saved the comment.");
  expect(sent(calls)[0].body).toEqual({ text: "First thought again" });
});

test("cancels an edit without sending it", async () => {
  const { calls } = mount();
  await userEvent.click(await screen.findByRole("button", { name: "Edit the comment by Ada" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Edit the comment by Ada" }), " nope");
  await userEvent.click(screen.getByRole("button", { name: "Cancel editing" }));
  expect(screen.getByText("First thought")).toBeInTheDocument();
  expect(sent(calls)).toEqual([]);
});

test("says why an edit was not saved, and keeps the edit", async () => {
  mount({ "POST /api/comments/m1": refused("Another change came first. Read the card again.", 409) });
  await userEvent.click(await screen.findByRole("button", { name: "Edit the comment by Ada" }));
  await userEvent.click(screen.getByRole("button", { name: "Save the comment" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
  expect(screen.getByRole("textbox", { name: "Edit the comment by Ada" })).toBeInTheDocument();
});

test("nobody but the writer can edit a comment", async () => {
  mount();
  await screen.findByText("Second", { exact: false });
  expect(screen.queryByRole("button", { name: "Edit the comment by bo@example.com" })).toBeNull();
});

test("deletes the writer's own comment after asking, and moves focus to the comments heading", async () => {
  const { calls } = mount({ "DELETE /api/comments/m1": saved });
  await userEvent.click(await screen.findByRole("button", { name: "Delete the comment by Ada" }));
  const question = screen.getByRole("group", { name: "Delete this comment? This cannot be undone." });
  await userEvent.click(within(question).getByRole("button", { name: "Yes, delete" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Deleted the comment.");
  expect(sent(calls)[0].route).toBe("DELETE /api/comments/m1");
  await waitFor(() => expect(screen.getByRole("heading", { name: "Comments" })).toHaveFocus());
});

test("a member cannot delete someone else's comment", async () => {
  mount();
  await comment();
  expect(screen.queryByRole("button", { name: "Delete the comment by bo@example.com" })).toBeNull();
});

test("an owner can delete any comment", async () => {
  const { calls } = mount({ "DELETE /api/comments/m2": saved }, { board: owner });
  await userEvent.click(await screen.findByRole("button", { name: "Delete the comment by bo@example.com" }));
  await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
  await waitFor(() => expect(sent(calls)).toHaveLength(1));
  expect(sent(calls)[0].route).toBe("DELETE /api/comments/m2");
});

test("says why a comment could not be deleted, and keeps it", async () => {
  mount({ "DELETE /api/comments/m1": refused("Another change came first. Read the card again.", 409) });
  await userEvent.click(await screen.findByRole("button", { name: "Delete the comment by Ada" }));
  await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
  expect(screen.getByText("First thought")).toBeInTheDocument();
});

test("a comment is kept when its deletion is not wanted", async () => {
  const { calls } = mount({ "DELETE /api/comments/m1": saved });
  await userEvent.click(await screen.findByRole("button", { name: "Delete the comment by Ada" }));
  await userEvent.click(screen.getByRole("button", { name: "Keep it" }));
  expect(sent(calls)).toEqual([]);
});

test("a viewer reads the comments and has no box, edit or delete", async () => {
  mount({}, { board: viewer });
  expect(await screen.findByText("First thought")).toBeInTheDocument();
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByRole("button", { name: /Edit|Delete|Add/ })).toBeNull();
});
