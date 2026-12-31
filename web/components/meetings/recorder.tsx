"use client";

import { useEffect, useRef, useState } from "react";
import { Ask } from "@/components/ask";
import type { Outbox } from "@/lib/meeting-upload";
import { clock, PART_SECONDS, recordingFormat } from "@/lib/meetings";

type Format = { recorder: string; upload: string };

const TAB_SOUND_OFF = "Only the microphone is heard. The sound of the call is not recorded.";
const NO_MIC = "The microphone is not allowed. Allow it and try again.";
const NO_RECORDER = "This browser cannot record sound here.";

/**
 * Records the microphone and, where the browser gives it, the sound of a tab, mixed into one track.
 * Each part is a complete file of PART_SECONDS, so the recorder is started again for each part.
 * A part goes to the outbox when it ends, and the stop goes back to the page with the length.
 */
export function Recorder({
  outbox,
  nextNumber,
  onStopped,
}: {
  outbox: Outbox;
  /** The number of the next part, which the page keeps for files too. */
  nextNumber: () => number;
  onStopped: (seconds: number) => void;
}) {
  const [phase, setPhase] = useState<"idle" | "recording" | "stopping">("idle");
  const [paused, setPaused] = useState(false);
  const [seconds, setSeconds] = useState(0);
  const [notice, setNotice] = useState("");
  const [problem, setProblem] = useState("");
  const streams = useRef<MediaStream[]>([]);
  const context = useRef<AudioContext | null>(null);
  const mixed = useRef<MediaStreamAudioDestinationNode | null>(null);
  const format = useRef<Format | null>(null);
  const recorder = useRef<MediaRecorder | null>(null);
  const chunks = useRef<Blob[]>([]);
  const inPart = useRef(0);
  const total = useRef(0);
  const pausedNow = useRef(false);
  const stopping = useRef(false);
  // Set while a recording runs, so leaving the page ends only a recording that is still running.
  const live = useRef(false);
  const timer = useRef<ReturnType<typeof setInterval> | undefined>(undefined);
  const onStop = useRef(onStopped);
  useEffect(() => {
    onStop.current = onStopped;
  });

  // Leaving while recording asks first, so no sound is lost.
  useEffect(() => {
    if (phase === "idle") return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [phase]);

  // Leaving the page ends the recording, so its last part is still sent and the stop is saved.
  const leave = useRef<(() => void) | undefined>(undefined);
  useEffect(() => {
    leave.current = () => {
      if (!live.current) return;
      stopping.current = true;
      if (recorder.current && recorder.current.state !== "inactive") recorder.current.stop();
      else end();
    };
  });
  useEffect(() => () => leave.current?.(), []);

  function startPart() {
    const destination = mixed.current!;
    const chosen = format.current!;
    const made = new MediaRecorder(destination.stream, { mimeType: chosen.recorder });
    const number = nextNumber();
    chunks.current = [];
    made.ondataavailable = (event) => {
      chunks.current.push(event.data);
    };
    made.onstop = () => {
      outbox.add(number, new Blob(chunks.current, { type: chosen.upload }));
      if (stopping.current) {
        end();
      } else {
        startPart();
      }
    };
    made.start();
    recorder.current = made;
    inPart.current = 0;
  }

  async function start() {
    setProblem("");
    if (!navigator.mediaDevices || typeof MediaRecorder === "undefined") {
      setProblem(NO_RECORDER);
      return;
    }
    let mic: MediaStream;
    try {
      mic = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      setProblem(NO_MIC);
      return;
    }
    const chosen = recordingFormat((type) => MediaRecorder.isTypeSupported(type));
    if (!chosen) {
      mic.getTracks().forEach((track) => track.stop());
      setProblem(NO_RECORDER);
      return;
    }
    let tab: MediaStream | null = null;
    try {
      // Tab sound is asked with video, which browsers need; the video is not kept.
      tab = await navigator.mediaDevices.getDisplayMedia({ audio: true, video: true });
    } catch {
      tab = null;
    }
    const heard = tab && tab.getAudioTracks().length > 0 ? tab : null;
    tab?.getVideoTracks().forEach((track) => track.stop());
    const audio = new AudioContext();
    const destination = audio.createMediaStreamDestination();
    audio.createMediaStreamSource(mic).connect(destination);
    if (heard) audio.createMediaStreamSource(heard).connect(destination);
    streams.current = heard ? [mic, heard] : [mic];
    context.current = audio;
    mixed.current = destination;
    format.current = chosen;
    total.current = 0;
    pausedNow.current = false;
    stopping.current = false;
    setNotice(heard ? "" : TAB_SOUND_OFF);
    setPaused(false);
    setSeconds(0);
    startPart();
    live.current = true;
    setPhase("recording");
    timer.current = setInterval(tick, 1000);
  }

  function tick() {
    if (pausedNow.current) return;
    total.current += 1;
    inPart.current += 1;
    setSeconds(total.current);
    if (inPart.current >= PART_SECONDS && recorder.current?.state === "recording") {
      recorder.current.stop();
    }
  }

  function pause() {
    const now = !pausedNow.current;
    pausedNow.current = now;
    if (now) recorder.current?.pause();
    else recorder.current?.resume();
    setPaused(now);
  }

  /** Ends the recording: the last part is already sent to the outbox, so the stop goes back. */
  function stop() {
    stopping.current = true;
    if (recorder.current?.state !== "inactive") recorder.current?.stop();
    else end();
  }

  // A stop can be reached twice when the page is left as the last part is handed over: it is saved once.
  function end() {
    if (!live.current) return;
    live.current = false;
    const seconds = total.current;
    finish();
    setPhase("idle");
    setPaused(false);
    onStop.current(seconds);
  }

  function finish() {
    clearInterval(timer.current);
    streams.current.forEach((stream) => stream.getTracks().forEach((track) => track.stop()));
    streams.current = [];
    void context.current?.close();
    context.current = null;
  }

  if (phase === "idle")
    return (
      <div className="flex flex-col gap-3">
        <p>Tell the others that you are recording.</p>
        <div>
          <button type="button" className="button" onClick={() => void start()}>
            Start recording
          </button>
        </div>
        {problem && (
          <p role="alert" className="fail">
            {problem}
          </p>
        )}
      </div>
    );
  return (
    <div className="flex flex-col gap-3">
      <p role="status" className="flex items-center gap-2 font-medium">
        <span aria-hidden className="inline-block size-3 rounded-full bg-red-700" />
        Recording {clock(seconds)}
        {paused ? ", paused" : ""}
      </p>
      {notice && <p>{notice}</p>}
      <div className="flex flex-wrap gap-3">
        <button type="button" className="button-quiet" onClick={pause} disabled={phase === "stopping"}>
          {paused ? "Resume" : "Pause"}
        </button>
        <Ask
          label="Stop"
          question="Stop the recording? The meeting cannot be recorded again after this."
          yes="Stop"
          no="Keep recording"
          disabled={phase === "stopping"}
          onYes={() => {
            setPhase("stopping");
            stop();
          }}
        />
      </div>
    </div>
  );
}
