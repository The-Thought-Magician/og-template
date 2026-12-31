import { screen, within } from "@testing-library/react";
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

test.each([
  ["someone else's meeting", meeting({ mine: false }), true],
  ["notes not yet ready", meeting({ notes_state: "writing" }), true],
  ["the owner's ready notes", meeting(), false],
])("the correction is hidden for %s", async (_, shown, hidden) => {
  open(<Notes meeting={shown} reload={async () => {}} />, on);
  await screen.findByText("Plan the launch.");
  expect(screen.queryByRole("button", { name: "Correct the notes" }) === null).toBe(hidden);
});
