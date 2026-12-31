import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentProps } from "react";
import { expect, test, vi } from "vitest";
import { CardDialog } from "@/components/boards/card-dialog";
import { localInput } from "@/components/boards/card-details";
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
const refused = (detail: string, status = 422) => () => json({ detail }, status);

function mount(routes: Routes = {}, base: Partial<Props> = {}) {
  const calls = serve({
    "GET /api/config": () => json(config),
    "GET /api/auth/me": () => json(user),
    "GET /api/teams/t1/boards": () => json([]),
    "GET /api/cards/c1": () => json(sheet()),
    ...routes,
  });
  const props: Props = { board: plan, cardId: "c1", version: 1, act: vi.fn(attempt), move: vi.fn(async () => ""), onClose: vi.fn(), ...base };
  const shown = render(
    <SessionProvider>
      <CardDialog {...props} />
    </SessionProvider>,
  );
  // Reads the card again, as a newer reading of the board does.
  const reread = (version: number) =>
    shown.rerender(
      <SessionProvider>
        <CardDialog {...props} version={version} />
      </SessionProvider>,
    );
  return { calls, reread };
}

const sent = (calls: ReturnType<typeof mount>["calls"]) => calls.filter((call) => !call.route.startsWith("GET"));
const viewer = { ...plan, role: "viewer" as const };
const later = (hours: number) => new Date(Date.now() + hours * 3_600_000).toISOString();
const editDate = async () => userEvent.click(await screen.findByRole("button", { name: "Edit the due date" }));

