"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { useSession } from "@/components/session";
import { Talk } from "@/components/talk";
import { cataloguePage, GROUPS, type StoreApp } from "@/lib/store";
import { AppCard } from "./app-card";

type Filter = { group: string; q: string };
const ALL: Filter = { group: "", q: "" };

/** The apps, filtered by group and by a search. The search applies when the form is sent, and "Show more" adds the next page. */
export function Catalogue() {
  const { fail } = useSession();
  const [filter, setFilter] = useState<Filter>(ALL);
  const [typed, setTyped] = useState("");
  const [apps, setApps] = useState<StoreApp[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [next, setNext] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    cataloguePage(filter, null).then(
      (page) => {
        if (!live) return;
        setApps(page.apps);
        setNext(page.next);
        setLoaded(true);
      },
      (failure) => {
        if (live) setError(fail(failure));
      },
    );
    return () => {
      live = false;
    };
  }, [filter, fail]);

  const load = useCallback(async () => {
    setBusy(true);
    setError("");
    try {
      const page = await cataloguePage(filter, next);
      setApps((before) => [...before, ...page.apps]);
      setNext(page.next);
    } catch (failure) {
      setError(fail(failure));
    } finally {
      setBusy(false);
    }
  }, [filter, next, fail]);

  function show(wanted: Filter) {
    setApps([]);
    setNext(null);
    setLoaded(false);
    setError("");
    setFilter(wanted);
  }

  function search(event: FormEvent) {
    event.preventDefault();
    show({ group: filter.group, q: typed.trim() });
  }

  return (
    <div className="flex flex-col gap-5">
      <form role="search" aria-label="Find an app" onSubmit={search} className="flex flex-wrap items-end gap-3">
        <label className="flex min-w-0 w-full flex-col gap-1 sm:flex-1">
          Search the apps
          <input className="input" type="search" maxLength={80} value={typed} onChange={(event) => setTyped(event.target.value)} />
          <Talk />
        </label>
        <label className="flex flex-col gap-1">
          Group
          <select
            className="input w-auto"
            value={filter.group}
            onChange={(event) => show({ group: event.target.value, q: filter.q })}
          >
            <option value="">All groups</option>
            {GROUPS.map((group) => (
              <option key={group.key} value={group.key}>
                {group.label}
              </option>
            ))}
          </select>
        </label>
        <button className="button-quiet">Search</button>
      </form>

      {error && <p role="alert">{error}</p>}
      {!loaded && !error && <p role="status">Loading</p>}
      {loaded && apps.length === 0 && <p>No app matches. Try another word or another group.</p>}
      {apps.length > 0 && (
        <ul aria-label="Apps" className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {apps.map((app) => (
            <AppCard key={app.slug} app={app} />
          ))}
        </ul>
      )}
      {next && (
        <button className="button-quiet self-start" onClick={load} disabled={busy}>
          Show more
        </button>
      )}
    </div>
  );
}
