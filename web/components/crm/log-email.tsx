"use client";

import { useState } from "react";
import { type Crm, type CrmNamed, crmApi } from "@/lib/api";
import type { Act } from "./use-act";

/**
 * Logs an email on each person in it: a pasted text, or an .eml file. A text with no addresses in it goes to the people
 * ticked here. The person of a person's own record is ticked from the start.
 */
export function LogEmail({ crm, row, people, busy, act }: { crm: Crm; row: string; people: CrmNamed[]; busy: boolean; act: Act }) {
  const [text, setText] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [fileKey, setFileKey] = useState(0);
  const [picked, setPicked] = useState<string[]>(() => people.filter((person) => person.id === row).map((person) => person.id));
  const [logged, setLogged] = useState<CrmNamed[] | null>(null);

  async function save(event: React.FormEvent) {
    event.preventDefault();
    setLogged(null);
    const sent = file
      ? () => crmApi.sendEmailFile(crm.id, new Blob([file], { type: "message/rfc822" }))
      : () => crmApi.pasteEmail(crm.id, { text: text.trim(), rows: picked.length > 0 ? picked : undefined });
    if (await act(async () => setLogged((await sent()).people), "Logged the email.")) {
      setText("");
      setFile(null);
      setFileKey((count) => count + 1);
    }
  }

  return (
    <section aria-labelledby="log-email-title" className="panel flex max-w-2xl flex-col gap-4">
      <h2 id="log-email-title" className="text-base">
        Log an email
      </h2>
      <form aria-label="Log an email" className="flex flex-col gap-4" onSubmit={save}>
        <label className="flex flex-col gap-1">
          Paste the email
          <textarea className="input min-h-28" maxLength={200000} value={text} disabled={file !== null || busy} onChange={(event) => setText(event.target.value)} />
        </label>
        <label className="flex flex-col gap-1">
          Or pick an .eml file
          <input
            key={fileKey}
            type="file"
            accept=".eml,message/rfc822"
            disabled={busy}
            onChange={(event) => {
              setFile(event.target.files?.[0] ?? null);
              setText("");
            }}
          />
        </label>
        {people.length > 0 && (
          <fieldset className="flex flex-col gap-2">
            <legend className="text-sm">People it went to, for a text with no addresses in it</legend>
            {people.map((person) => (
              <label key={person.id} className="flex min-h-11 items-center gap-2">
                <input
                  type="checkbox"
                  checked={picked.includes(person.id)}
                  disabled={busy}
                  onChange={(event) => setPicked(event.target.checked ? [...picked, person.id] : picked.filter((id) => id !== person.id))}
                />
                {person.name}
              </label>
            ))}
          </fieldset>
        )}
        {logged && <p role="status">Logged on {logged.map((person) => person.name).join(", ") || "no one"}.</p>}
        <button className="button self-start" disabled={busy || (file === null && text.trim() === "")}>
          Log the email
        </button>
      </form>
    </section>
  );
}
