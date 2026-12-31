"use client";

import { createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { listen } from "@/lib/live";
import { api, type PresencePlace } from "@/lib/api";
import { colourOf, EVERY, fresh, initials, type Present, received } from "@/lib/presence";
import { useSession } from "./session";

type Presence = { people: Present[]; place: (place: PresencePlace | null) => void };

// Outside a signed in page nothing is sent and nobody is shown.
const Context = createContext<Presence>({ people: [], place: () => {} });

/**
 * Sends where this person is about every two seconds while the page is shown, and keeps the others of
 * this book or board that are still here. Nothing is sent without live updates.
 */
export function PresenceProvider({ scope, children }: { scope: string; children: ReactNode }) {
  const { config, user } = useSession();
  const who = config.realtime ? user?.id : undefined;
  const [people, setPeople] = useState<Present[]>([]);
  const here = useRef<PresencePlace | null>(null);
  const place = useCallback((next: PresencePlace | null) => {
    here.current = next;
  }, []);

  useEffect(() => {
    if (!who) return;
    const sending = setInterval(() => {
      const current = here.current;
      // A failed send is not shown: the next one tries again.
      if (current && document.visibilityState === "visible") void api("POST", "/api/presence", current).catch(() => {});
    }, EVERY);
    const tidy = setInterval(() => setPeople((prev) => fresh(prev, Date.now())), 1000);
    const stop = listen({ ready: () => {}, change: (change) => setPeople((prev) => received(prev, change, Date.now(), scope, who)) });
    return () => {
      clearInterval(sending);
      clearInterval(tidy);
      stop();
    };
  }, [who, scope]);

  const value = useMemo(() => ({ people, place }), [people, place]);
  return <Context.Provider value={value}>{children}</Context.Provider>;
}

export function usePresence(): Presence {
  return useContext(Context);
}

/** Who else is here, each with their initials and their place in words. Nothing is drawn when nobody is. */
export function Here({ words }: { words: (person: Present) => string }) {
  const { people } = usePresence();
  if (people.length === 0) return null;
  return (
    <ul aria-label="Who is here" className="flex flex-wrap gap-4 text-sm">
      {people.map((person) => (
        <li key={person.id} className="flex items-center gap-2">
          <span aria-hidden="true" className={`flex size-7 items-center justify-center rounded-full text-xs font-medium ${colourOf(person.id)}`}>
            {initials(person.name)}
          </span>
          <span>
            {person.name} is {words(person)}
          </span>
        </li>
      ))}
    </ul>
  );
}
