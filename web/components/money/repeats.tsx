"use client";

import { useCallback, useEffect, useState } from "react";
import { Ask } from "@/components/ask";
import { useSession } from "@/components/session";
import { deleteRepeat, listRepeats, type ApiError, type Repeat } from "@/lib/api";
import { dayWords, moneyWords, type Ctx } from "@/lib/money";
import { RepeatForm } from "./repeat-form";

const EVERY = { week: "week", month: "month", year: "year" } as const;

/** The repeating entries: what each one makes and how often, a form for a new one, and removing one. Removing keeps what it made. */
export function Repeats({ ctx }: { ctx: Ctx }) {
  const { fail } = useSession();
  const [repeats, setRepeats] = useState<Repeat[] | null>(null);
  const [error, setError] = useState("");
  const [news, setNews] = useState("");
  const [busy, setBusy] = useState(false);
  const money = (units: number) => moneyWords(units, ctx.ledger.currency, ctx.ledger.decimals);

  const load = useCallback(
    () =>
      listRepeats(ctx.ledger.id).then(
        (answer) => {
          setError("");
          setRepeats(answer);
        },
        (failure: ApiError) => setError(fail(failure)),
      ),
    [ctx.ledger.id, fail],
  );

  useEffect(() => {
    void load();
  }, [load]);

  async function remove(repeat: Repeat) {
    setBusy(true);
    setError("");
    setNews("");
    try {
      await deleteRepeat(repeat.id);
      setNews(`Removed the repeating entry for ${repeat.what}. The entries it made stay.`);
      await load();
      document.getElementById("repeats-heading")!.focus();
    } catch (failure) {
      setError(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="repeats-heading" className="mt-6">
      <h2 id="repeats-heading" tabIndex={-1}>
        Repeating entries
      </h2>
      {news && (
        <p role="status" className="mt-4">
          {news}
        </p>
      )}
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {!repeats && !error && (
        <p role="status" className="mt-4">
          Loading
        </p>
      )}
      {repeats && repeats.length === 0 && <p className="mt-4">No repeating entries yet. Add one below.</p>}
      {repeats && repeats.length > 0 && (
        <ul className="mt-4 divide-y divide-border">
          {repeats.map((repeat) => (
            <li key={repeat.id} className="flex flex-wrap items-center justify-between gap-3 py-3">
              <span>
                {repeat.what}: {money(repeat.amount)}, every {EVERY[repeat.every]} from {dayWords(repeat.from)}
                {repeat.until ? ` until ${dayWords(repeat.until)}` : ""}
              </span>
              {ctx.writable && (
                <Ask
                  label={`Remove the repeating entry ${repeat.what}`}
                  question={`Remove the repeating entry ${repeat.what}? The entries it made stay.`}
                  yes="Remove it"
                  no="Keep it"
                  disabled={busy}
                  onYes={() => remove(repeat)}
                />
              )}
            </li>
          ))}
        </ul>
      )}
      {ctx.writable && <RepeatForm ctx={ctx} onAdded={load} />}
    </section>
  );
}
