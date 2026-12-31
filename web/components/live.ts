"use client";

import { useEffect } from "react";
import { listen } from "@/lib/live";
import { useSession } from "./session";

/**
 * Calls `load` whenever something of this kind changed for the user, and once after every
 * connection, so that nothing is missed. With an `id`, only changes to that item count.
 * `load` handles its own errors.
 */
export function useLive(kind: "files" | "account" | "assistant" | "board" | "book", load: () => Promise<unknown>, id?: string) {
  const { config, user } = useSession();
  const who = config.realtime ? user?.id : undefined;

  useEffect(() => {
    if (!who) return;
    let running = false;
    let again = false;
    // One read at a time, so that an older answer never replaces a newer one.
    async function read() {
      again = running;
      if (running) return;
      running = true;
      do {
        again = false;
        await load();
      } while (again);
      running = false;
    }
    return listen({ ready: read, change: (change) => change.kind === kind && (id === undefined || change.id === id) && read() });
  }, [who, kind, load, id]);
}
