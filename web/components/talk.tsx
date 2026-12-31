"use client";

import { useEffect, useRef, useState } from "react";
import { useSession } from "@/components/session";
import { listen, type Mic, REFUSED } from "@/components/talk-mic";
import { api, type Talked } from "@/lib/api";
import { clock, cursorOf, LIMIT_SECONDS, splice } from "@/lib/talk";

type Box = HTMLInputElement | HTMLTextAreaElement;
type State = "ready" | "asking" | "recording" | "sending";
/** What Talk put in a box, so that Undo and "Use my exact words" can change only that. */
type Put = {
  box: Box;
  before: string;
  start: number;
  end: number;
  exact: string;
  tidy: string;
  after: string;
  note: string | null;
  chosen: "tidy" | "exact";
};

const NO_RECORDER = "This browser cannot record here. It needs a secure address, such as https or localhost.";
const FAILED_START = "The microphone could not be started.";
const NO_BOX = "Talk has no box to put the words in.";
const TOO_LONG = "Those words are too long for this box. Type them in shorter parts.";
const CHANGED = "The text changed after Talk put the words in. Remove them by hand.";
const STATUS: Record<State, string> = {
  ready: "",
  asking: "Waiting for the microphone.",
  recording: "Recording. Press Stop or Escape to finish.",
  sending: "Turning your words into text.",
};

/** Talks into the text box just before it. Hidden until the server says talk is on. */
export function Talk() {
  return useSession().config.talk ? <Speak /> : null;
}

/** The text box directly before the anchor, if it is one. */
export function fieldOf(anchor: HTMLElement | null): Box | null {
  const box = anchor?.previousElementSibling;
  return box instanceof HTMLInputElement || box instanceof HTMLTextAreaElement ? box : null;
}

/**
 * Sets the value the way the page's own typing does, so that React sees the change, then puts the
 * cursor at `cursor`.
 */
export function write(box: Box, value: string, cursor: number) {
  const own = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(box), "value") as PropertyDescriptor;
  (own.set as (value: string) => void).call(box, value);
  box.dispatchEvent(new Event("input", { bubbles: true }));
  box.setSelectionRange(cursor, cursor);
}

function Speak() {
  const { fail } = useSession();
  const anchor = useRef<HTMLDivElement>(null);
  const mic = useRef<Mic | null>(null);
  const [state, setState] = useState<State>("ready");
  const [now, setNow] = useState({ level: 0, seconds: 0 });
  const [error, setError] = useState("");
  const [put, setPut] = useState<Put | null>(null);

  useEffect(() => () => mic.current?.discard(), []);

  useEffect(() => {
    if (state !== "recording") return;
    function escape(event: KeyboardEvent) {
      if (event.key === "Escape") mic.current?.stop();
    }
    window.addEventListener("keydown", escape);
    return () => window.removeEventListener("keydown", escape);
  }, [state]);

  function press() {
    if (state === "recording") mic.current?.stop();
    else if (state === "ready") void start();
  }

  async function start() {
    setError("");
    setPut(null);
    if (!navigator.mediaDevices || !window.MediaRecorder) {
      setError(NO_RECORDER);
      return;
    }
    setState("asking");
    try {
      mic.current = await listen(
        (level, seconds) => setNow({ level, seconds }),
        (audio) => {
          mic.current = null;
          void send(audio);
        },
      );
      setState("recording");
    } catch (failed) {
      setState("ready");
      setError(REFUSED[(failed as Error).name] ?? FAILED_START);
    }
  }

  async function send(audio: Blob) {
    setState("sending");
    try {
      insert(await api<Talked>("POST", "/api/talk", audio));
    } catch (failed) {
      setError(fail(failed));
    }
    setState("ready");
  }

  function insert(heard: Talked) {
    const box = fieldOf(anchor.current);
    if (!box) {
      setError(NO_BOX);
      return;
    }
    const before = box.value;
    const { start, end } = cursorOf(box);
    const next = splice(before, start, end, heard.tidy);
    if (box.maxLength >= 0 && next.value.length > box.maxLength) {
      setError(TOO_LONG);
      return;
    }
    write(box, next.value, next.cursor);
    setPut({
      box,
      before,
      start,
      end,
      exact: heard.exact,
      tidy: heard.tidy,
      after: next.value,
      note: heard.note,
      chosen: "tidy",
    });
  }

  function keepExact(current: Put) {
    if (current.box.value !== current.after) return setError(CHANGED);
    const next = splice(current.before, current.start, current.end, current.exact);
    write(current.box, next.value, next.cursor);
    setPut({ ...current, after: next.value, chosen: "exact" });
  }

  function undo(current: Put) {
    if (current.box.value !== current.after) return setError(CHANGED);
    write(current.box, current.before, current.start);
    setPut(null);
  }

  return (
    <div ref={anchor} className="mt-2 flex flex-wrap items-center gap-2">
      <button
        type="button"
        className="button-quiet aria-disabled:opacity-50"
        aria-disabled={state === "asking" || state === "sending"}
        onClick={press}
      >
        {state === "recording" ? "Stop talking" : "Talk"}
      </button>
      {state === "recording" && (
        <span aria-hidden="true" className="flex items-center gap-2 tabular-nums">
          <span className="block h-2 w-16 overflow-hidden rounded bg-current/20">
            <span className="block h-2 rounded bg-current" style={{ width: `${Math.round(now.level * 100)}%` }} />
          </span>
          {clock(now.seconds)} of {clock(LIMIT_SECONDS)}
        </span>
      )}
      {put && put.chosen === "tidy" && put.tidy !== put.exact && (
        <button type="button" className="button-quiet" onClick={() => keepExact(put)}>
          Use my exact words
        </button>
      )}
      {put && (
        <button type="button" className="button-quiet" onClick={() => undo(put)}>
          Undo
        </button>
      )}
      <p role="status" className="w-full">
        {put ? (put.note ?? "Put in. Undo takes it out.") : STATUS[state]}
      </p>
      {error && (
        <p role="alert" className="fail w-full">
          {error}
        </p>
      )}
    </div>
  );
}
