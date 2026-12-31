import { bareType, LIMIT_SECONDS, loudness } from "@/lib/talk";

export const REFUSED: Record<string, string> = {
  NotAllowedError: "The browser blocked the microphone. Allow it for this site, then try again.",
  NotFoundError: "No microphone was found.",
};

/** A recording in progress. `discard` ends it without a recording to send. */
export type Mic = { stop: () => void; discard: () => void };

/**
 * Starts the microphone and records until `stop`, or the limit. `onTick` runs ten times a second
 * with how loud it is and how many seconds have passed. `onAudio` gets the recording once it ends.
 */
export async function listen(
  onTick: (level: number, seconds: number) => void,
  onAudio: (audio: Blob) => void,
): Promise<Mic> {
  const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  const recorder = new MediaRecorder(stream, { audioBitsPerSecond: 32_000 });
  const chunks: Blob[] = [];
  const context = new AudioContext();
  const meter = context.createAnalyser();
  context.createMediaStreamSource(stream).connect(meter);
  const samples = new Uint8Array(meter.fftSize);
  const began = Date.now();
  let keep = true;
  // A browser ends a recording a moment after stop, so it may already be inactive when asked again.
  function stop() {
    if (recorder.state === "recording") recorder.stop();
  }
  const timer = setInterval(() => {
    meter.getByteTimeDomainData(samples);
    onTick(loudness(samples), Math.floor((Date.now() - began) / 1000));
  }, 100);
  const limit = setTimeout(stop, LIMIT_SECONDS * 1000);
  recorder.ondataavailable = (event) => chunks.push(event.data);
  recorder.onstop = () => {
    clearInterval(timer);
    clearTimeout(limit);
    stream.getTracks().forEach((track) => track.stop());
    void context.close();
    if (keep) onAudio(new Blob(chunks, { type: bareType(recorder.mimeType || "audio/webm") }));
  };
  recorder.start();
  return {
    stop,
    discard() {
      keep = false;
      stop();
    },
  };
}
