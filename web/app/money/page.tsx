"use client";

import Link from "next/link";
import { notFound } from "next/navigation";
import { useEffect, useState } from "react";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { TeamLedgers } from "@/components/money/team-ledgers";
import { api, type ApiError, type TeamSummary } from "@/lib/api";

export default function Money() {
  const user = useSignedIn();
  if (!useSession().config.money) notFound();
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
    <Page title="Money" wide>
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
          You have no team yet. <Link href="/teams" className="link">Make a team</Link> to start a ledger.
        </p>
      )}
      {teams?.map((team) => <TeamLedgers key={team.id} team={team} />)}
    </Page>
  );
}
