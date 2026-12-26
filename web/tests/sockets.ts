import { act } from "@testing-library/react";
import { vi } from "vitest";

/** Stands for the browser's WebSocket and EventSource. A test plays the server. */
export class Fake {
  static all: Fake[] = [];
  sent: unknown[] = [];
  closed = false;
  onopen?: () => void;
  onmessage?: (event: { data: string }) => void;
  onclose?: (event: { code: number }) => void;
  onerror?: () => void;
  constructor(
    public url: string,
    public protocols?: string | string[],
  ) {
    Fake.all.push(this);
  }
  send(text: string) {
    // Centrifugo's keepalive is an empty message.
    this.sent.push(text === "{}" ? {} : JSON.parse(text));
  }
  close() {
    this.closed = true;
  }
  /** One message from the server. An object is sent as JSON. */
  says(message: unknown) {
    return act(async () => this.onmessage?.({ data: typeof message === "string" ? message : JSON.stringify(message) }));
  }
  opens() {
    return act(async () => this.onopen?.());
  }
  drops(code = 1006) {
    return act(async () => this.onclose?.({ code }));
  }
  fails() {
    return act(async () => this.onerror?.());
  }
}

export function useFakeSockets() {
  Fake.all = [];
  vi.stubGlobal("WebSocket", Fake);
  vi.stubGlobal("EventSource", Fake);
}
