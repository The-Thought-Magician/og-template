import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { ApiError } from "@/lib/api";
import { backoff, network, Outbox, type OutboxState, type Sender, Unsent } from "@/lib/meeting-upload";
import { json, serve } from "./server";

function sender(overrides: Partial<Sender> = {}): Sender {
  return {
    start: vi.fn(async () => ({ url: "https://storage.test/part", headers: { "Content-Type": "audio/webm" } })),
    put: vi.fn(async () => undefined),
    finish: vi.fn(async () => undefined),
    ...overrides,
  };
}

const blob = () => new Blob(["sound"], { type: "audio/webm" });

describe("the wait between tries", () => {
  test("starts at 2 seconds, doubles, and stops at a minute", () => {
    expect(backoff(1)).toBe(2000);
    expect(backoff(2)).toBe(4000);
    expect(backoff(0)).toBe(2000);
    expect(backoff(9)).toBe(60_000);
  });
});

describe("the outbox", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  test("sends each part to storage and then tells the server, in order", async () => {
    const send = sender();
    const reports: OutboxState[] = [];
    const outbox = new Outbox("m1", send, (state) => reports.push(state));
    outbox.add(1, blob());
    await vi.runAllTimersAsync();
    expect(send.start).toHaveBeenCalledWith("m1", 1, 5, "audio/webm");
    expect(send.put).toHaveBeenCalledWith({ url: "https://storage.test/part", headers: { "Content-Type": "audio/webm" } }, expect.any(Blob));
    expect(send.finish).toHaveBeenCalledWith("m1", 1);
    expect(outbox.waiting).toBe(0);
    expect(reports.at(-1)).toEqual({ waiting: 0, failed: [] });
  });

  test("a part that the storage refuses is sent again after a wait", async () => {
    const put = vi.fn().mockRejectedValueOnce(new Unsent()).mockResolvedValue(undefined);
    const send = sender({ put });
    const outbox = new Outbox("m1", send, () => undefined);
    outbox.add(2, blob());
    await vi.advanceTimersByTimeAsync(0);
    expect(outbox.waiting).toBe(1);
    await vi.advanceTimersByTimeAsync(2000);
    expect(send.start).toHaveBeenCalledTimes(2);
    expect(send.finish).toHaveBeenCalledWith("m1", 2);
    expect(outbox.waiting).toBe(0);
  });

  test("a network failure to the server is tried again too", async () => {
    const start = vi.fn().mockRejectedValueOnce(new ApiError(0, "offline")).mockResolvedValue({ url: "u", headers: {} });
    const send = sender({ start });
    const outbox = new Outbox("m1", send, () => undefined);
    outbox.add(3, blob());
    await vi.advanceTimersByTimeAsync(2000);
    expect(send.finish).toHaveBeenCalledWith("m1", 3);
  });

  test("a part the server refuses is not tried again and is said", async () => {
    const send = sender({ start: vi.fn().mockRejectedValue(new ApiError(409, "That part is already here.")) });
    const reports: OutboxState[] = [];
    const outbox = new Outbox("m1", send, (state) => reports.push(state));
    outbox.add(4, blob());
    await vi.runAllTimersAsync();
    expect(outbox.waiting).toBe(0);
    expect(reports.at(-1)).toEqual({ waiting: 0, failed: ["Part 4 was not sent. That part is already here."] });
  });

  test("an error that is not the server's is said as a plain try again", async () => {
    const send = sender({ finish: vi.fn().mockRejectedValue(new TypeError("bug")) });
    const reports: OutboxState[] = [];
    const outbox = new Outbox("m1", send, (state) => reports.push(state));
    outbox.add(5, blob());
    await vi.runAllTimersAsync();
    expect(reports.at(-1)?.failed).toEqual(["Part 5 was not sent. Try again."]);
  });

  test("stopping the outbox cancels the wait for a retry", async () => {
    const send = sender({ put: vi.fn().mockRejectedValue(new Unsent()) });
    const outbox = new Outbox("m1", send, () => undefined);
    outbox.add(6, blob());
    await vi.advanceTimersByTimeAsync(0);
    outbox.stop();
    await vi.advanceTimersByTimeAsync(120_000);
    expect(send.start).toHaveBeenCalledTimes(1);
  });

  test("a part added while another is being sent waits its turn and is sent once", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    const send = sender({ put: vi.fn(async () => gate) });
    const outbox = new Outbox("m1", send, () => undefined);
    outbox.add(1, blob());
    outbox.add(2, blob());
    expect(send.start).toHaveBeenCalledTimes(1);
    release();
    await vi.runAllTimersAsync();
    expect(send.start).toHaveBeenCalledTimes(2);
    expect(send.finish).toHaveBeenNthCalledWith(1, "m1", 1);
    expect(send.finish).toHaveBeenNthCalledWith(2, "m1", 2);
    expect(outbox.waiting).toBe(0);
  });
});

describe("the network sender", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  test("the storage is sent the bytes with the address's own headers", async () => {
    const calls = serve({ "PUT https://storage.test/part": () => new Response(null, { status: 200 }) });
    await network.put({ url: "https://storage.test/part", headers: { "Content-Type": "audio/webm" } }, new Blob(["x"]));
    expect(calls[0].route).toBe("PUT https://storage.test/part");
  });

  test("a storage that cannot be reached or refuses is tried again", async () => {
    vi.stubGlobal("fetch", async () => {
      throw new TypeError("offline");
    });
    await expect(network.put({ url: "https://storage.test/part", headers: {} }, new Blob(["x"]))).rejects.toThrow();
    vi.stubGlobal("fetch", async () => new Response(null, { status: 403 }));
    await expect(network.put({ url: "https://storage.test/part", headers: {} }, new Blob(["x"]))).rejects.toThrow();
  });

  test("the start and finish calls go to the meeting's part routes", async () => {
    const calls = serve({
      "POST /api/meetings/m1/parts": () => json({ url: "https://storage.test/p", headers: {} }, 201),
      "POST /api/meetings/m1/parts/2/finish": () => new Response(null, { status: 204 }),
    });
    expect(await network.start("m1", 2, 10, "audio/webm")).toEqual({ url: "https://storage.test/p", headers: {} });
    await network.finish("m1", 2);
    expect(calls.map((call) => call.route)).toEqual(["POST /api/meetings/m1/parts", "POST /api/meetings/m1/parts/2/finish"]);
  });
});
