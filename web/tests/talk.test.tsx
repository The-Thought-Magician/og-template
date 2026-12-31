import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect, useRef, useState } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Talk } from "@/components/talk";
import { config, json, open } from "./server";

const TALK = "POST /api/talk";
const heard = { exact: "um, Friday, no, Monday.", tidy: "Monday.", note: null };
const SHOW = { "GET /api/config": () => json({ ...config, talk: true }) };

const released = vi.fn();
const media = { getTracks: () => [{ stop: released }] };
const microphone = vi.fn(async () => media);
let kind = "audio/webm;codecs=opus";
let meter = (samples: Uint8Array) => samples.fill(255);

class Recorder {
  state = "inactive";
  mimeType = kind;
  ondataavailable: (event: { data: Blob }) => void = () => {};
  onstop: () => void = () => {};
  start() {
    this.state = "recording";
  }
  // As in a browser, the data and the stop come a moment after the call.
  stop() {
    this.state = "inactive";
    setTimeout(() => {
      this.ondataavailable({ data: new Blob(["sound"]) });
      this.onstop();
    });
  }
}

class Context {
  closed = false;
  createAnalyser() {
    return { fftSize: 8, getByteTimeDomainData: (samples: Uint8Array) => meter(samples) };
  }
  createMediaStreamSource() {
    return { connect() {} };
  }
  close() {
    this.closed = true;
  }
}

beforeEach(() => {
  kind = "audio/webm;codecs=opus";
  meter = (samples) => samples.fill(255);
  released.mockClear();
  microphone.mockReset().mockResolvedValue(media);
  vi.stubGlobal("MediaRecorder", Recorder);
  vi.stubGlobal("AudioContext", Context);
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: microphone } });
});
afterEach(() => {
  Reflect.deleteProperty(navigator, "mediaDevices");
  vi.unstubAllGlobals();
});

const START = "Dear ";

// The cursor starts at the end of the text, as it does when the person has typed there.
function Form({ max }: { max?: number }) {
  const [text, setText] = useState(START);
  const field = useRef<HTMLTextAreaElement>(null);
  useEffect(() => field.current?.setSelectionRange(START.length, START.length), []);
  return (
    <>
      <textarea ref={field} aria-label="Note" maxLength={max} value={text} onChange={(event) => setText(event.target.value)} />
      <Talk />
    </>
  );
}

const box = () => screen.getByRole("textbox", { name: "Note" }) as HTMLTextAreaElement;
const talk = async () => userEvent.click(await screen.findByRole("button", { name: "Talk" }));
const stop = async () => userEvent.click(await screen.findByRole("button", { name: "Stop talking" }));
const posted = (calls: ReturnType<typeof open>) => calls.filter((call) => call.route === TALK);

test("there is no Talk button while talk is off", async () => {
  open(<Form />);
  await screen.findByRole("textbox", { name: "Note" });
  expect(screen.queryByRole("button", { name: "Talk" })).not.toBeInTheDocument();
});

test("records, puts the tidy words in at the cursor, and Undo takes them out", async () => {
  const calls = open(<Form />, { ...SHOW, [TALK]: () => json(heard) });
  await screen.findByRole("button", { name: "Talk" });
  await talk();
  await stop();
  await screen.findByRole("button", { name: "Undo" });
  expect(box().value).toBe("Dear Monday.");
  expect(posted(calls)).toHaveLength(1);
  expect(posted(calls)[0].headers).toEqual({ "content-type": "audio/webm" });
  expect(released).toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Undo" }));
  expect(box().value).toBe("Dear ");
  expect(screen.queryByRole("button", { name: "Undo" })).not.toBeInTheDocument();
});

