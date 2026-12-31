import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { listen } from "@/components/talk-mic";

const released = vi.fn();
const microphone = vi.fn(async () => ({ getTracks: () => [{ stop: released }] }));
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

class Context {
  createAnalyser() {
    return { fftSize: 4, getByteTimeDomainData: (samples: Uint8Array) => samples.fill(128) };
  }
  createMediaStreamSource() {
    return { connect() {} };
  }
  close() {}
}

beforeEach(() => {
  vi.useFakeTimers();
  kind = "audio/webm;codecs=opus";
  released.mockClear();
  vi.stubGlobal("MediaRecorder", Recorder);
  vi.stubGlobal("AudioContext", Context);
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: microphone } });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  Reflect.deleteProperty(navigator, "mediaDevices");
});

test("a recording is handed over, without its codecs, when it is stopped", async () => {
  const heard = vi.fn();
  const mic = await listen(() => {}, heard);
  mic.stop();
  vi.runAllTimers();
  expect(heard).toHaveBeenCalledTimes(1);
  expect(heard.mock.calls[0][0].type).toBe("audio/webm");
  expect(released).toHaveBeenCalled();
});

test("the recording stops by itself at two minutes", async () => {
  const heard = vi.fn();
  await listen(() => {}, heard);
  vi.advanceTimersByTime(119_000);
  expect(heard).not.toHaveBeenCalled();
  vi.advanceTimersByTime(1_000);
  vi.runAllTimers();
  expect(heard).toHaveBeenCalledTimes(1);
});

test("the level and the seconds so far are reported ten times a second", async () => {
  const ticks: [number, number][] = [];
  await listen((level, seconds) => ticks.push([level, seconds]), () => {});
  vi.advanceTimersByTime(1_000);
  expect(ticks).toHaveLength(10);
  expect(ticks.at(-1)).toEqual([0, 1]);
});

test("a recording that is discarded is not handed over", async () => {
  const heard = vi.fn();
  const mic = await listen(() => {}, heard);
  mic.discard();
  vi.runAllTimers();
  expect(heard).not.toHaveBeenCalled();
  expect(released).toHaveBeenCalled();
});

test("a stop after the recorder has already ended does nothing", async () => {
  const heard = vi.fn();
  const mic = await listen(() => {}, heard);
  mic.stop();
  mic.stop();
  vi.runAllTimers();
  expect(heard).toHaveBeenCalledTimes(1);
});

test("a recording with no type given is sent as the default audio type", async () => {
  kind = "";
  const heard = vi.fn();
  const mic = await listen(() => {}, heard);
  mic.stop();
  vi.runAllTimers();
  expect(heard.mock.calls[0][0].type).toBe("audio/webm");
});