test("saves an edited description with its line breaks, then shows it as saved", async () => {
  const { calls } = mount({ "POST /api/cards/c1": saved });
  await userEvent.click(await screen.findByRole("button", { name: "Edit the description" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Description" }), "Line one{enter}Line two");
  await userEvent.click(screen.getByRole("button", { name: "Save the description" }));
  expect(await screen.findByRole("button", { name: "Edit the description" })).toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent("Saved the description.");
  expect(sent(calls)[0].body).toEqual({ description: "Line one\nLine two" });
});

test("says when someone changed the description while it is being typed, and shows their text above the box", async () => {
  const { reread } = mount({ "GET /api/cards/c1": [() => json(sheet({ description: "Old" })), () => json(sheet({ description: "Ada wrote this" }))] });
  await userEvent.click(await screen.findByRole("button", { name: "Edit the description" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Description" }), "!");
  reread(2);
  const notice = await screen.findByRole("alert");
  expect(notice).toHaveTextContent("Someone changed the description while you were typing. Saving replaces their text.");
  expect(notice).toHaveTextContent("Ada wrote this");
  expect(notice.compareDocumentPosition(screen.getByRole("textbox", { name: "Description" })) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(screen.getByRole("textbox", { name: "Description" })).toHaveValue("Old!");
});

test("saving after someone else changed the description replaces their text, and the notice goes", async () => {
  const { calls, reread } = mount({
    "GET /api/cards/c1": [() => json(sheet({ description: "Old" })), () => json(sheet({ description: "Ada wrote this" }))],
    "POST /api/cards/c1": saved,
  });
  await userEvent.click(await screen.findByRole("button", { name: "Edit the description" }));
  await userEvent.type(screen.getByRole("textbox", { name: "Description" }), "!");
  reread(2);
  await screen.findByRole("alert");
  await userEvent.click(screen.getByRole("button", { name: "Save the description" }));
  expect(await screen.findByRole("button", { name: "Edit the description" })).toBeInTheDocument();
  expect(sent(calls)[0].body).toEqual({ description: "Old!" });
  expect(screen.queryByRole("alert")).toBeNull();
});

test("no notice shows when the description reads the same again, or when nothing is being edited", async () => {
  const { reread } = mount({ "GET /api/cards/c1": () => json(sheet({ description: "Old" })) });
  await userEvent.click(await screen.findByRole("button", { name: "Edit the description" }));
  reread(2);
  expect(await screen.findByRole("textbox", { name: "Description" })).toHaveValue("Old");
  expect(screen.queryByRole("alert")).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  reread(3);
  expect(await screen.findByRole("button", { name: "Edit the description" })).toBeInTheDocument();
  expect(screen.queryByRole("alert")).toBeNull();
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

test("cancels an edit of the description without sending anything", async () => {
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
  await editDate();
  fireEvent.change(screen.getByLabelText("Due date and time"), { target: { value: "2026-05-08T10:00" } });
  await userEvent.click(screen.getByRole("button", { name: "Save the date" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Saved the due date.");
  expect(sent(calls)[0].body).toEqual({ due_at: new Date("2026-05-08T10:00").toISOString() });
  expect(screen.queryByLabelText("Due date and time")).toBeNull();
});

test("shows the due date with its state in words, and the field in local time once Edit is pressed", async () => {
  const due = later(2);
  mount({ "GET /api/cards/c1": () => json(sheet({ due_at: due })) });
  expect(await screen.findByText("Due soon", { exact: false })).toBeInTheDocument();
  await editDate();
  expect(screen.getByLabelText("Due date and time")).toHaveValue(localInput(due));
});

test("says a date that has passed is late", async () => {
  mount({ "GET /api/cards/c1": () => json(sheet({ due_at: later(-1) })) });
  expect(await screen.findByText("Late", { exact: false })).toBeInTheDocument();
});

test("marks the date done outside the field, and clears the date from the field", async () => {
  const { calls } = mount({
    "GET /api/cards/c1": () => json(sheet({ due_at: later(5) })),
    "POST /api/cards/c1": saved,
  });
  await userEvent.click(await screen.findByRole("checkbox", { name: "Done" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Marked the date done.");
  expect(sent(calls)[0].body).toEqual({ due_done: true });
  await editDate();
  await userEvent.click(screen.getByRole("button", { name: "Clear the date" }));
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Cleared the due date."));
  expect(sent(calls)[1].body).toEqual({ due_at: null });
});

test("Done stays reachable while the date is being edited", async () => {
  mount({ "GET /api/cards/c1": () => json(sheet({ due_at: later(5) })) });
  await editDate();
  expect(screen.getByRole("checkbox", { name: "Done" })).toBeInTheDocument();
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

test("says why the done mark could not be saved, and leaves the box as it was", async () => {
  mount({
    "GET /api/cards/c1": () => json(sheet({ due_at: later(5) })),
    "POST /api/cards/c1": refused("Another change came first. Read the card again.", 409),
  });
  await userEvent.click(await screen.findByRole("checkbox", { name: "Done" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
  expect(screen.getByRole("checkbox", { name: "Done" })).not.toBeChecked();
});

test("says why a due date was not saved, and keeps the field open", async () => {
  mount({ "POST /api/cards/c1": refused("Another change came first. Read the card again.", 409) });
  await editDate();
  fireEvent.change(screen.getByLabelText("Due date and time"), { target: { value: "2026-05-08T10:00" } });
  await userEvent.click(screen.getByRole("button", { name: "Save the date" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first. Read the card again.");
  expect(screen.getByLabelText("Due date and time")).toHaveValue("2026-05-08T10:00");
});

test("Cancel closes the date field and sends nothing", async () => {
  const { calls } = mount({ "GET /api/cards/c1": () => json(sheet({ due_at: later(5) })) });
  await editDate();
  fireEvent.change(screen.getByLabelText("Due date and time"), { target: { value: "2026-05-08T10:00" } });
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByLabelText("Due date and time")).toBeNull();
  expect(sent(calls)).toEqual([]);
});

test("says why the date could not be cleared, and keeps it", async () => {
  mount({
    "GET /api/cards/c1": () => json(sheet({ due_at: later(5) })),
    "POST /api/cards/c1": refused("Another change came first. Read the card again.", 409),
  });
  await editDate();
  await userEvent.click(screen.getByRole("button", { name: "Clear the date" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
  expect(screen.getByLabelText("Due date and time")).not.toHaveValue("");
});

test("a due date that is cleared in the field cannot be saved", async () => {
  mount();
  await editDate();
  fireEvent.change(screen.getByLabelText("Due date and time"), { target: { value: "" } });
  expect(screen.getByRole("button", { name: "Save the date" })).toBeDisabled();
});

test("a viewer reads the description and the due date and changes neither", async () => {
  mount({ "GET /api/cards/c1": () => json(sheet({ description: "Notes", due_at: later(5) })) }, { board: viewer });
  expect(await screen.findByText("Notes")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Edit the description" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Edit the due date" })).toBeNull();
  expect(screen.queryByRole("checkbox", { name: "Done" })).toBeNull();
});

test("a viewer sees that there is no due date", async () => {
  mount({}, { board: viewer });
  expect(await screen.findByText("No due date.")).toBeInTheDocument();
});
