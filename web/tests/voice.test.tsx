import { act, cleanup, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import Assistant from "@/app/assistant/page";
import { json, open, stream, user } from "./server";

const overview = {
  stopped: false,
  voice_seconds: 300,
  telegram: { configured: false, linked: false },
  budget: { spent_usd: "0", limit_usd: "1", timezone: "Asia/Kolkata" },
  messages: [],
  approvals: [],
  activity: [],
  reminders: [],
  events: [],
  notes: [],
  notices: [],
};
const VOICE = "POST /api/assistant/voice";
const SAY = "POST /api/assistant/messages";
const answered = () => stream("event: text\ndata: {\"text\": \"I will.\"}\n\nevent: done\ndata: {}\n\n");
const heard = () => json({ text: "Call the bank." });

const released = vi.fn();
const media = { getTracks: () => [{ stop: released }] };
const microphone = vi.fn(async () => media);
let kind = "audio/webm;codecs=opus";

class Recorder {
  state = "inactive";
  mimeType = kind;
  ondataavailable: (event: { data: Blob }) => void = () => {};
  onstop: () => void = () => {};
  start() {
    this.state = "recording";
  }
  stop() {
    this.state = "inactive";
    this.ondataavailable({ data: new Blob(["sound"]) });
    this.onstop();
  }
}

beforeEach(() => {
  kind = "audio/webm;codecs=opus";
  released.mockClear();
  microphone.mockReset().mockResolvedValue(media);
  vi.stubGlobal("MediaRecorder", Recorder);
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: microphone } });
});
afterEach(() => Reflect.deleteProperty(navigator, "mediaDevices"));

function show(routes: Parameters<typeof open>[1] = {}, data: object = overview) {
  return open(<Assistant />, {
    "GET /api/auth/me": () => json({ ...user, assistant: true }),
    "GET /api/assistant": () => json(data),
    "GET /api/assistant/google": () => json({ ready: false, grants: [] }),
    [VOICE]: heard,
    [SAY]: answered,
    ...routes,
  });
}

const button = (name: string) => screen.findByRole("button", { name });
const press = async (name: string) => userEvent.click(await button(name));
const sent = (calls: ReturnType<typeof show>, route: string) => calls.filter((call) => call.route === route);

test("there is no button while voice is off", async () => {
  show({}, { ...overview, voice_seconds: null });
  await button("Send");
  expect(screen.queryByRole("button", { name: "Record a voice note" })).not.toBeInTheDocument();
});

test("records by keyboard, stops and sends what it heard as a typed message", async () => {
  const calls = show();
  (await button("Record a voice note")).focus();
  await userEvent.keyboard("{Enter}");
  expect(await screen.findByText("Recording.")).toBeInTheDocument();
  expect(await button("Stop and send")).toHaveFocus();
  await userEvent.keyboard("{Enter}");
  await waitFor(() => expect(sent(calls, SAY)).toHaveLength(1));
  expect(sent(calls, SAY)[0].body).toEqual({ content: "Call the bank." });
  const [upload] = sent(calls, VOICE);
  expect(upload.body).toBeInstanceOf(Blob);
  expect(upload.headers).toEqual({ "content-type": "audio/webm;codecs=opus" });
  expect(released).toHaveBeenCalled();
  expect(await button("Record a voice note")).toHaveFocus();
});

test("cancel sends nothing and releases the microphone", async () => {
  const calls = show();
  await press("Record a voice note");
  await press("Cancel");
  expect(released).toHaveBeenCalled();
  expect(sent(calls, VOICE)).toHaveLength(0);
  expect(await button("Record a voice note")).toHaveFocus();
});

test("cancel while the browser still asks does not record", async () => {
  let allow: (value: typeof media) => void = () => {};
  microphone.mockReturnValue(new Promise((resolve) => (allow = resolve)));
  show();
  await press("Record a voice note");
  await press("Cancel");
  await act(async () => allow(media));
  expect(released).toHaveBeenCalled();
  expect(screen.queryByText("Recording.")).not.toBeInTheDocument();
});

test("stops by itself at the longest note", async () => {
  const calls = show({}, { ...overview, voice_seconds: 1 });
  await press("Record a voice note");
  await waitFor(() => expect(sent(calls, VOICE)).toHaveLength(1), { timeout: 3000 });
});

test.each([
  ["NotAllowedError", "The browser blocked the microphone. Allow it for this site, then try again."],
  ["NotFoundError", "No microphone was found."],
  ["AbortError", "The microphone could not be started."],
])("says plainly why the microphone did not start: %s", async (name, sentence) => {
  microphone.mockRejectedValue(Object.assign(new Error(), { name }));
  show();
  await press("Record a voice note");
  expect(await screen.findByRole("alert")).toHaveTextContent(sentence);
  expect(await button("Record a voice note")).toBeInTheDocument();
});

test("says when this browser cannot record", async () => {
  Reflect.deleteProperty(navigator, "mediaDevices");
  show();
  await press("Record a voice note");
  expect(await screen.findByRole("alert")).toHaveTextContent("This browser cannot record here.");
});

test("shows why a note could not be used", async () => {
  kind = "";
  const calls = show({ [VOICE]: () => json({ detail: "I heard no words in that voice note." }, 422) });
  await press("Record a voice note");
  await press("Stop and send");
  expect(await screen.findByRole("alert")).toHaveTextContent("I heard no words in that voice note.");
  expect(sent(calls, VOICE)[0].headers).toEqual({ "content-type": "audio/webm" });
  expect(sent(calls, SAY)).toHaveLength(0);
});

test("a note that arrives during another answer waits in the box", async () => {
  let arrive = () => {};
  const calls = show({
    [VOICE]: () => new Promise((resolve) => (arrive = () => resolve(heard()))),
    [SAY]: () => new Promise(() => {}),
  });
  await press("Record a voice note");
  await press("Stop and send");
  const box = screen.getByRole("textbox", { name: "Your message" });
  await userEvent.type(box, "Hello{Enter}");
  await act(async () => arrive());
  await waitFor(() => expect(box).toHaveValue("Call the bank."));
  expect(sent(calls, SAY)).toHaveLength(1);
  expect(within(screen.getByRole("log")).getByText("Hello")).toBeInTheDocument();
});

test("a second recording does not start while a note is being read", async () => {
  show({ [VOICE]: () => new Promise(() => {}) });
  await press("Record a voice note");
  await press("Stop and send");
  expect(await screen.findByText("Reading your voice note.")).toBeInTheDocument();
  await press("Record a voice note");
  expect(microphone).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("Recording.")).not.toBeInTheDocument();
});

test("leaving the page while recording releases the microphone and sends nothing", async () => {
  const calls = show();
  await press("Record a voice note");
  act(() => cleanup());
  expect(released).toHaveBeenCalled();
  expect(sent(calls, VOICE)).toHaveLength(0);
});
