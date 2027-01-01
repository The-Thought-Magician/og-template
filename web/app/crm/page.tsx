"use client";

import Link from "next/link";
import { notFound } from "next/navigation";
import { useEffect, useState } from "react";
import { MakeCrm } from "@/components/crm/make-crm";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { api, type ApiError, crmApi, type Crm, type TeamSummary } from "@/lib/api";

export default function Crms() {
  const user = useSignedIn();
  if (!useSession().config.crm) notFound();
  return user && <Overview />;
}

function Overview() {
  const { fail } = useSession();
  const [teams, setTeams] = useState<TeamSummary[] | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    api<TeamSummary[]>("GET", "/api/teams").then(setTeams, (failure: ApiError) => setError(fail(failure)));
  }, [fail]);

  return (
    <Page title="CRM" wide>
      {error && (
        <p role="alert">
          {error}
        </p>
      )}
      {!teams && !error && (
        <p role="status">
          Loading
        </p>
      )}
      {teams?.length === 0 && (
        <p>
          You have no team yet. <Link href="/teams" className="link">Make a team</Link> to start a CRM.
        </p>
      )}
      {teams?.map((team) => <TeamCrms key={team.id} team={team} />)}
    </Page>
  );
}

/** One team's CRMs and a form for a new one. A failure stays in this team. */
function TeamCrms({ team }: { team: TeamSummary }) {
  const { fail } = useSession();
  const [crms, setCrms] = useState<Crm[] | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    crmApi.list(team.id).then(setCrms, (failure: ApiError) => setError(fail(failure)));
  }, [team.id, fail]);

  return (
    <section aria-label={team.name} className="mt-8 flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-base">{team.name}</h2>
        {team.role !== "viewer" && <MakeCrm team={team} />}
      </div>
      {error && (
        <p role="alert">
          {error}
        </p>
      )}
      {!crms && !error && (
        <p role="status">
          Loading
        </p>
      )}
      {crms?.length === 0 && (
        <p className="text-muted">
          No CRM yet. {team.role === "viewer" ? "Ask a member to make one." : "Use New CRM to start."}
        </p>
      )}
      {crms && crms.length > 0 && (
        <ul className="list">
          {crms.map((crm) => (
            <li key={crm.id}>
              <Link href={`/crm/${crm.id}`} className="list-row">
                <span className="min-w-0 flex-1 truncate font-medium">{crm.title}</span>
                <span className="text-xs text-muted">{crm.currency}</span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
