"use client";

import { notFound } from "next/navigation";
import { useEffect, useState } from "react";
import { Page } from "@/components/page";
import { TeamForms } from "@/components/forms-app/team-forms";
import { useSession, useSignedIn } from "@/components/session";
import { api, type ApiError, type TeamSummary } from "@/lib/api";

export default function Forms() {
  const user = useSignedIn();
  if (!useSession().config.forms_app) notFound();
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
    <Page title="Forms" wide>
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
      {teams?.length === 0 && <p>You have no team yet. Make a team first, then a form goes in it.</p>}
      <div className="grid gap-10">{teams?.map((team) => <TeamForms key={team.id} team={team} />)}</div>
    </Page>
  );
}
