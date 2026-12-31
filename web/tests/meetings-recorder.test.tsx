import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { Recorder } from "@/components/meetings/recorder";
import type { Outbox } from "@/lib/meeting-upload";

// The browser's recording, mixing and capture are stood in for: no sound is made.
class FakeRecorder {
  static supported = new Set(["audio/webm;codecs=opus"]);
  state: "inactive" | "recording" | "paused" = "inactive";
  ondataavailable: ((event: { data: Blob }) => void) | null = null;
  onstop: (() => void) | null = null;
  constructor(
    public stream: MediaStream,
    public options: { mimeType: string },
  ) {}
  start() {
    this.state = "recording";
  }
  pause() {
    this.state = "paused";
  }
  resume() {
    this.state = "recording";
  }
  stop() {
    this.state = "inactive";
    this.ondataavailable?.({ data: new Blob(["sound"]) });
    this.onstop?.();
  }
  static isTypeSupported(type: string) {
    return FakeRecorder.supported.has(type);
  }
}

class FakeContext {
  createMediaStreamDestination() {
    return { stream: {} as MediaStream };
  }
  createMediaStreamSource() {
    return { connect() {} };
  }
  close() {
    return Promise.resolve();
  }
}

function track(): MediaStreamTrack {
  return { stop: vi.fn() } as unknown as MediaStreamTrack;
}

function stream(audio: number): MediaStream {
  const tracks = Array.from({ length: audio }, track);
  return { getTracks: () => tracks, getAudioTracks: () => tracks, getVideoTracks: () => [] } as unknown as MediaStream;
}

function devices(tab: "tab" | "none" | "refused", mic: "ok" | "refused") {
  const media = {
    getUserMedia: vi.fn(async () => {
      if (mic === "refused") throw new Error("denied");
      return stream(1);
    }),
    getDisplayMedia: vi.fn(async () => {
      if (tab === "refused") throw new Error("cancelled");
      return tab === "tab" ? stream(1) : stream(0);
    }),
  };
  Object.defineProperty(navigator, "mediaDevices", { value: media, configurable: true });
  return media;
}

function outbox() {
  return { add: vi.fn() } as unknown as Outbox & { add: ReturnType<typeof vi.fn> };
}

const start = () => fireEvent.click(screen.getByRole("button", { name: "Start recording" }));
// Stop is asked for first, as every change that cannot be undone is: the second click says yes.
const stop = () => {
  fireEvent.click(screen.getByRole("button", { name: "Stop" }));
  fireEvent.click(screen.getByRole("button", { name: "Stop" }));
};

beforeEach(() => {
  vi.stubGlobal("MediaRecorder", FakeRecorder);
  vi.stubGlobal("AudioContext", FakeContext);
  FakeRecorder.supported = new Set(["audio/webm;codecs=opus"]);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  delete (navigator as { mediaDevices?: unknown }).mediaDevices;
});

/** A recorder that hands its last part over a moment after it stops, as browsers do. */
function lateRecorder(held: { over: () => void }) {
  return class extends FakeRecorder {
    stop() {
      this.state = "inactive";
      held.over = () => {
        this.ondataavailable?.({ data: new Blob(["sound"]) });
        this.onstop?.();
      };
    }
  };
}

