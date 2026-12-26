"use client";

import Link from "next/link";
import { notFound, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { Page } from "@/components/page";
import { useSession } from "@/components/session";
import { api, type ApiError, type TeamSummary } from "@/lib/api";
import { useFragmentToken, useIsClient } from "@/lib/fragment-token";
import { dropInvite, keepInvite, pendingInvite } from "@/lib/invite";

// The answers after which this link cannot be used as things stand, with what to do next.
const NEXT: Record<number, string> = {
  400: "Ask a team owner for a new link.",
  403: "Sign out on the account page, then open the link again.",
  409: "Ask a team owner to make room, then open the link again.",
};

export default function Invite() {
  const ready = useIsClient();
  if (!useSession().config.teams) notFound();
  return <Page title="Join a team">{ready && <Join />}</Page>;
}

function Join() {
  const fragment = useFragmentToken();
  const [token] = useState(() => fragment ?? pendingInvite());
  const { user, fail } = useSession();
  const router = useRouter();
  const [error, setError] = useState("");
  const [next, setNext] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (fragment) keepInvite(fragment);
  }, [fragment]);

  function notNow() {
    dropInvite();
    router.push("/");
  }
  const later = (
    <button className="button-quiet self-start" disabled={busy} onClick={notNow}>
      Not now
    </button>
  );

  async function join() {
    setBusy(true);
    setError("");
    try {
      const team = await api<TeamSummary>("POST", "/api/teams/invites/accept", { token });
      dropInvite();
      router.push(`/teams/${team.id}`);
    } catch (error) {
      const { status } = error as ApiError;
      if (NEXT[status]) {
        dropInvite();
        setNext(NEXT[status]);
      }
      setError(fail(error));
      setBusy(false);
    }
  }

  if (token === null)
    return <p className="mt-6 max-w-sm">This link is not complete. Ask a team owner for a new one.</p>;
  if (!user)
    return (
      <div className="panel mt-6 flex max-w-sm flex-col gap-4">
        <p>Sign in or create an account with the email address that was invited.</p>
        <div className="flex flex-wrap gap-3">
          <Link href="/login" className="button">
            Log in
          </Link>
          <Link href="/signup" className="button-quiet">
            Sign up
          </Link>
        </div>
        {later}
      </div>
    );
  return (
    <div className="panel mt-6 flex max-w-sm flex-col gap-4">
      {error && <p role="alert">{error}</p>}
      {next ? (
        <p>{next}</p>
      ) : (
        <>
          <p>You are signed in as {user.email}.</p>
          <button className="button self-start" disabled={busy} onClick={join}>
            Join the team
          </button>
          {later}
        </>
      )}
    </div>
  );
}
