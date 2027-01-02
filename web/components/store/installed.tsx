"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { useSession } from "@/components/session";
import { installed, type Install } from "@/lib/store";
import { InstalledRow } from "./installed-row";

/** The apps on this machine. A removed app leaves the list; every other answer replaces its row. */
export function Installed() {
  const { fail } = useSession();
  const [rows, setRows] = useState<Install[] | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(
    () =>
      installed().then(
        (page) => {
          setRows(page.apps);
          setError("");
        },
        (failure: unknown) => setError(fail(failure)),
      ),
    [fail],
  );

  useEffect(() => {
    void load();
  }, [load]);

  function change(row: Install) {
    setRows(
      (before) =>
        before &&
        (row.status === "removed"
          ? before.filter((other) => other.id !== row.id)
          : before.map((other) => (other.id === row.id ? row : other))),
    );
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center gap-2">
        <button className="button-quiet" onClick={() => void load()}>
          Refresh
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
      {!rows && !error && <p role="status">Loading</p>}
      {rows?.length === 0 && (
        <p>
          No app is installed yet. <Link href="/store" className="link">Browse the store</Link>.
        </p>
      )}
      {rows && rows.length > 0 && (
        <ul aria-label="Installed apps" className="flex flex-col gap-3">
          {rows.map((row) => (
            <InstalledRow key={row.id} row={row} onChange={change} />
          ))}
        </ul>
      )}
    </div>
  );
}