test("Use my exact words puts back what was said, and Undo still takes it out", async () => {
  open(<Form />, { ...SHOW, [TALK]: () => json(heard) });
  await talk();
  await stop();
  await userEvent.click(await screen.findByRole("button", { name: "Use my exact words" }));
  expect(box().value).toBe("Dear um, Friday, no, Monday.");
  expect(screen.queryByRole("button", { name: "Use my exact words" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Undo" }));
  expect(box().value).toBe("Dear ");
});

test("a tidy that did not run says why, and the exact words are the ones put in", async () => {
  const note = "Tidying did not run. AI is not set up here.";
  open(<Form />, { ...SHOW, [TALK]: () => json({ ...heard, tidy: heard.exact, note }) });
  await talk();
  await stop();
  expect(await screen.findByText(note)).toBeInTheDocument();
  expect(box().value).toBe("Dear um, Friday, no, Monday.");
  expect(screen.queryByRole("button", { name: "Use my exact words" })).not.toBeInTheDocument();
});

test("text typed after Talk put words in stops Undo and the exact words from changing the box", async () => {
  open(<Form />, { ...SHOW, [TALK]: () => json(heard) });
  await talk();
  await stop();
  await screen.findByRole("button", { name: "Undo" });
  await userEvent.type(box(), "x");
  await userEvent.click(screen.getByRole("button", { name: "Undo" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The text changed after Talk put the words in.");
  expect(box().value).toBe("Dear Monday.x");
  await userEvent.click(screen.getByRole("button", { name: "Use my exact words" }));
  expect(box().value).toBe("Dear Monday.x");
});

test("words that would pass the box's length are not put in", async () => {
  open(<Form max={8} />, { ...SHOW, [TALK]: () => json(heard) });
  await talk();
  await stop();
  expect(await screen.findByRole("alert")).toHaveTextContent("Those words are too long for this box.");
  expect(box().value).toBe("Dear ");
});

test("Talk with no box before it says so", async () => {
  open(<Talk />, { ...SHOW, [TALK]: () => json(heard) });
  await talk();
  await stop();
  expect(await screen.findByRole("alert")).toHaveTextContent("Talk has no box to put the words in.");
});

test("a server answer that is an error is shown as its sentence", async () => {
  open(<Form />, { ...SHOW, [TALK]: () => json({ detail: "No words were heard. Try again." }, 422) });
  await talk();
  await stop();
  expect(await screen.findByRole("alert")).toHaveTextContent("No words were heard. Try again.");
  expect(box().value).toBe("Dear ");
});

test("a server failure that is not a sentence shows the usual sentence", async () => {
  open(<Form />, { ...SHOW, [TALK]: () => new Response("", { status: 500 }) });
  await talk();
  await stop();
  expect(await screen.findByRole("alert")).toHaveTextContent("The server sent an answer the app could not read.");
});

test("a microphone the browser refuses, and one that is missing, each say why", async () => {
  microphone.mockRejectedValueOnce(Object.assign(new Error("refused"), { name: "NotAllowedError" }));
  open(<Form />, SHOW);
  await talk();
  expect(await screen.findByRole("alert")).toHaveTextContent("The browser blocked the microphone.");
  microphone.mockRejectedValueOnce(Object.assign(new Error("none"), { name: "NotFoundError" }));
  await talk();
  expect(await screen.findByText("No microphone was found.")).toBeInTheDocument();
  microphone.mockRejectedValueOnce(new Error("other"));
  await talk();
  expect(await screen.findByText("The microphone could not be started.")).toBeInTheDocument();
});

test("a browser that cannot record says what it needs", async () => {
  vi.stubGlobal("MediaRecorder", undefined);
  open(<Form />, SHOW);
  await talk();
  expect(await screen.findByRole("alert")).toHaveTextContent("This browser cannot record here.");
});

test("a browser without a microphone API says the same", async () => {
  Reflect.deleteProperty(navigator, "mediaDevices");
  open(<Form />, SHOW);
  await talk();
  expect(await screen.findByRole("alert")).toHaveTextContent("This browser cannot record here.");
});

test("a press while the microphone is being asked for does nothing", async () => {
  microphone.mockReturnValueOnce(new Promise<typeof media>(() => {}));
  open(<Form />, SHOW);
  await talk();
  await screen.findByRole("button", { name: "Talk" });
  await talk();
  expect(microphone).toHaveBeenCalledTimes(1);
});

test("Escape finishes the recording", async () => {
  const calls = open(<Form />, { ...SHOW, [TALK]: () => json(heard) });
  await talk();
  await screen.findByRole("button", { name: "Stop talking" });
  await userEvent.keyboard("{Escape}");
  await screen.findByRole("button", { name: "Undo" });
  expect(posted(calls)).toHaveLength(1);
});

test("a key other than Escape does not finish the recording", async () => {
  const calls = open(<Form />, { ...SHOW, [TALK]: () => json(heard) });
  await talk();
  await screen.findByRole("button", { name: "Stop talking" });
  await userEvent.keyboard("a");
  expect(screen.getByRole("button", { name: "Stop talking" })).toBeInTheDocument();
  expect(posted(calls)).toHaveLength(0);
  await stop();
  await screen.findByRole("button", { name: "Undo" });
});

test("the level shows while recording, and the time of the recording", async () => {
  open(<Form />, { ...SHOW, [TALK]: () => json(heard) });
  await talk();
  await screen.findByText("0:00 of 2:00");
  await waitFor(() => expect(document.querySelector("span[style]")).toHaveStyle({ width: "100%" }));
  await stop();
  await screen.findByRole("button", { name: "Undo" });
});

test("a recording with no type named takes the page's default type", async () => {
  kind = "";
  const calls = open(<Form />, { ...SHOW, [TALK]: () => json(heard) });
  await talk();
  await stop();
  await screen.findByRole("button", { name: "Undo" });
  expect(posted(calls)[0].headers).toEqual({ "content-type": "audio/webm" });
});

test("leaving the page while recording sends nothing", async () => {
  const calls = open(<Form />, { ...SHOW, [TALK]: () => json(heard) });
  await talk();
  await screen.findByRole("button", { name: "Stop talking" });
  cleanup();
  await waitFor(() => expect(released).toHaveBeenCalled());
  expect(posted(calls)).toHaveLength(0);
});

test("leaving the page as a recording ends, before the browser hands it over, sends nothing", async () => {
  const calls = open(<Form />, { ...SHOW, [TALK]: () => json(heard) });
  await talk();
  await screen.findByRole("button", { name: "Stop talking" });
  fireEvent.click(screen.getByRole("button", { name: "Stop talking" }));
  cleanup();
  await waitFor(() => expect(released).toHaveBeenCalled());
  expect(posted(calls)).toHaveLength(0);
});

test("a page with Talk and nothing recorded leaves quietly", () => {
  open(<Form />, SHOW);
  cleanup();
  expect(released).not.toHaveBeenCalled();
});
