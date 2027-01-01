"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { useSession } from "@/components/session";
import { makeLedger, type TeamSummary } from "@/lib/api";
import { COMMON_CURRENCIES, currencyCode, OTHER } from "@/lib/money";

/** A form for a new ledger: a name, and a currency from the common ones or three letters of another. */
export function NewLedger({ team }: { team: TeamSummary }) {
  const { fail } = useSession();
  const router = useRouter();
  const [title, setTitle] = useState("");
  const [choice, setChoice] = useState("INR");
  const [other, setOther] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function make(event: FormEvent) {
    event.preventDefault();
    const currency = choice === OTHER ? currencyCode(other) : choice;
    if (!currency) {
      setError("Type three letters for the currency, such as USD.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const made = await makeLedger(team.id, { title: title.trim(), currency });
      router.push(`/money/${made.id}`);
    } catch (failure) {
      setError(fail(failure));
      setBusy(false);
    }
  }

  return (
    <form className="panel mt-6 flex max-w-sm flex-col gap-4" onSubmit={make} aria-label={`A new ledger for ${team.name}`}>
      <h3 className="text-base">Make a ledger</h3>
      {error && <p role="alert">{error}</p>}
      <label className="flex flex-col gap-1">
        Name
        <input className="input" required maxLength={200} value={title} onChange={(event) => setTitle(event.target.value)} />
      </label>
      <label className="flex flex-col gap-1">
        Currency
        <select className="input" value={choice} onChange={(event) => setChoice(event.target.value)}>
          {COMMON_CURRENCIES.map((code) => (
            <option key={code} value={code}>
              {code}
            </option>
          ))}
          <option value={OTHER}>Other</option>
        </select>
      </label>
      {choice === OTHER && (
        <label className="flex flex-col gap-1">
          Currency code
          <input className="input" required maxLength={3} value={other} onChange={(event) => setOther(event.target.value)} />
        </label>
      )}
      <button className="button self-start" disabled={busy}>
        Make the ledger
      </button>
    </form>
  );
}
