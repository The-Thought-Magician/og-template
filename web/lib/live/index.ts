import { api, type ApiError } from "../api";
import { ably } from "./ably";
import { azure } from "./azure";
import { centrifugo } from "./centrifugo";
import type { Client, Grant, Handlers, Retry } from "./client";
import { mercure } from "./mercure";
import { pusher } from "./pusher";

export type { Change } from "./client";

// Keyed by the `client` of the grant. Each matches a file in api/app/platforms/realtime/.
const CLIENTS: Record<string, Client> = { ably, azure, centrifugo, mercure, pusher };
const LONGEST_WAIT = 30_000;

/** Listens to the signed in user's own channel, reconnecting, until the answer is called. */
export function listen({ ready, change }: Pick<Handlers, "ready" | "change">) {
  let close = () => {};
  let timer: ReturnType<typeof setTimeout>;
  let failures = 0;
  let stopped = false;

  async function open() {
    try {
      // Asked every time: a token expires, and a session can end.
      const grant = await api<Grant>("GET", "/api/realtime");
      if (stopped) return;
      close = CLIENTS[grant.client](grant, {
        ready: () => {
          failures = 0;
          ready();
        },
        change,
        closed,
      });
    } catch (error) {
      const { status } = error as ApiError;
      if (status !== 401 && status !== 404) closed("later");
    }
  }

  function closed(retry: Retry) {
    if (stopped || retry === "never") return;
    // Spread out, so that a restarted server is not met by every page at once.
    const wait = Math.min(LONGEST_WAIT, 1000 * 2 ** failures) * (0.5 + Math.random() / 2);
    timer = setTimeout(open, retry === "now" && failures === 0 ? 0 : wait);
    failures += 1;
  }

  open();
  return () => {
    stopped = true;
    clearTimeout(timer);
    close();
  };
}
