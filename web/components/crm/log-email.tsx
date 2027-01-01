"use client";

import { useEffect, useRef, useState } from "react";
import { useSession } from "@/components/session";
import { Talk } from "@/components/talk";
import { api, type ApiError, type Crm, type CrmNamed, crmApi, type TablePage } from "@/lib/api";
import type { Act } from "./use-act";

type Props = { crm: Crm; row: string; own: boolean; busy: boolean; act: Act };

// The most people the list of people to pick from holds. A longer list says so.
const LISTED = 200;

/** The first people of the CRM whose text holds `term`, and whether more are left. An empty term lists everybody. */
function readPeople(crm: Crm, term: string) {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const name = crm.roles["people.name"];
  return api<TablePage>("POST", `/api/tables/${crm.roles.people}/query`, { filter: { all: [] }, sort: [], limit: LISTED, zone, search: term || undefined }).then(
    (page) => ({ list: page.rows.map((item) => ({ id: item.id, name: String(item.cells[name] ?? "") || "Untitled" })), more: page.next !== null }),
  );
}

/**
 * A button that opens the form to log an email. The form is closed at first; when it opens, the paste box takes the focus,
 * and when it closes, the button takes it back.
 */
export function LogEmail(props: Props) {
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const back = useRef(false);

  useEffect(() => {
    if (!open && back.current) {
      back.current = false;
      button.current?.focus();
    }
  }, [open]);

  if (!open) {
    return (
      <button ref={button} type="button" className="button-quiet min-h-11 self-start" onClick={() => setOpen(true)}>
        Log an email
      </button>
    );
  }
  return (
    <EmailForm
      {...props}
      onClose={() => {
        back.current = true;
        setOpen(false);
      }}
    />
  );
}

/**
 * Logs an email on each person in it: a pasted text, or an .eml file. A text with no addresses in it goes to the people
 * ticked here, from any person of the CRM. On a person's own record, that person is ticked from the start.
 */
function EmailForm({ crm, row, own, busy, act, onClose }: Props & { onClose: () => void }) {
  const { fail } = useSession();
  const paste = useRef<HTMLTextAreaElement>(null);
  const [text, setText] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [fileKey, setFileKey] = useState(0);
  const [picked, setPicked] = useState<string[]>(() => (own ? [row] : []));
  const [people, setPeople] = useState<{ list: CrmNamed[]; more: boolean } | null>(null);
  // The search box is there when the CRM has more people than the list holds.
  const [large, setLarge] = useState(false);
  const [typed, setTyped] = useState("");
  const [applied, setApplied] = useState("");
  const [finding, setFinding] = useState(false);
  const [listing, setListing] = useState("");
  const [logged, setLogged] = useState<CrmNamed[] | null>(null);

  useEffect(() => {
    paste.current?.focus();
  }, []);

  useEffect(() => {
    readPeople(crm, "").then(
      (found) => {
        setPeople(found);
        setLarge(found.more);
      },
      (failure: ApiError) => setListing(fail(failure)),
    );
  }, [crm, fail]);

  // Finds the people whose text holds what is typed; an empty search lists everybody again.
  function find(event?: React.SyntheticEvent) {
    event?.preventDefault();
    const term = typed.trim();
    setFinding(true);
    void readPeople(crm, term)
      .then(
        (found) => {
          setPeople(found);
          setApplied(term);
          setListing("");
        },
        (failure: ApiError) => setListing(fail(failure)),
      )
      .finally(() => setFinding(false));
  }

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
          <textarea ref={paste} className="input min-h-28" maxLength={200000} value={text} disabled={file !== null || busy} onChange={(event) => setText(event.target.value)} />
          <Talk />
        </label>
        <label className="flex flex-col gap-1">
          Or pick an .eml file
          <input
            key={fileKey}
            type="file"
            accept=".eml,message/rfc822"
            className="input py-2"
            disabled={busy}
            onChange={(event) => {
              setFile(event.target.files?.[0] ?? null);
              setText("");
            }}
          />
        </label>
        {listing && <p role="alert">{listing}</p>}
        {large && (
          <div role="search" className="flex flex-wrap items-end gap-2">
            <label className="flex flex-col gap-1">
              Find a person
              {/* Enter finds people here; it must not send the form this box is in. */}
              <input
                type="search"
                className="input"
                value={typed}
                disabled={busy || finding}
                onChange={(event) => setTyped(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter") find(event);
                }}
              />
              <Talk />
            </label>
            <button type="button" className="button-quiet min-h-11" disabled={busy || finding} onClick={() => find()}>
              Find
            </button>
          </div>
        )}
        {people && people.list.length === 0 && applied && <p>{`No person matches "${applied}".`}</p>}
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
            {people.more && <p className="text-sm text-muted">{applied ? `Only the first ${LISTED} matches are listed.` : `Only the first ${LISTED} people are listed.`}</p>}
          </fieldset>
        )}
        {logged && <p role="status">Logged on {logged.map((person) => person.name).join(", ") || "no one"}.</p>}
        <div className="flex flex-wrap gap-3">
          <button className="button" disabled={busy || (file === null && text.trim() === "")}>
            Log the email
          </button>
          <button type="button" className="button-quiet min-h-11" disabled={busy} onClick={onClose}>
            Close
          </button>
        </div>
      </form>
    </section>
  );
}
