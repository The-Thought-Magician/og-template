"use client";

import Link from "next/link";
import { everything, useConsent } from "@/lib/consent";
import { QUIET_LINK } from "./public-page";
import { useSession } from "./session";

/** Asks once. Saying no is one click, the same as saying yes. */
export function Consent() {
  const { ask, save } = useConsent(useSession().config.platforms);
  if (!ask) return null;
  return (
    <section aria-label="Privacy choices" className="border-b border-border bg-surface text-sm">
      <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-3 gap-y-2 px-4 py-2">
        <p className="min-w-60 flex-1">May we use optional services for statistics, help chat and marketing?</p>
        <button className="button-quiet" onClick={() => save(everything(true))}>
          Allow all
        </button>
        <button className="button-quiet" onClick={() => save(everything(false))}>
          Refuse all
        </button>
        <Link href="/privacy" className={QUIET_LINK}>
          Choose
        </Link>
      </div>
    </section>
  );
}

export function PrivacyLink() {
  const { used } = useConsent(useSession().config.platforms);
  if (!used) return null;
  return (
    <footer className="mx-auto max-w-6xl px-4 py-4 text-sm">
      <Link href="/privacy" className={QUIET_LINK}>
        Privacy choices
      </Link>
    </footer>
  );
}
