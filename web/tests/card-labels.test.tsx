import { render, screen, waitFor, within } from "@testing-library/react";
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
  lists: [{ id: "l1", title: "To do" }],
  labels: [
    { id: "x1", name: "Urgent", colour: "red" },
    { id: "x2", name: "Waiting", colour: "blue" },
  ],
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
const labels = () => screen.findByRole("region", { name: "Labels" });
const change = async () => userEvent.click(await screen.findByRole("button", { name: "Change the labels" }));
const viewer = { ...plan, role: "viewer" as const };

test("ticks a label on the card and says so", async () => {
  const { calls } = mount({ "POST /api/cards/c1/labels/x1": saved });
  await userEvent.click(await screen.findByRole("checkbox", { name: "Urgent" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Added the label Urgent.");
  expect(sent(calls)[0].route).toBe("POST /api/cards/c1/labels/x1");
});

test("unticks a label that is on the card", async () => {
  const { calls } = mount({
    "GET /api/cards/c1": () => json(sheet({ label_ids: ["x1"] })),
    "DELETE /api/cards/c1/labels/x1": saved,
  });
  expect(await screen.findByRole("checkbox", { name: "Urgent" })).toBeChecked();
  await userEvent.click(screen.getByRole("checkbox", { name: "Urgent" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Removed the label Urgent.");
  expect(sent(calls)[0].route).toBe("DELETE /api/cards/c1/labels/x1");
});

test("says why a label could not be put on the card", async () => {
  mount({ "POST /api/cards/c1/labels/x1": refused("That label is not on this board.", 422) });
  await userEvent.click(await screen.findByRole("checkbox", { name: "Urgent" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("That label is not on this board.");
  expect(screen.getByRole("checkbox", { name: "Urgent" })).not.toBeChecked();
});

test("shows the labels as checkboxes, with one button to change them and no fields", async () => {
  mount();
  expect(await screen.findByRole("checkbox", { name: "Urgent" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Change the labels" })).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("textbox", { name: "Name of Urgent" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Delete the label Urgent" })).toBeNull();
});

test("Change the labels opens the changes, and closes them again", async () => {
  mount();
  await change();
  expect(screen.getByRole("textbox", { name: "Name of Urgent" })).toHaveValue("Urgent");
  expect(screen.getByRole("combobox", { name: "Colour of Urgent" })).toHaveValue("red");
  expect(screen.getByRole("button", { name: "Change the labels" })).toHaveAttribute("aria-expanded", "true");
  await change();
  expect(screen.queryByRole("textbox", { name: "Name of Urgent" })).toBeNull();
});

test("makes a label with a name and a colour, and clears the name", async () => {
  const { calls } = mount({
    "POST /api/boards/b1/labels": () => json({ id: "x3", name: "Later", colour: "green" }, 201),
  });
  await change();
  await userEvent.type(screen.getByRole("textbox", { name: "Name of the new label" }), "Later");
  await userEvent.selectOptions(screen.getByRole("combobox", { name: "Colour of the new label" }), "green");
  await userEvent.click(screen.getByRole("button", { name: "Make the label" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Made the label Later.");
  expect(sent(calls)[0].body).toEqual({ name: "Later", colour: "green" });
  expect(screen.getByRole("textbox", { name: "Name of the new label" })).toHaveValue("");
});

test("says why a label could not be made, and keeps the name", async () => {
  mount({ "POST /api/boards/b1/labels": refused("A board holds 50 labels.", 409) });
  await change();
  await userEvent.type(screen.getByRole("textbox", { name: "Name of the new label" }), "Full");
  await userEvent.click(screen.getByRole("button", { name: "Make the label" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("A board holds 50 labels.");
  expect(screen.getByRole("textbox", { name: "Name of the new label" })).toHaveValue("Full");
});

test("renames a label, keeping its colour", async () => {
  const { calls } = mount({ "POST /api/labels/x1": saved });
  await change();
  await userEvent.type(screen.getByRole("textbox", { name: "Name of Urgent" }), " now");
  await userEvent.click(screen.getByRole("button", { name: "Save the label Urgent" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Saved the label.");
  expect(sent(calls)[0].body).toEqual({ name: "Urgent now", colour: "red" });
});

test("changes the colour of a label, keeping its name", async () => {
  const { calls } = mount({ "POST /api/labels/x1": saved });
  await change();
  await userEvent.selectOptions(screen.getByRole("combobox", { name: "Colour of Urgent" }), "green");
  await userEvent.click(screen.getByRole("button", { name: "Save the label Urgent" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Saved the label.");
  expect(sent(calls)[0].body).toEqual({ name: "Urgent", colour: "green" });
});

test("the save button of a label waits for a change", async () => {
  mount();
  await change();
  expect(screen.getByRole("button", { name: "Save the label Urgent" })).toBeDisabled();
});

test("says why a label could not be saved", async () => {
  mount({ "POST /api/labels/x1": refused("Another change came first. Read the card again.", 409) });
  await change();
  await userEvent.type(screen.getByRole("textbox", { name: "Name of Urgent" }), "!");
  await userEvent.click(screen.getByRole("button", { name: "Save the label Urgent" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
});

test("deletes a label only after asking, and moves focus to the labels heading", async () => {
  const { calls } = mount({ "DELETE /api/labels/x1": saved });
  await change();
  await userEvent.click(screen.getByRole("button", { name: "Delete the label Urgent" }));
  const question = screen.getByRole("group", { name: "Delete the label Urgent? It comes off every card." });
  await userEvent.click(within(question).getByRole("button", { name: "Yes, delete" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Deleted the label Urgent.");
  expect(sent(calls)[0].route).toBe("DELETE /api/labels/x1");
  await waitFor(() => expect(screen.getByRole("heading", { name: "Labels" })).toHaveFocus());
});

test("keeps a label when the deletion is not wanted", async () => {
  const { calls } = mount({ "DELETE /api/labels/x1": saved });
  await change();
  await userEvent.click(screen.getByRole("button", { name: "Delete the label Urgent" }));
  await userEvent.click(screen.getByRole("button", { name: "Keep it" }));
  expect(sent(calls)).toEqual([]);
});

test("says why a label could not be deleted, and keeps it in the list", async () => {
  mount({ "DELETE /api/labels/x1": refused("Another change came first. Read the card again.", 409) });
  await change();
  await userEvent.click(screen.getByRole("button", { name: "Delete the label Urgent" }));
  await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
  expect(screen.getByRole("checkbox", { name: "Urgent" })).toBeInTheDocument();
});

test("a viewer sees the labels on the card as names, and no control", async () => {
  mount({ "GET /api/cards/c1": () => json(sheet({ label_ids: ["x2"] })) }, { board: viewer });
  expect(await screen.findByText("Waiting")).toBeInTheDocument();
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(screen.queryByRole("button", { name: "Change the labels" })).toBeNull();
  expect(screen.queryByText("Urgent")).toBeNull();
});

test("a viewer sees that a card has no labels", async () => {
  mount({}, { board: viewer });
  expect(await screen.findByText("No labels.")).toBeInTheDocument();
});

test("a label is shown by its name, not only by its colour", async () => {
  mount({ "GET /api/cards/c1": () => json(sheet({ label_ids: ["x1"] })) });
  expect(await screen.findByRole("checkbox", { name: "Urgent" })).toBeChecked();
  expect(await labels()).toHaveTextContent("Urgent");
});
