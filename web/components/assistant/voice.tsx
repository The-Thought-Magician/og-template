"use client";

import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { useSession } from "../session";

const REFUSED: Record<string, string> = {
  NotAllowedError: "The browser blocked the microphone. Allow it for this site, then try again.",
  NotFoundError: "No microphone was found.",
};

const clock = (seconds: number) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;

/** Records one note, has it turned into text, and hands the text on. */
export function VoiceNote({ limit, disabled, onHeard }: { limit: number; disabled: boolean; onHeard: (text: string) => void }) {
  const { fail } = useSession();
  const [state, setState] = useState<"ready" | "asking" | "recording" | "sending">("ready");
  const [elapsed, setElapsed] = useState(0);
  const [error, setError] = useState("");
  const start = useRef<HTMLButtonElement>(null);
  const stop = useRef<HTMLButtonElement>(null);
  // One per press of Record, so that a late permission answer knows it was cancelled.
  const take = useRef<{ recorder?: MediaRecorder; wanted: boolean }>(null);
  const moved = useRef(false);
  // The answer arrives renders later, so the newest callback is used.
  const heard = useRef(onHeard);

  useEffect(() => {
    heard.current = onHeard;
  });

  function end(wanted: boolean) {
    const current = take.current!;
    current.wanted = wanted;
    if (current.recorder) current.recorder.stop();
    else setState("ready");
  }

  useEffect(
    () => () => {
      const current = take.current;
      if (!current) return;
      current.wanted = false;
      if (current.recorder?.state === "recording") current.recorder.stop();
    },
    [],
  );

  // Keeps the keyboard where it was when one button replaces another.
  useEffect(() => {
    if (state === "recording") stop.current?.focus();
    else if (state === "ready" && moved.current) start.current?.focus();
    moved.current ||= state !== "ready";
  }, [state]);

  useEffect(() => {
    if (state !== "recording") return;
    const began = Date.now();
    const timer = setInterval(() => {
      const passed = Math.floor((Date.now() - began) / 1000);
      setElapsed(passed);
      if (passed >= limit) end(true);
    }, 250);
    return () => clearInterval(timer);
  }, [state, limit]);

  async function send(audio: Blob) {
    setState("sending");
    try {
      const { text } = await api<{ text: string }>("POST", "/api/assistant/voice", audio);
      // Read only now: written on one line, the old callback would be taken before the wait.
      heard.current(text);
    } catch (error) {
      setError(fail(error));
    }
    setState("ready");
  }

  async function record() {
    if (disabled || state !== "ready") return;
    setError("");
    if (!navigator.mediaDevices || !window.MediaRecorder) {
      setError("This browser cannot record here. It needs a secure address, such as https or localhost.");
      return;
    }
    const current: NonNullable<typeof take.current> = { wanted: true };
    take.current = current;
    setState("asking");
    let stream: MediaStream | undefined;
    const release = () => stream?.getTracks().forEach((track) => track.stop());
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (!current.wanted) return release();
      const recorder = new MediaRecorder(stream, { audioBitsPerSecond: 32_000 });
      const chunks: Blob[] = [];
      recorder.ondataavailable = (event) => chunks.push(event.data);
      recorder.onstop = () => {
        release();
        if (current.wanted) send(new Blob(chunks, { type: recorder.mimeType || "audio/webm" }));
        else setState("ready");
      };
      recorder.start();
      current.recorder = recorder;
      setElapsed(0);
      setState("recording");
    } catch (error) {
      release();
      setState("ready");
      setError(REFUSED[(error as Error).name] ?? "The microphone could not be started.");
    }
  }

  const busy = state === "asking" || state === "recording";
  return (
    <div className="mt-3">
      <div className="flex flex-wrap items-center gap-3">
        {!busy && (
          // aria-disabled, not disabled, so that the focus can come back to it.
          <button ref={start} type="button" className="button-quiet aria-disabled:opacity-50" aria-disabled={disabled || state !== "ready"} onClick={record}>
            Record a voice note
          </button>
        )}
        {state === "recording" && (
          <button ref={stop} type="button" className="button" onClick={() => end(true)}>
            Stop and send
          </button>
        )}
        {busy && (
          <button type="button" className="button-quiet" onClick={() => end(false)}>
            Cancel
          </button>
        )}
        {state === "recording" && (
          <span aria-hidden="true" className="tabular-nums">
            <span className="mr-2 inline-block size-3 rounded-full bg-current" />
            {clock(elapsed)} of {clock(limit)}
          </span>
        )}
      </div>
      <p role="status" className="mt-2">
        {{ ready: "", asking: "Waiting for the microphone.", recording: "Recording.", sending: "Reading your voice note." }[state]}
      </p>
      {error && (
        <p role="alert" className="mt-2">
          {error}
        </p>
      )}
    </div>
  );
}
