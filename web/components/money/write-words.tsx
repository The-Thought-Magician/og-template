"use client";

import { useState, type FormEvent } from "react";
import { useSession } from "@/components/session";
import { Talk } from "@/components/talk";
import { readNote } from "@/lib/api";
import { draftPatch, type EntryForm } from "@/lib/money";

/** "Write it in words": a note is read into the form. Nothing is saved; the person checks the form and adds it. */
export function WriteWords({ ledger, decimals, disabled, onDraft }: { ledger: string; decimals: number; disabled: boolean; onDraft: (patch: Partial<EntryForm>) => void }) {
  const { fail } = useSession();
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [news, setNews] = useState("");
  const [error, setError] = useState("");

  async function read(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setNews("");
    try {
      const draft = await readNote(ledger, text.trim());
      onDraft(draftPatch(draft, decimals));
      setNews("The form is filled in. Check it, then add it.");
    } catch (failure) {
      setError(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="flex flex-col gap-3" onSubmit={read} aria-label="Write it in words">
      <label className="flex flex-col gap-1">
        What happened, in words
        <textarea className="input" rows={2} required maxLength={2000} value={text} onChange={(event) => setText(event.target.value)} />
        <Talk />
      </label>
      <button className="button-quiet self-start" disabled={disabled || busy}>
        Write it in words
      </button>
      {news && <p role="status">{news}</p>}
      {error && <p role="alert">{error}</p>}
    </form>
  );
}
