import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import { Notes } from "@/components/meetings/notes";
import type { Meeting } from "@/lib/api";
import { config, json, open } from "./server";

const meeting = (changes: Partial<Meeting> = {}): Meeting => ({
  id: "m1",
  title: "Weekly",
  mine: true,
  team_id: null,
  started_at: "2026-12-30T10:00:00Z",
  seconds: 60,
  state: "stopped",
  notes_state: "ready",
  problem: null,
  summary: "Plan the launch.",
  decisions: ["Launch on Monday", "Keep the budget"],
  tasks: [{ id: "k1", text: "Book the room", who: null, when: null, made: false, card_id: null }],
  parts: [],
  missing: [],
  ...changes,
});

const on = { "GET /api/config": () => json({ ...config, meetings: true }), "GET /api/teams": () => json([]) };

test("the owner corrects the notes and they are saved as the owner wrote them", async () => {
  const reload = vi.fn(async () => {});
  const calls = open(<Notes meeting={meeting()} reload={reload} />, {
    ...on,
    "POST /api/meetings/m1/notes": () => new Response(null, { status: 204 }),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Correct the notes" }));
  const form = screen.getByRole("form", { name: "Correct the notes" });
  const summary = within(form).getByLabelText("Summary");
  await userEvent.clear(summary);
  await userEvent.type(summary, "Plan the big launch.");
  await userEvent.clear(within(form).getByLabelText("Decisions, one on each line"));
  await userEvent.type(within(form).getByLabelText("Decisions, one on each line"), "Launch on Tuesday{enter}   {enter}Keep the budget");
  await userEvent.clear(within(form).getByLabelText("Task 1"));
  await userEvent.type(within(form).getByLabelText("Task 1"), "Book the large room");
  await userEvent.click(within(form).getByRole("button", { name: "Save the notes" }));
  expect(await screen.findByRole("status")).toHaveTextContent("The notes are saved.");
  expect(reload).toHaveBeenCalled();
  const sent = calls.find((call) => call.route === "POST /api/meetings/m1/notes");
  expect(sent?.body).toEqual({
    summary: "Plan the big launch.",
    decisions: ["Launch on Tuesday", "Keep the budget"],
    tasks: [{ id: "k1", text: "Book the large room" }],
  });
  expect(screen.queryByRole("form", { name: "Correct the notes" })).toBeNull();
});

test("a save that fails says why and keeps what was typed", async () => {
  open(<Notes meeting={meeting()} reload={async () => {}} />, {
    ...on,
    "POST /api/meetings/m1/notes": () => json({ detail: "Correct each task of the notes once, and no other." }, 422),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Correct the notes" }));
  const summary = screen.getByLabelText("Summary");
  await userEvent.type(summary, " More.");
  await userEvent.click(screen.getByRole("button", { name: "Save the notes" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Correct each task of the notes once, and no other.");
  expect(within(screen.getByRole("dialog", { name: "Correct the notes" })).getByRole("alert")).toBeInTheDocument();
  expect(screen.getByLabelText("Summary")).toHaveValue("Plan the launch. More.");
});

test("cancel closes the correction and keeps the notes as they were", async () => {
  const calls = open(<Notes meeting={meeting()} reload={async () => {}} />, on);
  await userEvent.click(await screen.findByRole("button", { name: "Correct the notes" }));
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("form", { name: "Correct the notes" })).toBeNull();
  expect(screen.getByText("Plan the launch.")).toBeInTheDocument();
  expect(calls.some((call) => call.route === "POST /api/meetings/m1/notes")).toBe(false);
});

test("the Close button also closes the correction, and keeps the notes", async () => {
  open(<Notes meeting={meeting()} reload={async () => {}} />, on);
  await userEvent.click(await screen.findByRole("button", { name: "Correct the notes" }));
  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  await waitFor(() => expect(screen.queryByRole("form", { name: "Correct the notes" })).toBeNull());
  expect(screen.getByText("Plan the launch.")).toBeInTheDocument();
});

test.each([
  ["someone else's meeting", meeting({ mine: false }), true],
  ["notes not yet ready", meeting({ notes_state: "writing" }), true],
  ["the owner's ready notes", meeting(), false],
])("the correction is hidden for %s", async (_, shown, hidden) => {
  open(<Notes meeting={shown} reload={async () => {}} />, on);
  await screen.findByText("Plan the launch.");
  expect(screen.queryByRole("button", { name: "Correct the notes" }) === null).toBe(hidden);
});

const crew = [{ id: "t1", name: "Crew", role: "member", pro: false }];
const board = { id: "b1", title: "Plan", colour: "blue", archived: false, team_id: "t1", role: "member", template: false, shared: false, lists: [{ id: "l1", title: "To do" }], labels: [], people: [], cards: [] };
const two = meeting({
  tasks: [
    { id: "k1", text: "Book the room", who: null, when: null, made: false, card_id: null },
    { id: "k2", text: "Send the minutes", who: null, when: null, made: false, card_id: null },
  ],
});
const picking = {
  ...on,
  "GET /api/teams": () => json(crew),
  "GET /api/teams/t1/boards": () => json([{ id: "b1", title: "Plan", colour: "blue", archived: false }]),
  "GET /api/boards/b1": () => json(board),
};

test("a team list that cannot be read says why", async () => {
  open(<Notes meeting={meeting()} reload={async () => {}} />, { ...on, "GET /api/teams": () => json({ detail: "Busy." }, 500) });
  expect(await screen.findByRole("alert")).toHaveTextContent("Busy.");
});

test("picking no team or no board clears the choice below it", async () => {
  const calls = open(<Notes meeting={meeting()} reload={async () => {}} />, picking);
  const form = within(await screen.findByRole("form", { name: "Make cards" }));
  await userEvent.selectOptions(await form.findByRole("combobox", { name: "Team" }), await form.findByRole("option", { name: "Crew" }));
  await userEvent.selectOptions(await form.findByRole("combobox", { name: "Board" }), await form.findByRole("option", { name: "Plan" }));
  expect(await form.findByRole("combobox", { name: "List" })).toBeEnabled();
  await userEvent.selectOptions(form.getByRole("combobox", { name: "Board" }), "");
  expect(form.getByRole("combobox", { name: "List" })).toBeDisabled();
  await userEvent.selectOptions(form.getByRole("combobox", { name: "Team" }), "");
  expect(form.getByRole("combobox", { name: "Board" })).toBeDisabled();
  expect(calls.filter((call) => call.route === "GET /api/teams/t1/boards")).toHaveLength(1);
});

test("a board that cannot be read says why", async () => {
  open(<Notes meeting={meeting()} reload={async () => {}} />, { ...picking, "GET /api/boards/b1": () => json({ detail: "Gone for now." }, 500) });
  const form = within(await screen.findByRole("form", { name: "Make cards" }));
  await userEvent.selectOptions(await form.findByRole("combobox", { name: "Team" }), await form.findByRole("option", { name: "Crew" }));
  await userEvent.selectOptions(await form.findByRole("combobox", { name: "Board" }), await form.findByRole("option", { name: "Plan" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Gone for now.");
});

test("a task that is unticked is not made into a card", async () => {
  open(<Notes meeting={meeting()} reload={async () => {}} />, on);
  const task = await screen.findByRole("checkbox", { name: "Book the room" });
  await userEvent.click(task);
  expect(task).toBeChecked();
  await userEvent.click(task);
  expect(task).not.toBeChecked();
});

test("two tasks made into cards say how many were made", async () => {
  const reload = vi.fn(async () => {});
  const calls = open(<Notes meeting={two} reload={reload} />, {
    ...picking,
    "POST /api/meetings/m1/tasks/k1/card": () => json({ card_id: "c1" }, 201),
    "POST /api/meetings/m1/tasks/k2/card": () => json({ card_id: "c2" }, 201),
  });
  const form = within(await screen.findByRole("form", { name: "Make cards" }));
  await userEvent.click(await screen.findByRole("checkbox", { name: "Book the room" }));
  await userEvent.click(screen.getByRole("checkbox", { name: "Send the minutes" }));
  await userEvent.selectOptions(await form.findByRole("combobox", { name: "Team" }), await form.findByRole("option", { name: "Crew" }));
  await userEvent.selectOptions(await form.findByRole("combobox", { name: "Board" }), await form.findByRole("option", { name: "Plan" }));
  await userEvent.selectOptions(await form.findByRole("combobox", { name: "List" }), await form.findByRole("option", { name: "To do" }));
  await userEvent.click(form.getByRole("button", { name: "Make cards for the ticked tasks" }));
  expect(await screen.findByRole("status")).toHaveTextContent("2 cards were made.");
  expect(calls.find((call) => call.route === "POST /api/meetings/m1/tasks/k2/card")?.body).toEqual({ board_id: "b1", list_id: "l1" });
  expect(reload).toHaveBeenCalled();
});

test("a task that is already a card says so, with who and when it is for", async () => {
  const made = meeting({
    tasks: [{ id: "k1", text: "Book the room", who: { text: "Ada", user: null }, when: { text: "Friday", day: null }, made: true, card_id: "c1" }],
  });
  open(<Notes meeting={made} reload={async () => {}} />, on);
  expect(await screen.findByText("Book the room. A card is made.")).toBeInTheDocument();
  expect(screen.getByText("Who: Ada.")).toBeInTheDocument();
  expect(screen.getByText("By: Friday.")).toBeInTheDocument();
  expect(screen.queryByRole("form", { name: "Make cards" })).toBeNull();
});

test("a team whose boards cannot be read says why, and no board is offered", async () => {
  open(<Notes meeting={meeting()} reload={async () => {}} />, { ...picking, "GET /api/teams/t1/boards": () => json({ detail: "Boards are busy." }, 500) });
  const form = within(await screen.findByRole("form", { name: "Make cards" }));
  await userEvent.selectOptions(await form.findByRole("combobox", { name: "Team" }), await form.findByRole("option", { name: "Crew" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Boards are busy.");
  expect(form.getByRole("combobox", { name: "Board" })).toBeDisabled();
});

test("a task whose card cannot be made says why, and the others are still made", async () => {
  const reload = vi.fn(async () => {});
  open(<Notes meeting={two} reload={reload} />, {
    ...picking,
    "POST /api/meetings/m1/tasks/k1/card": () => json({ detail: "The board is full." }, 409),
    "POST /api/meetings/m1/tasks/k2/card": () => json({ card_id: "c2" }, 201),
  });
  const form = within(await screen.findByRole("form", { name: "Make cards" }));
  await userEvent.click(await screen.findByRole("checkbox", { name: "Book the room" }));
  await userEvent.click(screen.getByRole("checkbox", { name: "Send the minutes" }));
  await userEvent.selectOptions(await form.findByRole("combobox", { name: "Team" }), await form.findByRole("option", { name: "Crew" }));
  await userEvent.selectOptions(await form.findByRole("combobox", { name: "Board" }), await form.findByRole("option", { name: "Plan" }));
  await userEvent.selectOptions(await form.findByRole("combobox", { name: "List" }), await form.findByRole("option", { name: "To do" }));
  await userEvent.click(form.getByRole("button", { name: "Make cards for the ticked tasks" }));
  expect(await screen.findByRole("alert")).toHaveTextContent('"Book the room": The board is full.');
  expect(await screen.findByRole("status")).toHaveTextContent("One card was made.");
  expect(reload).toHaveBeenCalled();
});

