"use client";

import Link from "next/link";
import { useState } from "react";
import { useSession } from "@/components/session";
import {
  canRemove,
  canStart,
  canStop,
  canUpdate,
  type Install,
  portWords,
  removeInstall,
  revealSecrets,
  type Secrets,
  startInstall,
  STATUS_WORDS,
  stopInstall,
  updateInstall,
  working,
} from "@/lib/store";

/**
 * One install: its status, its ports and its buttons. Removing asks first, and keeps the data unless the box is ticked.
 * The answer of each step replaces the row, and a removed row leaves the list.
 */
export function InstalledRow({ row, onChange }: { row: Install; onChange: (row: Install) => void }) {
  const { fail } = useSession();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [asking, setAsking] = useState(false);
  const [erase, setErase] = useState(false);
  // The passwords are held only while they are shown, and go when the owner hides them.
  const [secrets, setSecrets] = useState<Secrets["secrets"] | null>(null);

  async function act(step: () => Promise<Install>) {
    setBusy(true);
    setError("");
    try {
      onChange(await step());
    } catch (failure) {
      setError(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  const frozen = busy || working(row);

  return (
    <li className="panel flex flex-col gap-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <Link href={`/store/${row.slug}`} className="link font-medium">
          {row.name}
        </Link>
        <span className="text-sm">
          {STATUS_WORDS[row.status]}
        </span>
      </div>
      {row.addresses.length > 0 && (
        <ul className="flex flex-wrap gap-3 text-sm">
          {row.addresses.map((address) => (
            <li key={address.url}>
              <a className="link" href={address.url} target="_blank" rel="noreferrer">
                {address.label}
              </a>
            </li>
          ))}
        </ul>
      )}
      {working(row) && <p className="text-sm text-muted">The server is still working on this. Refresh the list to see the result.</p>}
      {Object.keys(row.ports).length > 0 && (
        <ul className="text-sm text-muted">
          {Object.entries(row.ports).map(([service, port]) => (
            <li key={service}>
              {service}: {portWords(port)}, on this machine only
            </li>
          ))}
        </ul>
      )}
      {row.last_error && <p className="text-sm">{row.last_error}</p>}
      {secrets && (
        <dl aria-label={`Passwords of ${row.name}`} className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 break-all text-sm">
          {Object.entries(secrets).map(([name, value]) => (
            <div key={name} className="contents">
              <dt className="text-muted">{name}</dt>
              <dd className="font-mono">{value}</dd>
            </div>
          ))}
        </dl>
      )}

      {asking ? (
        <form
          aria-label={`Remove ${row.name}`}
          className="flex flex-col gap-3"
          onSubmit={(event) => {
            event.preventDefault();
            void act(() => removeInstall(row.id, erase));
          }}
        >
          <label className="flex items-start gap-2">
            <input type="checkbox" checked={erase} onChange={(event) => setErase(event.target.checked)} className="mt-1" />
            Erase its data and secrets too. This cannot be undone. Unticked, a later install gets them back.
          </label>
          <div className="flex flex-wrap gap-2">
            <button className="button" disabled={frozen}>
              Remove {row.name}
            </button>
            <button type="button" className="button-quiet" onClick={() => setAsking(false)} disabled={frozen}>
              Keep it
            </button>
          </div>
        </form>
      ) : (
        <div className="flex flex-wrap gap-2">
          {row.status !== "removed" && !secrets && (
            <button
              className="button-quiet"
              disabled={frozen}
              onClick={() =>
                act(async () => {
                  setSecrets((await revealSecrets(row.id)).secrets);
                  return row;
                })
              }
            >
              Show passwords
            </button>
          )}
          {secrets && (
            <button className="button-quiet" onClick={() => setSecrets(null)}>
              Hide passwords
            </button>
          )}
          {canStop(row) && (
            <button className="button-quiet" disabled={frozen} onClick={() => act(() => stopInstall(row.id))}>
              Stop
            </button>
          )}
          {canStart(row) && (
            <button className="button-quiet" disabled={frozen} onClick={() => act(() => startInstall(row.id))}>
              Start
            </button>
          )}
          {canUpdate(row) && (
            <button className="button-quiet" disabled={frozen} onClick={() => act(() => updateInstall(row.id))}>
              Update
            </button>
          )}
          {canRemove(row) && (
            <button className="button-quiet" disabled={frozen} onClick={() => setAsking(true)}>
              Remove
            </button>
          )}
        </div>
      )}
      {error && <p role="alert">{error}</p>}
    </li>
  );
}
