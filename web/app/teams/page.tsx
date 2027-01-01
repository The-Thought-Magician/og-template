"use client";

import Link from "next/link";
import { notFound, useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { Empty } from "@/components/empty";
import { Icon } from "@/components/icon";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { SidePanel } from "@/components/side-panel";
import { Talk } from "@/components/talk";
import { api, type TeamSummary } from "@/lib/api";
import { roleName } from "@/lib/roles";

export default function Teams() {
  const user = useSignedIn();
  if (!useSession().config.teams) notFound();
  return user && <Overview />;
}

function Overview() {
  const { fail } = useSession();
  const [teams, setTeams] = useState<TeamSummary[] | null>(null);
  const [query, setQuery] = useState("");
  const [making, setMaking] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    api<TeamSummary[]>("GET", "/api/teams").then(setTeams, (error) => setError(fail(error)));
  }, [fail]);

  // Names match whatever their capitals, so "crew" finds "Crew".
  const wanted = query.trim().toLowerCase();
  const shown = teams?.filter((team) => team.name.toLowerCase().includes(wanted)) ?? [];

  return (
    <Page
      wide
      title="Teams"
      actions={
        <button type="button" className="button" onClick={() => setMaking(true)}>
          <Icon name="plus" />
          New team
        </button>
      }
    >
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {!teams && !error && (
        <p role="status" className="mt-6">
          Loading
        </p>
      )}
      {teams?.length === 0 && <Empty icon="users" title="No teams yet. Make one to work with others." />}
      {teams && teams.length > 0 && (
        <>
          <div className="relative max-w-xs">
            <Icon name="search" className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted" />
            <input
              type="search"
              aria-label="Search teams"
              placeholder="Search teams"
              className="input pl-9"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            <Talk />
          </div>
          {shown.length === 0 && <p className="mt-4 text-muted">No team has that name.</p>}
          {shown.length > 0 && (
            <ul className="list mt-4">
              {shown.map((team) => (
                <li key={team.id}>
                  <Link href={`/teams/${team.id}`} className="list-row">
                    <span className="min-w-0 flex-1 truncate font-medium">{team.name}</span>
                    <span className="badge">{roleName(team.role)}</span>
                    {team.pro && <span className="badge">Pro</span>}
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      <SidePanel title="New team" open={making} onClose={() => setMaking(false)}>
        <MakeTeam />
      </SidePanel>
    </Page>
  );
}

/** The form that makes a team. A failure stays in the panel; a team that is made opens on its own page. */
function MakeTeam() {
  const { fail } = useSession();
  const router = useRouter();
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const box = useRef<HTMLInputElement>(null);

  // The panel opens in a layout effect, so the name box takes focus after it, not the close button.
  useEffect(() => {
    box.current?.focus();
  }, []);

  async function make(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const team = await api<TeamSummary>("POST", "/api/teams", { name });
      router.push(`/teams/${team.id}`);
    } catch (failure) {
      setError(fail(failure));
      setBusy(false);
    }
  }

  return (
    <form onSubmit={make} className="flex flex-col gap-4">
      <label className="field">
        Team name
        <input ref={box} className="input" required maxLength={80} value={name} onChange={(e) => setName(e.target.value)} />
        <Talk />
      </label>
      {error && <p role="alert">{error}</p>}
      <button className="button self-start" disabled={busy}>
        Make the team
      </button>
    </form>
  );
}
