import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentProps } from "react";
import { afterEach, expect, test, vi } from "vitest";
import { CardDialog } from "@/components/boards/card-dialog";
import { isoOf, localInput } from "@/components/boards/card-details";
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
const refused = (detail: string, status = 422) => () => json({ detail }, status);

function mount(routes: Routes = {}, base: Partial<Props> = {}) {
  const calls = serve({
    "GET /api/config": () => json(config),
    "GET /api/auth/me": () => json(user),
    "GET /api/teams/t1/boards": () => json([]),
    "GET /api/cards/c1": () => json(sheet()),
    ...routes,
  });
  const change = vi.fn(attempt);
  const props: Props = { board: plan, cardId: "c1", version: 1, act: change, move: vi.fn(), onClose: vi.fn(), ...base };
  render(
    <SessionProvider>
      <CardDialog {...props} />
    </SessionProvider>,
  );
  return { calls };
}

const sent = (calls: ReturnType<typeof mount>["calls"]) => calls.filter((call) => !call.route.startsWith("GET"));
const viewer = { ...plan, role: "viewer" as const };
const later = (hours: number) => new Date(Date.now() + hours * 3_600_000).toISOString();

afterEach(() => {
  vi.unstubAllEnvs();
});

test("saves the title that a member typed, and says so", async () => {
  const { calls } = mount({ "POST /api/cards/c1": saved });
  await userEvent.type(await screen.findByRole("textbox", { name: "Title" }), " v2");
  await userEvent.click(screen.getByRole("button", { name: "Save the title" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Saved the title.");
  expect(sent(calls)[0].body).toEqual({ title: "Write the plan v2" });
});

test("says why a title was not saved", async () => {
  mount({ "POST /api/cards/c1": refused("Titles are 1 to 200 characters.") });
  await userEvent.type(await screen.findByRole("textbox", { name: "Title" }), "!");
  await userEvent.click(screen.getByRole("button", { name: "Save the title" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Titles are 1 to 200 characters.");
  expect(screen.getByRole("status")).toBeEmptyDOMElement();
});

test("shows the saved description with its line breaks kept", async () => {
  mount({ "GET /api/cards/c1": () => json(sheet({ description: "First line\nSecond line" })) });
  const text = await screen.findByText("First line", { exact: false });
  expect(text.textContent).toBe("First line\nSecond line");
  expect(text).toHaveClass("whitespace-pre-wrap");
});

test("says when there is no description yet", async () => {
  mount();
  expect(await screen.findByText("No description yet.")).toBeInTheDocument();
});

test("saves an edited description with its line breaks, then shows it as saved", async () => {
  const { calls } = mount({ "POST /api/cards/c1": saved });
  await userEvent.click(await screen.findByRole("button", { name: "Edit the description" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Description" }), "Line one{enter}Line two");
  await userEvent.click(screen.getByRole("button", { name: "Save the description" }));
  expect(await screen.findByRole("button", { name: "Edit the description" })).toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent("Saved the description.");
  expect(sent(calls)[0].body).toEqual({ description: "Line one\nLine two" });
});

test("cancels an edit without sending anything", async () => {
  const { calls } = mount();
  await userEvent.click(await screen.findByRole("button", { name: "Edit the description" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Description" }), "unwanted");
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.getByRole("button", { name: "Edit the description" })).toBeInTheDocument();
  expect(sent(calls)).toEqual([]);
});

test("says why a description was not saved, and keeps the edit", async () => {
  mount({ "POST /api/cards/c1": refused("That description is too long.") });
  await userEvent.click(await screen.findByRole("button", { name: "Edit the description" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Description" }), "x");
  await userEvent.click(screen.getByRole("button", { name: "Save the description" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("That description is too long.");
  expect(screen.getByRole("textbox", { name: "Description" })).toHaveValue("x");
});

test("sets a due date from the local time, sent with its time zone", async () => {
  const { calls } = mount({ "POST /api/cards/c1": saved });
  fireEvent.change(await screen.findByLabelText("Due date and time"), { target: { value: "2026-05-08T10:00" } });
  await userEvent.click(screen.getByRole("button", { name: "Save the date" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Saved the due date.");
  expect(sent(calls)[0].body).toEqual({ due_at: new Date("2026-05-08T10:00").toISOString() });
});

test("shows the due date in local time, with its state in words", async () => {
  const due = later(2);
  mount({ "GET /api/cards/c1": () => json(sheet({ due_at: due })) });
  expect(await screen.findByLabelText("Due date and time")).toHaveValue(localInput(due));
  expect(screen.getByText("Due within a day", { exact: false })).toBeInTheDocument();
});

test("says a date that has passed is late", async () => {
  mount({ "GET /api/cards/c1": () => json(sheet({ due_at: later(-1) })) });
  expect(await screen.findByText("Late", { exact: false })).toBeInTheDocument();
});

test("marks the date done, and clears it", async () => {
  const { calls } = mount({
    "GET /api/cards/c1": () => json(sheet({ due_at: later(5) })),
    "POST /api/cards/c1": saved,
  });
  await userEvent.click(await screen.findByRole("checkbox", { name: "Done" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Marked the date done.");
  expect(sent(calls)[0].body).toEqual({ due_done: true });
  await userEvent.click(screen.getByRole("button", { name: "Clear the date" }));
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Cleared the due date."));
  expect(sent(calls)[1].body).toEqual({ due_at: null });
});

test("unmarks a done date", async () => {
  const { calls } = mount({
    "GET /api/cards/c1": () => json(sheet({ due_at: later(5), due_done: true })),
    "POST /api/cards/c1": saved,
  });
  await userEvent.click(await screen.findByRole("checkbox", { name: "Done" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Marked the date not done.");
  expect(sent(calls)[0].body).toEqual({ due_done: false });
});

test("says why a due date was not saved", async () => {
  mount({ "POST /api/cards/c1": refused("Another change came first. Read the card again.", 409) });
  fireEvent.change(await screen.findByLabelText("Due date and time"), { target: { value: "2026-05-08T10:00" } });
  await userEvent.click(screen.getByRole("button", { name: "Save the date" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first. Read the card again.");
});

test("a viewer reads the title, description and due date and changes none of them", async () => {
  mount({ "GET /api/cards/c1": () => json(sheet({ description: "Notes", due_at: later(5) })) }, { board: viewer });
  expect(await screen.findByText("Notes")).toBeInTheDocument();
  expect(screen.queryByRole("textbox", { name: "Title" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Edit the description" })).toBeNull();
  expect(screen.queryByLabelText("Due date and time")).toBeNull();
  expect(screen.queryByRole("checkbox", { name: "Done" })).toBeNull();
});

test("a viewer sees that there is no due date", async () => {
  mount({}, { board: viewer });
  expect(await screen.findByText("No due date.")).toBeInTheDocument();
});

test("reads and writes local times across a daylight saving change", async () => {
  vi.stubEnv("TZ", "America/New_York");
  // The clocks change at 07:00 UTC on 8 March 2026 (from 02:00 to 03:00 local).
  expect(localInput("2026-03-08T06:30:00Z")).toBe("2026-03-08T01:30");
  expect(localInput("2026-03-08T07:30:00Z")).toBe("2026-03-08T03:30");
  expect(isoOf("2026-03-08T01:30")).toBe("2026-03-08T06:30:00.000Z");
  expect(isoOf("2026-03-08T03:30")).toBe("2026-03-08T07:30:00.000Z");
  // In November the clocks change back, so 07:00 local is 12:00 UTC.
  expect(localInput("2026-11-01T12:00:00Z")).toBe("2026-11-01T07:00");
  expect(isoOf("2026-11-01T07:00")).toBe("2026-11-01T12:00:00.000Z");
});

test("the due date input shows and sends the same instant as the card", async () => {
  vi.stubEnv("TZ", "Asia/Kolkata");
  const due = "2026-05-08T04:30:00.000Z";
  mount({ "GET /api/cards/c1": () => json(sheet({ due_at: due })) });
  expect(await screen.findByLabelText("Due date and time")).toHaveValue("2026-05-08T10:00");
  expect(isoOf(localInput(due))).toBe(due);
});

test("a due date that is cleared in the field cannot be saved", async () => {
  mount();
  fireEvent.change(await screen.findByLabelText("Due date and time"), { target: { value: "" } });
  expect(screen.getByRole("button", { name: "Save the date" })).toBeDisabled();
});

test("says why the date could not be cleared, and keeps it", async () => {
  mount({
    "GET /api/cards/c1": () => json(sheet({ due_at: later(5) })),
    "POST /api/cards/c1": refused("Another change came first. Read the card again.", 409),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Clear the date" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
  expect(screen.getByLabelText("Due date and time")).not.toHaveValue("");
});

test("says why the done mark could not be saved, and leaves the box as it was", async () => {
  mount({
    "GET /api/cards/c1": () => json(sheet({ due_at: later(5) })),
    "POST /api/cards/c1": refused("Another change came first. Read the card again.", 409),
  });
  await userEvent.click(await screen.findByRole("checkbox", { name: "Done" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
  expect(screen.getByRole("checkbox", { name: "Done" })).not.toBeChecked();
});

test("pressing Enter in the title without a change sends nothing", async () => {
  const { calls } = mount();
  const title = await screen.findByRole("textbox", { name: "Title" });
  title.focus();
  await userEvent.keyboard("{Enter}");
  expect(sent(calls)).toEqual([]);
});
