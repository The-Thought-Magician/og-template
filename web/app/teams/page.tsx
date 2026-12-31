"use client";

import Link from "next/link";
import { notFound, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { api, type TeamSummary } from "@/lib/api";
import { roleName } from "@/lib/roles";
import { Talk } from "@/components/talk";

export default function Teams() {
  const user = useSignedIn();
  if (!useSession().config.teams) notFound();
  return user && <Overview />;
}

function Overview() {
  const { fail } = useSession();
  const router = useRouter();
  const [teams, setTeams] = useState<TeamSummary[] | null>(null);
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api<TeamSummary[]>("GET", "/api/teams").then(setTeams, (error) => setError(fail(error)));
  }, [fail]);

  async function make(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const team = await api<TeamSummary>("POST", "/api/teams", { name });
      router.push(`/teams/${team.id}`);
    } catch (error) {
      setError(fail(error));
      setBusy(false);
    }
  }

  return (
    <Page title="Teams">
      <form onSubmit={make} className="panel mt-6 flex max-w-sm flex-col gap-4">
        <label className="flex flex-col gap-1">
          Team name
          <input className="input" required maxLength={80} value={name} onChange={(e) => setName(e.target.value)} />
          <Talk />
        </label>
        <button className="button self-start" disabled={busy}>
          Make the team
        </button>
      </form>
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
      {teams?.length === 0 && <p className="mt-6">No teams yet. Make one to work with others.</p>}
      {teams && teams.length > 0 && (
        <ul className="mt-6 divide-y divide-border">
          {teams.map((team) => (
            <li key={team.id} className="flex flex-wrap items-center justify-between gap-x-6 py-2">
              <Link href={`/teams/${team.id}`} className="link inline-flex min-h-11 min-w-0 items-center">
                {team.name}
              </Link>
              <span className="text-sm text-muted">
                {roleName(team.role)}
                {team.pro && ", Pro"}
              </span>
            </li>
          ))}
        </ul>
      )}
    </Page>
  );
}
