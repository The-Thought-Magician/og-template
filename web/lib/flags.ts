"use client";

/** Whether a flag is on, or what value it has, for this visitor. Anything that goes wrong gives the fallback. */
import { useEffect, useState } from "react";
import { useSession } from "@/components/session";
import { useConsent } from "@/lib/consent";
import type { Flags } from "@/platforms/flags";
import { load, visitorId, type Settings } from "@/platforms/platform";

const WAIT_MS = 2000;
const connected = new Map<string, Promise<Flags>>();

const VISITOR = "flags_visitor";

function connect(name: string, settings: Settings) {
  const key = `${name} ${JSON.stringify(settings)}`;
  let found = connected.get(key);
  if (!found) {
    found = load<Flags>("flags", name).then((platform) => platform.connect(settings));
    connected.set(key, found);
  }
  return found;
}

function within<T>(promise: Promise<T>) {
  return Promise.race([promise, new Promise<undefined>((resolve) => setTimeout(resolve, WAIT_MS))]);
}

export function useFlag<T extends boolean | string | number>(flag: string, fallback: T): T {
  const { platforms, settings } = useSession().config;
  const { answers } = useConsent(platforms);
  const name = platforms.flags;
  // Our own flags come with the page's settings, so no other company learns of the visit.
  const allowed = !!name && (name === "own" || !!answers.statistics);
  const [found, setFound] = useState<{ flag: string; value: unknown }>();

  useEffect(() => {
    if (!allowed) return;
    let left = false;
    within(connect(name, settings).then((platform) => platform.value(flag, visitorId(VISITOR), fallback))).then(
      (value) => !left && setFound({ flag, value }),
      () => {},
    );
    return () => {
      left = true;
    };
  }, [allowed, name, settings, flag, fallback]);

  return allowed && found?.flag === flag && typeof found.value === typeof fallback ? (found.value as T) : fallback;
}
