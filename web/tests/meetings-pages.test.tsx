import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";
import MeetingsPage from "@/app/meetings/page";
import MeetingPage from "@/app/meetings/[id]/page";
import { Header } from "@/components/header";
import type { Meeting, MeetingSummary } from "@/lib/api";
import { router, url } from "./navigation";
import { Boundary, config, json, notFoundDigest, open } from "./server";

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

// A section of the meeting is on show when the address says so, as in the page's tabs.
const tab = (name: string) => {
  url.search = `show=${name}`;
};

// The new meeting form is made in a panel, which the New meeting button opens.
const startPanel = async () => userEvent.click(await screen.findByRole("button", { name: "New meeting" }));

afterEach(() => {
  url.search = "";
});

describe("the header", () => {
  test("links to meetings while they are on", async () => {
    open(<Header />, { "GET /api/config": () => json({ ...config, meetings: true }) });
    expect(await screen.findByRole("link", { name: "Meetings" })).toHaveAttribute("href", "/meetings");
  });
});

describe("the meetings list", () => {
  test("names what is missing and does not start a meeting", async () => {
    open(<MeetingsPage />, {
      "GET /api/config": on,
      "GET /api/meetings": () => json({ meetings: [], missing: ["STORAGE_PROVIDER"] }),
    });
    expect(await screen.findByText("Meetings need these settings first: STORAGE_PROVIDER.")).toBeTruthy();
    await startPanel();
    expect(screen.getByRole("button", { name: "Start a meeting" })).toBeDisabled();
  });

  test("the missing settings are said inside the New meeting panel, and only there once it is open", async () => {
    open(<MeetingsPage />, {
      "GET /api/config": on,
      "GET /api/meetings": () => json({ meetings: [], missing: ["STORAGE_PROVIDER"] }),
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("Meetings need these settings first: STORAGE_PROVIDER.");
    await startPanel();
    const panel = screen.getByRole("dialog", { name: "New meeting" });
    expect(within(panel).getByRole("alert")).toHaveTextContent("Meetings need these settings first: STORAGE_PROVIDER.");
    expect(screen.getAllByRole("alert")).toHaveLength(1);
  });

  test("the list is not there while meetings are off", async () => {
    open(
      <Boundary>
        <MeetingsPage />
      </Boundary>,
      { "GET /api/config": () => json({ ...config, meetings: false }) },
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("says why the list cannot be read", async () => {
    open(<MeetingsPage />, { "GET /api/config": on, "GET /api/meetings": () => json({ detail: "Try again later." }, 500) });
    expect(await screen.findByRole("alert")).toHaveTextContent("Try again later.");
    expect(screen.queryByRole("status")).toBeNull();
  });

  test("a meeting that cannot be started says why, and can be started again", async () => {
    open(<MeetingsPage />, {
      "GET /api/config": on,
      "GET /api/meetings": () => json({ meetings: [summary], missing: [] }),
      "POST /api/meetings": () => json({ detail: "The title is taken." }, 409),
    });
    await startPanel();
    await userEvent.type(screen.getByRole("textbox"), "Plan");
    await userEvent.click(screen.getByRole("button", { name: "Start a meeting" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The title is taken.");
    expect(within(screen.getByRole("dialog", { name: "New meeting" })).getByRole("alert")).toHaveTextContent("The title is taken.");
    expect(screen.getByRole("button", { name: "Start a meeting" })).toBeEnabled();
    expect(router.push).not.toHaveBeenCalled();
  });

  test("the list says whether each meeting is recording, shared with a team, or shared with the person", async () => {
    open(<MeetingsPage />, {
      "GET /api/config": on,
      "GET /api/meetings": () =>
        json({
          meetings: [
            { ...summary, id: "m4", title: "Standup", state: "recording" },
            { ...summary, id: "m5", title: "Review", mine: false, team_id: "t1" },
          ],
          missing: [],
        }),
    });
    expect(await screen.findByRole("link", { name: /Standup/ })).toBeInTheDocument();
    expect(screen.getByText(/Recording/)).toHaveTextContent("Only you.");
    expect(screen.getByText(/Shared with you/)).toHaveTextContent("Shared with a team.");
    expect(screen.getByText(/Shared with you/)).toHaveTextContent("Stopped");
  });

  test("starts a meeting with its title and opens it", async () => {
    const calls = open(<MeetingsPage />, {
      "GET /api/config": on,
      "GET /api/meetings": () => json({ meetings: [summary], missing: [] }),
      "POST /api/meetings": () => json({ id: "m3" }, 201),
    });
    expect(await screen.findByRole("link", { name: /Weekly/ })).toBeTruthy();
    await startPanel();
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
    tab("parts");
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
    tab("settings");
    const calls = open(<MeetingPage />, {
      "GET /api/config": on,
      "GET /api/teams": () => json(crew),
      "GET /api/meetings/i1": () => json(meeting({ parts: [] })),
      "DELETE /api/meetings/i1": empty,
    });
    expect(await screen.findByRole("heading", { name: "Weekly" })).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Delete this meeting" }));
    expect(calls.some((call) => call.route === "DELETE /api/meetings/i1")).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "Delete the meeting" }));
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/meetings"));
  });
});

describe("one meeting, when things go wrong", () => {
  const live = { mine: true, state: "recording" as const, notes_state: "none" as const, parts: [] };
  const base = () => ({
    "GET /api/config": on,
    "GET /api/teams": () => json(crew),
    "GET /api/meetings/i1": () => json(meeting(live)),
  });

  test("the meeting is not there while meetings are off", async () => {
    open(
      <Boundary>
        <MeetingPage />
      </Boundary>,
      { "GET /api/config": () => json({ ...config, meetings: false }) },
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("says why the meeting cannot be read", async () => {
    open(<MeetingPage />, { "GET /api/config": on, "GET /api/teams": () => json(crew), "GET /api/meetings/i1": () => json({ detail: "Gone for now." }, 500) });
    expect(await screen.findByRole("alert")).toHaveTextContent("Gone for now.");
  });

  test("a team the person cannot see is named as a team, and a team list that fails does not stop the page", async () => {
    tab("sharing");
    open(<MeetingPage />, {
      "GET /api/config": on,
      "GET /api/teams": () => json({ detail: "Busy." }, 500),
      "GET /api/meetings/i1": () => json(meeting({ team_id: "t9", parts: [] })),
    });
    expect(await screen.findByText(/Shared with a team\./)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Make it private" })).toBeInTheDocument();
  });

  test("a title that cannot be saved says why", async () => {
    tab("settings");
    open(<MeetingPage />, { ...base(), "GET /api/meetings/i1": () => json(meeting({ parts: [] })), "POST /api/meetings/i1": () => json({ detail: "The title is taken." }, 409) });
    const title = await screen.findByRole("textbox", { name: "Title" });
    await userEvent.clear(title);
    await userEvent.type(title, "Monthly");
    await userEvent.click(screen.getByRole("button", { name: "Save the title" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The title is taken.");
  });

  test("a meeting that cannot be deleted says why, and stays", async () => {
    tab("settings");
    open(<MeetingPage />, { ...base(), "GET /api/meetings/i1": () => json(meeting({ parts: [] })), "DELETE /api/meetings/i1": () => json({ detail: "Try again later." }, 500) });
    expect(await screen.findByRole("heading", { name: "Weekly" })).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Delete this meeting" }));
    await userEvent.click(screen.getByRole("button", { name: "Delete the meeting" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Try again later.");
    expect(router.push).not.toHaveBeenCalled();
  });

  test("the owner writes the notes again, and is told they are being written", async () => {
    const calls = open(<MeetingPage />, {
      ...base(),
      "GET /api/meetings/i1": () => json(meeting({ mine: true, state: "stopped", notes_state: "failed", parts: [{ number: 1, state: "done", text: "Hello", problem: null, audio_until: null }] })),
      "POST /api/meetings/i1/notes/write": empty,
    });
    await userEvent.click(await screen.findByRole("button", { name: "Write the notes again" }));
    expect(await screen.findByRole("status")).toHaveTextContent("The notes are being written.");
    expect(calls.some((call) => call.route === "POST /api/meetings/i1/notes/write")).toBe(true);
  });

  test("a file that is not a sound file is refused, and an empty file choice does nothing", async () => {
    const calls = open(<MeetingPage />, base());
    await screen.findByRole("heading", { name: "Weekly" });
    const input = screen.getByLabelText("Or upload an audio file of up to 5 minutes");
    fireEvent.change(input, { target: { files: [] } });
    expect(screen.queryByRole("alert")).toBeNull();
    fireEvent.change(input, { target: { files: [new File(["text"], "notes.txt", { type: "text/plain" })] } });
    expect(await screen.findByRole("alert")).toHaveTextContent("Use a sound file: ogg, webm, mp4, mpeg or wav.");
    expect(calls.some((call) => call.route === "POST /api/meetings/i1/parts")).toBe(false);
  });

  test("parts that the storage refuses wait to be sent again, the page warns before it is left, and the count is said", async () => {
    vi.stubGlobal("Audio", fakeAudio(300));
    URL.createObjectURL = vi.fn(() => "blob:upload");
    URL.revokeObjectURL = vi.fn();
    open(<MeetingPage />, {
      ...base(),
      "POST /api/meetings/i1/parts": () => json({ url: "https://storage.example.com/upload", headers: {} }, 201),
      "PUT https://storage.example.com/upload": () => new Response(null, { status: 500 }),
    });
    await screen.findByRole("heading", { name: "Weekly" });
    const input = screen.getByLabelText("Or upload an audio file of up to 5 minutes");
    await userEvent.upload(input, new File(["sound"], "talk.webm", { type: "audio/webm" }));
    expect(await screen.findByText("1 part waiting to be sent. Keep this page open.")).toBeInTheDocument();
    const leaving = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(leaving);
    expect(leaving.defaultPrevented).toBe(true);
    await userEvent.upload(input, new File(["sound"], "more.webm", { type: "audio/webm" }));
    expect(await screen.findByText("2 parts waiting to be sent. Keep this page open.")).toBeInTheDocument();
    vi.unstubAllGlobals();
  });

  test("stopping a recording saves its length, and the page says it has stopped", async () => {
    class Quiet {
      state = "inactive";
      ondataavailable: ((event: { data: Blob }) => void) | null = null;
      onstop: (() => void) | null = null;
      start() {
        this.state = "recording";
      }
      stop() {
        this.state = "inactive";
        this.onstop?.();
      }
      static isTypeSupported() {
        return true;
      }
    }
    vi.stubGlobal("MediaRecorder", Quiet);
    vi.stubGlobal(
      "AudioContext",
      class {
        createMediaStreamDestination() {
          return { stream: {} };
        }
        createMediaStreamSource() {
          return { connect() {} };
        }
        close() {
          return Promise.resolve();
        }
      },
    );
    const mic = { getTracks: () => [{ stop() {} }], getAudioTracks: () => [], getVideoTracks: () => [] };
    Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: async () => mic, getDisplayMedia: async () => { throw new Error("no tab"); } } });
    const calls = open(<MeetingPage />, {
      ...base(),
      "POST /api/meetings/i1/parts": () => json({ url: "https://storage.example.com/upload", headers: {} }, 201),
      "PUT https://storage.example.com/upload": () => new Response(null, { status: 200 }),
      "POST /api/meetings/i1/parts/1/finish": empty,
      "POST /api/meetings/i1/stop": empty,
    });
    await userEvent.click(await screen.findByRole("button", { name: "Start recording" }));
    await userEvent.click(await screen.findByRole("button", { name: "Stop" }));
    await userEvent.click(screen.getByRole("button", { name: "Stop" }));
    await waitFor(() => expect(calls.find((call) => call.route === "POST /api/meetings/i1/stop")?.body).toEqual({ seconds: 0 }));
    expect(await screen.findByText("The recording has stopped.")).toBeInTheDocument();
    Reflect.deleteProperty(navigator, "mediaDevices");
    vi.unstubAllGlobals();
  });

  test("a part the server refuses is said to be not sent", async () => {
    vi.stubGlobal("Audio", fakeAudio(300));
    URL.createObjectURL = vi.fn(() => "blob:upload");
    URL.revokeObjectURL = vi.fn();
    open(<MeetingPage />, { ...base(), "POST /api/meetings/i1/parts": () => json({ detail: "This part is too long." }, 422) });
    await screen.findByRole("heading", { name: "Weekly" });
    await userEvent.upload(screen.getByLabelText("Or upload an audio file of up to 5 minutes"), new File(["sound"], "talk.webm", { type: "audio/webm" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Part 1 was not sent. This part is too long.");
    vi.unstubAllGlobals();
  });
});

describe("the meeting page rules", () => {
  test("the owner renames the meeting and the title is saved", async () => {
    tab("settings");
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
    tab("sharing");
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
    tab("parts");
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

  test("a part that cannot be tried again says why", async () => {
    tab("parts");
    open(<MeetingPage />, {
      "GET /api/config": on,
      "GET /api/teams": () => json(crew),
      "GET /api/meetings/i1": () => json(meeting()),
      "POST /api/meetings/i1/parts/1/retry": () => json({ detail: "Try again later." }, 500),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Try part 1 again" }));
    expect(await screen.findByText("Try again later.")).toHaveAttribute("role", "alert");
  });

  test("the owner corrects the text of a heard part, and saves it", async () => {
    tab("parts");
    const done = { number: 1, state: "done" as const, text: "Hello", problem: null, audio_until: null };
    const calls = open(<MeetingPage />, {
      "GET /api/config": on,
      "GET /api/teams": () => json(crew),
      "GET /api/meetings/i1": () => json(meeting({ parts: [done] })),
      "POST /api/meetings/i1/parts/1/text": empty,
    });
    const text = await screen.findByRole("textbox", { name: "Text of part 1" });
    await userEvent.type(text, " there");
    await userEvent.click(screen.getByRole("button", { name: "Save the text" }));
    await waitFor(() => expect(calls.find((call) => call.route === "POST /api/meetings/i1/parts/1/text")?.body).toEqual({ text: "Hello there" }));
  });

  test("a viewer reads the text of a heard part and cannot change it", async () => {
    tab("parts");
    const done = { number: 1, state: "done" as const, text: "Hello", problem: null, audio_until: null };
    open(<MeetingPage />, {
      "GET /api/config": on,
      "GET /api/teams": () => json(crew),
      "GET /api/meetings/i1": () => json(meeting({ mine: false, parts: [done] })),
    });
    expect(await screen.findByText("Hello")).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Text of part 1" })).toBeNull();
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

describe("the new meeting panel and the parts", () => {
  test("the New meeting panel closes with its Close button", async () => {
    open(<MeetingsPage />, { "GET /api/config": on, "GET /api/meetings": () => json({ meetings: [summary], missing: [] }) });
    await startPanel();
    expect(await screen.findByRole("textbox")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("textbox")).toBeNull());
  });

  test("says when no audio has arrived yet", async () => {
    tab("parts");
    open(<MeetingPage />, { "GET /api/config": on, "GET /api/teams": () => json(crew), "GET /api/meetings/i1": () => json(meeting({ parts: [] })) });
    expect(await screen.findByText("No audio has arrived yet.")).toBeInTheDocument();
  });
});

