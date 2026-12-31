import type { MeetingPartState } from "@/lib/api";

/** The longest audio file that can be uploaded instead of recorded. */
export const UPLOAD_SECONDS = 300;

/** A part of a recording is this long, so each is a complete file of its own. */
export const PART_SECONDS = 240;
/** The most a part may be, as the API takes it. */
export const MAX_PART_BYTES = 20_000_000;
/** Sound types the API takes, by their type. */
const SOUND_TYPES = ["audio/ogg", "audio/webm", "audio/mp4", "audio/mpeg", "audio/wav"];

/** The time as 4:05, or 1:04:05 past an hour. */
export function clock(seconds: number): string {
  const whole = Math.max(0, Math.floor(seconds));
  const hours = Math.floor(whole / 3600);
  const minutes = Math.floor((whole % 3600) / 60);
  const rest = String(whole % 60).padStart(2, "0");
  return hours > 0 ? `${hours}:${String(minutes).padStart(2, "0")}:${rest}` : `${minutes}:${rest}`;
}

/** The words for each state of a part. A state the page does not know is shown as it is. */
export function partWords(state: MeetingPartState): string {
  const words: Record<MeetingPartState, string> = {
    uploading: "Sending",
    uploaded: "Waiting to be heard",
    transcribing: "Being heard",
    done: "Heard",
    failed: "Not heard",
  };
  return words[state];
}

export function notesWords(state: "none" | "writing" | "ready" | "failed"): string {
  const words = {
    none: "Notes not written yet",
    writing: "Writing the notes",
    ready: "Notes ready",
    failed: "Notes not written",
  };
  return words[state];
}

/** Which of the settings a meeting needs are missing, in words. Empty when all are set. */
export function missingWords(names: string[]): string {
  return names.length === 0 ? "" : `Meetings need these settings first: ${names.join(", ")}.`;
}

/** The length of a sound file, as the browser reads it from the file's metadata. */
export function lengthOf(file: Blob): Promise<number> {
  return new Promise((resolve, reject) => {
    const address = URL.createObjectURL(file);
    const audio = new Audio();
    audio.preload = "metadata";
    audio.onloadedmetadata = () => {
      URL.revokeObjectURL(address);
      resolve(audio.duration);
    };
    audio.onerror = () => {
      URL.revokeObjectURL(address);
      reject(new Error("unreadable"));
    };
    audio.src = address;
  });
}

/** A file longer than 5 minutes is refused, with a sentence. */
export function lengthProblem(seconds: number): string | null {
  return seconds > UPLOAD_SECONDS ? "That file is longer than 5 minutes. Cut it, or upload a shorter one." : null;
}

/** A sound file the API takes: one of its types and no bigger than a part may be. */
export function soundProblem(file: { type: string; size: number }): string | null {
  if (!SOUND_TYPES.includes(file.type)) return "Use a sound file: ogg, webm, mp4, mpeg or wav.";
  if (file.size > MAX_PART_BYTES) return "That file is too big. A part is 20 MB at most.";
  return null;
}

/** The day the audio is deleted, or a sentence that it is gone. */
export function audioWords(until: string | null): string {
  if (until === null) return "The audio has been deleted.";
  return `The audio is kept until ${new Date(until).toLocaleDateString()}.`;
}

/** How a browser records and how the part is sent: the recorder's type with its codec, and the
 * plain type the API takes. Null when the browser records in none of them. */
export function recordingFormat(supports: (type: string) => boolean): { recorder: string; upload: string } | null {
  const candidates = [
    { recorder: "audio/webm;codecs=opus", upload: "audio/webm" },
    { recorder: "audio/webm", upload: "audio/webm" },
    { recorder: "audio/ogg;codecs=opus", upload: "audio/ogg" },
    { recorder: "audio/mp4", upload: "audio/mp4" },
  ];
  return candidates.find((format) => supports(format.recorder)) ?? null;
}
