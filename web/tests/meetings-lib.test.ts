import { afterEach, describe, expect, test, vi } from "vitest";
import { audioWords, clock, lengthOf, lengthProblem, missingWords, notesWords, partWords, recordingFormat, soundProblem } from "@/lib/meetings";

describe("meeting words and rules", () => {
  test("the clock shows minutes, then hours past an hour, and never a negative time", () => {
    expect(clock(0)).toBe("0:00");
    expect(clock(65.9)).toBe("1:05");
    expect(clock(3725)).toBe("1:02:05");
    expect(clock(-4)).toBe("0:00");
  });

  test("each part and notes state has its words", () => {
    expect(partWords("uploading")).toBe("Sending");
    expect(partWords("uploaded")).toBe("Waiting to be heard");
    expect(partWords("transcribing")).toBe("Being heard");
    expect(partWords("done")).toBe("Heard");
    expect(partWords("failed")).toBe("Not heard");
    expect(notesWords("none")).toBe("Notes not written yet");
    expect(notesWords("writing")).toBe("Writing the notes");
    expect(notesWords("ready")).toBe("Notes ready");
    expect(notesWords("failed")).toBe("Notes not written");
  });

  test("the missing settings are named in one sentence, or not at all", () => {
    expect(missingWords([])).toBe("");
    expect(missingWords(["STORAGE_PROVIDER", "QUEUE_PROVIDER"])).toBe("Meetings need these settings first: STORAGE_PROVIDER, QUEUE_PROVIDER.");
  });

  test("a file is a sound the API takes and no bigger than a part", () => {
    expect(soundProblem({ type: "image/png", size: 10 })).toBe("Use a sound file: ogg, webm, mp4, mpeg or wav.");
    expect(soundProblem({ type: "audio/mpeg", size: 20_000_001 })).toBe("That file is too big. A part is 20 MB at most.");
    expect(soundProblem({ type: "audio/mpeg", size: 20_000_000 })).toBeNull();
  });

  test("the audio is kept until a day, or is said to be gone", () => {
    expect(audioWords(null)).toBe("The audio has been deleted.");
    expect(audioWords("2027-01-30T00:00:00Z")).toBe(`The audio is kept until ${new Date("2027-01-30T00:00:00Z").toLocaleDateString()}.`);
  });

  test("the recorder uses the first type the browser records in, and the upload its plain type", () => {
    expect(recordingFormat(() => true)).toEqual({ recorder: "audio/webm;codecs=opus", upload: "audio/webm" });
    expect(recordingFormat((type) => type === "audio/mp4")).toEqual({ recorder: "audio/mp4", upload: "audio/mp4" });
    expect(recordingFormat((type) => type === "audio/ogg;codecs=opus")).toEqual({ recorder: "audio/ogg;codecs=opus", upload: "audio/ogg" });
    expect(recordingFormat(() => false)).toBeNull();
  });
});

describe("the length of an uploaded file", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  test("five minutes or less is allowed, and longer is refused with a sentence", () => {
    expect(lengthProblem(300)).toBeNull();
    expect(lengthProblem(301)).toBe("That file is longer than 5 minutes. Cut it, or upload a shorter one.");
  });

  test("the browser reads the length from the file", async () => {
    vi.stubGlobal("Audio", fakeAudio("load"));
    URL.createObjectURL = vi.fn(() => "blob:one");
    URL.revokeObjectURL = vi.fn();
    await expect(lengthOf(new Blob(["x"]))).resolves.toBe(12.5);
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:one");
  });

  test("a file the browser cannot read is refused", async () => {
    vi.stubGlobal("Audio", fakeAudio("fail"));
    URL.createObjectURL = vi.fn(() => "blob:two");
    URL.revokeObjectURL = vi.fn();
    await expect(lengthOf(new Blob(["x"]))).rejects.toThrow("unreadable");
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:two");
  });
});

/** An audio element that reports its length, or fails, as soon as it is given an address. */
function fakeAudio(outcome: "load" | "fail") {
  return class {
    preload = "";
    duration = 12.5;
    onloadedmetadata: (() => void) | null = null;
    onerror: (() => void) | null = null;

    set src(address: string) {
      expect(address).toMatch(/^blob:/);
      queueMicrotask(() => (outcome === "load" ? this.onloadedmetadata : this.onerror)?.());
    }
  };
}
