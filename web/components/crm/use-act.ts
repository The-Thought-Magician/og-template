"use client";

import { useState } from "react";
import { useSession } from "@/components/session";

/** Runs one change and says `done` when it worked. False when it failed, and the failure is shown in `error`. */
export type Act = (change: () => Promise<unknown>, done: string) => Promise<boolean>;

/** The change state of a CRM section: buttons are off while a call runs, and the news and the failure are kept apart. */
export function useAct(onDone: () => void) {
  const { fail } = useSession();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [news, setNews] = useState("");

  const act: Act = async (change, done) => {
    setBusy(true);
    setError("");
    setNews("");
    try {
      await change();
      setNews(done);
      setBusy(false);
      onDone();
      return true;
    } catch (failure) {
      setError(fail(failure));
      setBusy(false);
      return false;
    }
  };

  return { act, busy, error, news };
}
