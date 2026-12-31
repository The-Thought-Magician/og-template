import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test, vi } from "vitest";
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
  missing: [],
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

describe("the meeting page rules", () => {
  test("the owner renames the meeting and the title is saved", async () => {
    const calls = open(<MeetingPage />, {
      "GET /api/config": on,
      "GET /api/teams": () => json(crew),
      "GET /api/meetings/i1": () => json(meeting({ parts: [] })),
      "POST /api/meetings/i1": empty,
    });
    const title = await screen.findByRole("textbox", { name: "Title" });
    await userEvent.clear(title);
    await userEvent.type(title, "Monthly");
    await userEvent.click(screen.getByRole("button", { name: "Save the title" }));
    expect(await screen.findByRole("status")).toHaveTextContent("The title is saved.");
    expect(calls.find((call) => call.route === "POST /api/meetings/i1")?.body).toEqual({ title: "Monthly" });
  });

  test("the owner shares the meeting with a team, then makes it private after a yes", async () => {
    const shared = meeting({ team_id: "t1", parts: [] });
    const calls = open(<MeetingPage />, {
      "GET /api/config": on,
      "GET /api/teams": () => json(crew),
      "GET /api/meetings/i1": [() => json(meeting({ parts: [] })), () => json(shared)],
      "POST /api/meetings/i1/share": empty,
      "DELETE /api/meetings/i1/share": empty,
    });
    const sharing = within(await screen.findByRole("region", { name: "Sharing" }));
    const team = await sharing.findByLabelText("Team");
    await within(team).findByRole("option", { name: "Crew" });
    await userEvent.selectOptions(team, "t1");
    await userEvent.click(sharing.getByRole("button", { name: "Share with the team" }));
    expect(await screen.findByRole("status")).toHaveTextContent("The meeting is shared with the team.");
    expect(calls.find((call) => call.route === "POST /api/meetings/i1/share")?.body).toEqual({ team_id: "t1" });
    await userEvent.click(await screen.findByRole("button", { name: "Make it private" }));
    await userEvent.click(screen.getByRole("button", { name: "Make it private" }));
    await waitFor(() => expect(calls.some((call) => call.route === "DELETE /api/meetings/i1/share")).toBe(true));
  });

  test("the page names the settings that are missing", async () => {
    open(<MeetingPage />, {
      "GET /api/config": on,
      "GET /api/teams": () => json(crew),
      "GET /api/meetings/i1": () => json(meeting({ missing: ["STORAGE_PROVIDER", "QUEUE_PROVIDER"], parts: [] })),
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("Meetings need these settings first: STORAGE_PROVIDER, QUEUE_PROVIDER.");
  });

  test("a part left being heard can be tried again, and notes left being written can be written again", async () => {
    open(<MeetingPage />, {
      "GET /api/config": on,
      "GET /api/teams": () => json(crew),
      "GET /api/meetings/i1": () =>
        json(meeting({ parts: [{ number: 1, state: "transcribing", text: "", problem: null, audio_until: null }] })),
    });
    expect(await screen.findByRole("button", { name: "Try part 1 again" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Write the notes again" })).toBeNull();
  });

  test("notes left being written are written again", async () => {
    const done = { number: 1, state: "done" as const, text: "Hello", problem: null, audio_until: null };
    open(<MeetingPage />, {
      "GET /api/config": on,
      "GET /api/teams": () => json(crew),
      "GET /api/meetings/i1": () => json(meeting({ notes_state: "writing", parts: [done] })),
    });
    expect(await screen.findByRole("button", { name: "Write the notes again" })).toBeInTheDocument();
  });

  test.each([
    ["a file of 5 minutes", 300, "audio/webm", "POST /api/meetings/i1/parts", null],
    ["a file longer than 5 minutes", 301, "audio/webm", null, "That file is longer than 5 minutes. Cut it, or upload a shorter one."],
    ["a file the browser cannot read", null, "audio/webm", null, "That file could not be read. Try another file."],
  ])("an upload of %s is checked before it is sent", async (_, seconds, type, sent, refusal) => {
    vi.stubGlobal("Audio", fakeAudio(seconds));
    URL.createObjectURL = vi.fn(() => "blob:upload");
    URL.revokeObjectURL = vi.fn();
    const calls = open(<MeetingPage />, {
      "GET /api/config": on,
      "GET /api/teams": () => json(crew),
      "GET /api/meetings/i1": () => json(meeting({ mine: true, state: "recording", notes_state: "none", parts: [] })),
      "POST /api/meetings/i1/parts": () => json({ url: "https://storage.example.com/upload" }, 201),
    });
    await screen.findByRole("heading", { name: "Weekly" });
    const input = screen.getByLabelText("Or upload an audio file of up to 5 minutes");
    await userEvent.upload(input, new File(["sound"], "talk.webm", { type }));
    if (refusal) {
      expect(await screen.findByRole("alert")).toHaveTextContent(refusal);
      expect(calls.some((call) => call.route === "POST /api/meetings/i1/parts")).toBe(false);
    } else {
      await waitFor(() => expect(calls.some((call) => call.route === sent)).toBe(true));
      expect(screen.queryByText(/longer than 5 minutes/)).toBeNull();
    }
    vi.unstubAllGlobals();
  });
});

/** An audio element that reports the length it is given, or fails when it is given none. */
function fakeAudio(seconds: number | null) {
  return class {
    preload = "";
    duration = seconds ?? 0;
    onloadedmetadata: (() => void) | null = null;
    onerror: (() => void) | null = null;

    set src(_address: string) {
      queueMicrotask(() => (seconds === null ? this.onerror : this.onloadedmetadata)?.());
    }
  };
}