describe("the recorder", () => {
  test("asks the others to be told first, then records with the tab's sound and stops with the length", async () => {
    devices("tab", "ok");
    const sent = outbox();
    const stopped = vi.fn();
    render(<Recorder outbox={sent} nextNumber={() => 1} onStopped={stopped} />);
    expect(screen.getByText("Tell the others that you are recording.")).toBeTruthy();
    await act(async () => start());
    expect(await screen.findByRole("status")).toHaveTextContent("Recording 0:00");
    expect(screen.queryByText(/Only the microphone is heard/)).toBeNull();
    stop();
    expect(sent.add).toHaveBeenCalledWith(1, expect.any(Blob));
    expect(stopped).toHaveBeenCalledWith(0);
  });

  test("without the tab's sound it says that only the microphone is heard", async () => {
    devices("refused", "ok");
    render(<Recorder outbox={outbox()} nextNumber={() => 1} onStopped={vi.fn()} />);
    await act(async () => start());
    expect(await screen.findByText("Only the microphone is heard. The sound of the call is not recorded.")).toBeTruthy();
  });

  test("a refused microphone or a browser without a format is said, and nothing starts", async () => {
    devices("none", "refused");
    render(<Recorder outbox={outbox()} nextNumber={() => 1} onStopped={vi.fn()} />);
    await act(async () => start());
    expect(await screen.findByRole("alert")).toHaveTextContent("The microphone is not allowed.");
    expect(screen.queryByRole("status")).toBeNull();
  });

  test("a browser that records in no format is said", async () => {
    devices("none", "ok");
    FakeRecorder.supported = new Set();
    render(<Recorder outbox={outbox()} nextNumber={() => 1} onStopped={vi.fn()} />);
    await act(async () => start());
    expect(await screen.findByRole("alert")).toHaveTextContent("This browser cannot record sound here.");
  });

  test("pausing holds the clock, and resuming starts it again", async () => {
    devices("none", "ok");
    render(<Recorder outbox={outbox()} nextNumber={() => 1} onStopped={vi.fn()} />);
    await act(async () => start());
    fireEvent.click(screen.getByRole("button", { name: "Pause" }));
    expect(await screen.findByRole("status")).toHaveTextContent("paused");
    fireEvent.click(screen.getByRole("button", { name: "Resume" }));
    expect(await screen.findByRole("status")).not.toHaveTextContent("paused");
  });

  test("a part is sent at 4 minutes and the next part takes the next number", async () => {
    vi.useFakeTimers();
    devices("none", "ok");
    const sent = outbox();
    let number = 0;
    render(<Recorder outbox={sent} nextNumber={() => ++number} onStopped={vi.fn()} />);
    await act(async () => start());
    act(() => {
      vi.advanceTimersByTime(240_000);
    });
    expect(sent.add).toHaveBeenCalledTimes(1);
    expect(sent.add).toHaveBeenCalledWith(1, expect.any(Blob));
    expect(screen.getByRole("status")).toHaveTextContent("Recording 4:00");
    act(() => {
      vi.advanceTimersByTime(5000);
    });
    stop();
    expect(sent.add).toHaveBeenLastCalledWith(2, expect.any(Blob));
  });

  test("leaving the page while recording ends it and still saves the stop", async () => {
    devices("none", "ok");
    const stopped = vi.fn();
    const { unmount } = render(<Recorder outbox={outbox()} nextNumber={() => 1} onStopped={stopped} />);
    await act(async () => start());
    unmount();
    expect(stopped).toHaveBeenCalledWith(0);
  });

  test("the page asks before it is left while recording, and not while idle", async () => {
    devices("none", "ok");
    render(<Recorder outbox={outbox()} nextNumber={() => 1} onStopped={vi.fn()} />);
    const idle = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(idle);
    expect(idle.defaultPrevented).toBe(false);
    await act(async () => start());
    const recording = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(recording);
    expect(recording.defaultPrevented).toBe(true);
  });

  test("a browser without a microphone API says it cannot record", async () => {
    render(<Recorder outbox={outbox()} nextNumber={() => 1} onStopped={vi.fn()} />);
    start();
    expect(await screen.findByRole("alert")).toHaveTextContent("This browser cannot record sound here.");
  });

  test("the video that comes with the tab's sound is stopped, and only the sound is kept", async () => {
    const video = track();
    const sound = track();
    const tab = { getTracks: () => [sound, video], getAudioTracks: () => [sound], getVideoTracks: () => [video] } as unknown as MediaStream;
    const media = devices("none", "ok");
    media.getDisplayMedia.mockResolvedValueOnce(tab);
    render(<Recorder outbox={outbox()} nextNumber={() => 1} onStopped={vi.fn()} />);
    await act(async () => start());
    expect(screen.getByRole("status")).toHaveTextContent("Recording 0:00");
    expect(video.stop).toHaveBeenCalled();
    expect(sound.stop).not.toHaveBeenCalled();
  });

  test("a paused recording does not move its clock", async () => {
    vi.useFakeTimers();
    devices("none", "ok");
    render(<Recorder outbox={outbox()} nextNumber={() => 1} onStopped={vi.fn()} />);
    await act(async () => start());
    fireEvent.click(screen.getByRole("button", { name: "Pause" }));
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(screen.getByRole("status")).toHaveTextContent("Recording 0:00, paused");
  });

  test("leaving while the last part is still being handed over saves the stop once, and keeps the part", async () => {
    devices("none", "ok");
    const held = { over: () => {} };
    vi.stubGlobal("MediaRecorder", lateRecorder(held));
    const sent = outbox();
    const stopped = vi.fn();
    const { unmount } = render(<Recorder outbox={sent} nextNumber={() => 1} onStopped={stopped} />);
    await act(async () => start());
    stop();
    unmount();
    expect(stopped).toHaveBeenCalledTimes(1);
    act(() => held.over());
    expect(sent.add).toHaveBeenCalledWith(1, expect.any(Blob));
    expect(stopped).toHaveBeenCalledTimes(1);
  });

  test("stopping while a full part is still being handed over saves the stop once, with the length, and keeps the part", async () => {
    vi.useFakeTimers();
    devices("none", "ok");
    const held = { over: () => {} };
    vi.stubGlobal("MediaRecorder", lateRecorder(held));
    const sent = outbox();
    const stopped = vi.fn();
    render(<Recorder outbox={sent} nextNumber={() => 1} onStopped={stopped} />);
    await act(async () => start());
    act(() => {
      vi.advanceTimersByTime(240_000);
    });
    stop();
    expect(stopped).toHaveBeenCalledWith(240);
    act(() => held.over());
    expect(sent.add).toHaveBeenCalledWith(1, expect.any(Blob));
    expect(stopped).toHaveBeenCalledTimes(1);
  });
});
