import { api, ApiError, type MeetingStarted } from "@/lib/api";

/** What an upload needs from the network. The outbox takes it, so it can be tested without it. */
export type Sender = {
  start(meetingId: string, number: number, size: number, type: string): Promise<MeetingStarted>;
  put(started: MeetingStarted, blob: Blob): Promise<void>;
  finish(meetingId: string, number: number): Promise<void>;
};

/** The storage did not take the bytes. The part is sent again, with a new address. */
export class Unsent extends Error {}

export const network: Sender = {
  start: (meetingId, number, size, type) =>
    api<MeetingStarted>("POST", `/api/meetings/${meetingId}/parts`, { number, size, content_type: type }),
  put: async (started, blob) => {
    let response: Response;
    try {
      response = await fetch(started.url, { method: "PUT", headers: started.headers, body: blob });
    } catch {
      throw new Unsent();
    }
    if (!response.ok) throw new Unsent();
  },
  finish: (meetingId, number) => api<void>("POST", `/api/meetings/${meetingId}/parts/${number}/finish`),
};

export type OutboxState = {
  /** Parts not yet sent, and waiting to be tried again. */
  waiting: number;
  /** A sentence for each part that will not be sent, until the page is shown again. */
  failed: string[];
};

type Item = { number: number; blob: Blob; tries: number };

/** Waits before the next try: 2 seconds, then 4, and so on, up to a minute. */
export function backoff(tries: number): number {
  return Math.min(60_000, 2000 * 2 ** Math.max(tries - 1, 0));
}

function retryable(error: unknown): boolean {
  if (error instanceof Unsent) return true;
  return error instanceof ApiError && (error.status === 0 || error.status >= 500);
}

/** Parts of one meeting, kept in memory until they are sent. A failed network try is tried again. */
export class Outbox {
  private items: Item[] = [];
  private busy = false;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private failed: string[] = [];

  constructor(
    private readonly meetingId: string,
    private readonly sender: Sender,
    private readonly report: (state: OutboxState) => void,
  ) {}

  add(number: number, blob: Blob): void {
    this.items.push({ number, blob, tries: 0 });
    void this.run();
  }

  /** Parts that have not been sent yet, including the ones waiting to be tried again. */
  get waiting(): number {
    return this.items.length;
  }

  stop(): void {
    clearTimeout(this.timer);
  }

  private async run(): Promise<void> {
    if (this.busy) return;
    this.busy = true;
    clearTimeout(this.timer);
    while (this.items.length > 0) {
      const item = this.items[0];
      try {
        await this.send(item);
        this.items.shift();
      } catch (error) {
        if (retryable(error)) {
          item.tries += 1;
          this.timer = setTimeout(() => void this.run(), backoff(item.tries));
          break;
        }
        this.items.shift();
        this.failed.push(`Part ${item.number} was not sent. ${error instanceof ApiError ? error.message : "Try again."}`);
      }
    }
    this.busy = false;
    this.report({ waiting: this.items.length, failed: this.failed });
  }

  private async send(item: Item): Promise<void> {
    const type = item.blob.type;
    const started = await this.sender.start(this.meetingId, item.number, item.blob.size, type);
    await this.sender.put(started, item.blob);
    await this.sender.finish(this.meetingId, item.number);
  }
}
