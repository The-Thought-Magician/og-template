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
    <Page title="CRM">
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
      {teams?.length === 0 && (
        <p className="mt-6">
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
    <section aria-label={team.name} className="mt-10">
      <h2>{team.name}</h2>
      {error && (
        <p role="alert" className="mt-2">
          {error}
        </p>
      )}
      {!crms && !error && (
        <p role="status" className="mt-2">
          Loading
        </p>
      )}
      {crms?.length === 0 && (
        <p className="mt-2">
          No CRM yet. {team.role === "viewer" ? "Ask a member to make one." : "Make one below to start."}
        </p>
      )}
      {crms && crms.length > 0 && (
        <ul className="mt-2 divide-y divide-border">
          {crms.map((crm) => (
            <li key={crm.id} className="py-2">
              <Link href={`/crm/${crm.id}`} className="link">
                {crm.title}
              </Link>{" "}
              <span className="text-sm text-muted">{crm.currency}</span>
            </li>
          ))}
        </ul>
      )}
      {team.role !== "viewer" && <MakeCrm team={team} />}
    </section>
  );
}
