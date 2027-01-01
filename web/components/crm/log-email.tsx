"use client";

import { useEffect, useState } from "react";
import { useSession } from "@/components/session";
import { api, type Crm, type CrmNamed, crmApi, type TablePage } from "@/lib/api";
import type { Act } from "./use-act";

// The most people the list of people to pick from holds. A longer list says so.
const LISTED = 200;

/**
 * Logs an email on each person in it: a pasted text, or an .eml file. A text with no addresses in it goes to the people
 * ticked here, from any person of the CRM. On a person's own record, that person is ticked from the start.
 */
export function LogEmail({ crm, row, own, busy, act }: { crm: Crm; row: string; own: boolean; busy: boolean; act: Act }) {
  const { fail } = useSession();
  const [text, setText] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [fileKey, setFileKey] = useState(0);
  const [picked, setPicked] = useState<string[]>(() => (own ? [row] : []));
  const [people, setPeople] = useState<{ list: CrmNamed[]; more: boolean } | null>(null);
  const [listing, setListing] = useState("");
  const [logged, setLogged] = useState<CrmNamed[] | null>(null);

  useEffect(() => {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    const name = crm.roles["people.name"];
    api<TablePage>("POST", `/api/tables/${crm.roles.people}/query`, { filter: { all: [] }, sort: [], limit: LISTED, zone }).then(
      (page) => setPeople({ list: page.rows.map((item) => ({ id: item.id, name: String(item.cells[name] ?? "") || "Untitled" })), more: page.next !== null }),
      (failure) => setListing(fail(failure)),
    );
  }, [crm.roles, fail]);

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
        {listing && <p role="alert">{listing}</p>}
        {people && people.list.length > 0 && (
          <fieldset className="flex flex-col gap-2">
            <legend className="text-sm">Tick the people it went to. Needed only for a text with no addresses in it.</legend>
            {people.list.map((person) => (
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
            {people.more && <p className="text-sm text-muted">Only the first {LISTED} people are listed.</p>}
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
