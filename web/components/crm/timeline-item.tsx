"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Ask } from "@/components/ask";
import { Time } from "@/components/time";
import { Talk } from "@/components/talk";
import { type Crm, type CrmEntry, crmApi, type CrmEntryKind } from "@/lib/api";
import { daysText } from "@/lib/crm";
import { fromZoned, zonedInput } from "@/lib/tables";
import type { Act } from "./use-act";

const WORDS: Record<CrmEntryKind, string> = { note: "Note", call: "Call", email: "Email", meeting: "Meeting", stage: "Stage", joined: "Joined" };
const WRITTEN = ["note", "call", "email", "meeting"];

/**
 * One line of a timeline. A note, call, email or meeting can be changed and removed by its writer, and by an owner for any of them. A removed
 * line leaves the timeline, and `onGone` is told. After a change or a cancel, the focus goes back to its Change button.
 */
export function TimelineItem({ crm, row, entry, busy, act, onGone }: { crm: Crm; row: string; entry: CrmEntry; busy: boolean; act: Act; onGone: () => void }) {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const [changing, setChanging] = useState(false);
  const [text, setText] = useState(entry.text);
  const [when, setWhen] = useState(() => zonedInput(entry.at, zone));
  const change = useRef<HTMLButtonElement>(null);
  const back = useRef(false);
  const editable = WRITTEN.includes(entry.kind) && (crm.role === "owner" || (crm.role === "member" && entry.mine));

  useEffect(() => {
    if (!changing && back.current) {
      back.current = false;
      change.current?.focus();
    }
  }, [changing]);

  const leave = () => {
    back.current = true;
    setChanging(false);
  };

  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (await act(() => crmApi.changeEntry(crm.id, entry.id, { text: text.trim(), when: fromZoned(when, zone) }), "Saved the line.")) leave();
  }

  return (
    <li className="flex flex-col gap-2 p-3 text-sm">
      <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-muted">
        <span className="font-medium text-foreground">{WORDS[entry.kind]}</span>
        <Time at={entry.at} />
        {/* The reader's own line says "You", as the name of a person is not needed there. */}
        <span>{entry.mine ? "You" : `by ${entry.by}`}</span>
        {entry.row.id !== row && (
          <Link href={`/crm/${crm.id}/${entry.row.id}`} className="link">
            On {entry.row.name}
          </Link>
        )}
      </p>
      {changing ? (
        <form aria-label="Change the line" className="flex flex-col gap-3" onSubmit={save}>
          <label className="flex flex-col gap-1">
            What happened
            <textarea className="input min-h-20" required={entry.kind !== "meeting"} maxLength={20000} value={text} onChange={(event) => setText(event.target.value)} />
            <Talk />
          </label>
          <label className="flex flex-col gap-1">
            When
            <input className="input" type="datetime-local" required value={when} onChange={(event) => setWhen(event.target.value)} />
          </label>
          <div className="flex flex-wrap gap-3">
            <button className="button" disabled={busy}>
              Save the line
            </button>
            <button type="button" className="button-quiet" onClick={leave}>
              Keep it as it was
            </button>
          </div>
        </form>
      ) : (
        <>
          <p className="whitespace-pre-line break-words">
            {entry.text}
            {entry.days !== null && <span className="text-muted"> after {daysText(entry.days)} in the last stage</span>}
          </p>
          {editable && (
            <div className="flex flex-wrap gap-3">
              <button
                ref={change}
                type="button"
                className="button-plain"
                aria-label={`Change the line from ${entry.by}`}
                disabled={busy}
                onClick={() => setChanging(true)}
              >
                Change
              </button>
              <Ask
                label="Remove"
                name={`Remove the line from ${entry.by}`}
                question="Remove this line from the timeline? It cannot be brought back."
                yes="Remove the line"
                no="Keep it"
                plain
                disabled={busy}
                onYes={async () => {
                  if (await act(() => crmApi.removeEntry(crm.id, entry.id), "Removed the line.")) onGone();
                }}
              />
            </div>
          )}
        </>
      )}
    </li>
  );
}
