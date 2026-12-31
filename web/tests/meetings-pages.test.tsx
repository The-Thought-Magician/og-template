import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test } from "vitest";
import MeetingsPage from "@/app/meetings/page";
import MeetingPage from "@/app/meetings/[id]/page";
import type { Meeting, MeetingSummary } from "@/lib/api";
import { router } from "./navigation";
import { config, json, open } from "./server";

const on = () => json({ ...config, meetings: true });
const empty = () => new Response(null, { status: 204 });

const summary: MeetingSummary = {
  id: "m2",
  title: "Weekly",
  mine: true,
  team_id: null,
  started_at: "2026-12-31T10:00:00Z",
  seconds: 0,
  state: "stopped",
  notes_state: "ready",
};

const meeting = (changes: Partial<Meeting> = {}): Meeting => ({
  ...summary,
  id: "i1",
  title: "Weekly",
  problem: null,
  summary: "Plan the launch.",
  decisions: ["Launch on Monday"],
  tasks: [{ id: "k1", text: "Book the room", who: null, when: null, made: false, card_id: null }],
  parts: [{ number: 1, state: "failed", text: "", problem: "Could not hear.", audio_until: "2027-01-30T00:00:00Z" }],
  ...changes,
});

const plan = {
  id: "b1",
  title: "Plan",
  colour: "blue",
  archived: false,
  team_id: "t1",
  role: "member",
  template: false,
  shared: false,
  lists: [{ id: "l1", title: "To do" }],
  labels: [],
  people: [],
  cards: [],
};

const crew = [{ id: "t1", name: "Crew", role: "member", pro: false }];

describe("the meetings list", () => {
  test("names what is missing and does not start a meeting", async () => {
    open(<MeetingsPage />, {
      "GET /api/config": on,
      "GET /api/meetings": () => json({ meetings: [], missing: ["STORAGE_PROVIDER"] }),
    });
    expect(await screen.findByText("Meetings need these settings first: STORAGE_PROVIDER.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Start a meeting" })).toBeDisabled();
  });

  test("starts a meeting with its title and opens it", async () => {
    const calls = open(<MeetingsPage />, {
      "GET /api/config": on,
      "GET /api/meetings": () => json({ meetings: [summary], missing: [] }),
      "POST /api/meetings": () => json({ id: "m3" }, 201),
    });
    expect(await screen.findByRole("link", { name: "Weekly" })).toBeTruthy();
    await userEvent.type(screen.getByRole("textbox"), "  Plan  ");
    await userEvent.click(screen.getByRole("button", { name: "Start a meeting" }));
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/meetings/m3"));
    expect(calls.find((call) => call.route === "POST /api/meetings")?.body).toEqual({ title: "Plan" });
  });
});

describe("one meeting", () => {
  test("a viewer sees no control that changes the meeting", async () => {
    open(<MeetingPage />, {
      "GET /api/config": on,
      "GET /api/teams": () => json(crew),
      "GET /api/meetings/i1": () => json(meeting({ mine: false, parts: [] })),
    });
    expect(await screen.findByText("Plan the launch.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Save the title" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Delete this meeting" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Share with the team" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Start recording" })).toBeNull();
  });

  test("the owner tries a failed part again", async () => {
    const calls = open(<MeetingPage />, {
      "GET /api/config": on,
      "GET /api/teams": () => json(crew),
      "GET /api/meetings/i1": () => json(meeting()),
      "POST /api/meetings/i1/parts/1/retry": empty,
    });
    expect(await screen.findByText("Could not hear.")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Try part 1 again" }));
    await waitFor(() => expect(calls.some((call) => call.route === "POST /api/meetings/i1/parts/1/retry")).toBe(true));
  });

  test("a ticked task becomes a card on the board and list picked", async () => {
    const calls = open(<MeetingPage />, {
      "GET /api/config": on,
      "GET /api/teams": () => json(crew),
      "GET /api/teams/t1/boards": () => json([{ id: "b1", title: "Plan", colour: "blue", archived: false }]),
      "GET /api/boards/b1": () => json(plan),
      "GET /api/meetings/i1": () => json(meeting({ parts: [] })),
      "POST /api/meetings/i1/tasks/k1/card": () => json({ card_id: "c1" }, 201),
    });
    expect(await screen.findByText("Book the room")).toBeTruthy();
    await userEvent.click(screen.getByRole("checkbox", { name: "Book the room" }));
    const form = screen.getByRole("form", { name: "Make cards" });
    await userEvent.selectOptions(within(form).getByRole("combobox", { name: "Team" }), "t1");
    await userEvent.selectOptions(await within(form).findByRole("combobox", { name: "Board" }), "b1");
    await userEvent.selectOptions(await within(form).findByRole("combobox", { name: "List" }), "l1");
    await userEvent.click(within(form).getByRole("button", { name: "Make cards for the ticked tasks" }));
    expect(await screen.findByText("One card was made.")).toBeTruthy();
    const made = calls.find((call) => call.route === "POST /api/meetings/i1/tasks/k1/card");
    expect(made?.body).toEqual({ board_id: "b1", list_id: "l1" });
  });

  test("a recording asks everyone to be told first, and the owner can start it", async () => {
    open(<MeetingPage />, {
      "GET /api/config": on,
      "GET /api/teams": () => json(crew),
      "GET /api/meetings/i1": () => json(meeting({ state: "recording", notes_state: "none", parts: [] })),
    });
    expect(await screen.findByText("Tell the others that you are recording.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Start recording" })).toBeTruthy();
  });

  test("deleting asks first, then removes the meeting and goes to the list", async () => {
    const calls = open(<MeetingPage />, {
      "GET /api/config": on,
      "GET /api/teams": () => json(crew),
      "GET /api/meetings/i1": () => json(meeting({ parts: [] })),
      "DELETE /api/meetings/i1": empty,
    });
    expect(await screen.findByText("Plan the launch.")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Delete this meeting" }));
    expect(calls.some((call) => call.route === "DELETE /api/meetings/i1")).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "Delete the meeting" }));
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/meetings"));
  });
});
