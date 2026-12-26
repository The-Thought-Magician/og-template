"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { Time } from "@/components/time";
import { api, request, type ApiError, type User } from "@/lib/api";

export default function Account() {
  const user = useSignedIn();
  return user && <Details user={user} />;
}

function Details({ user }: { user: User }) {
  const { config, setUser, refresh, fail } = useSession();
  const router = useRouter();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [asking, setAsking] = useState(false);
  const [endsAt, setEndsAt] = useState("");
  const [sent, setSent] = useState(false);

  const run = useCallback(
    async (action: () => Promise<void>) => {
      setError("");
      try {
        await action();
      } catch (error) {
        setError(fail(error));
        // A conflict means that the plan shown here is out of date.
        if ((error as ApiError).status === 409) await refresh().catch(fail);
      }
      setBusy(false);
    },
    [fail, refresh],
  );

  // The usage count may be old by now.
  useEffect(() => {
    refresh().catch((error) => setError(fail(error)));
  }, [refresh, fail]);

  function press(action: () => Promise<void>) {
    setBusy(true);
    run(action);
  }

  const pay = () =>
    press(async () => router.push((await api<{ url: string }>("POST", "/api/billing/checkout")).url));

  const cancel = () =>
    press(async () => {
      const { ends_at } = await api<{ ends_at: string }>("POST", "/api/billing/cancel");
      setEndsAt(ends_at);
      setAsking(false);
    });

  const resend = () =>
    press(async () => {
      await request("POST", "/api/auth/confirm/resend");
      setSent(true);
    });

  const signOut = () =>
    press(async () => {
      await api("POST", "/api/auth/logout");
      setUser(null);
    });

  return (
    <Page title="Account">
      <dl className="panel mt-6 grid grid-cols-[auto_1fr] gap-x-6 gap-y-2">
        <dt className="text-muted">Email</dt>
        <dd>{user.email}</dd>
        <dt className="text-muted">Plan</dt>
        <dd>{user.plan === "pro" ? "Pro" : "Free"}</dd>
        <dt className="text-muted">Used today</dt>
        <dd>
          {user.used_today} of {user.daily_limit}
        </dd>
      </dl>
      {!user.email_confirmed && (
        <div className="mt-6">
          <p className="mb-2">Your email is not confirmed yet.</p>
          <button className="button-quiet" disabled={busy} onClick={resend}>
            Send the email again
          </button>
          {sent && <p role="status" className="mt-2">Sent. Look in your inbox.</p>}
        </div>
      )}
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {!config.payments && <p className="mt-6">Payments are not set up.</p>}
      <div className="mt-6 flex flex-col gap-6">
        {config.payments && user.plan === "free" && (
          <button className="button self-start" disabled={busy} onClick={pay}>
            Upgrade to Pro
          </button>
        )}
        {config.payments && user.plan === "free" && (
          <div>
            <p className="mb-2">Paid already? It can take a minute to show here.</p>
            <button className="button-quiet" disabled={busy} onClick={() => press(refresh)}>
              Refresh
            </button>
          </div>
        )}
        {config.payments && user.plan === "pro" && (
          <div>
            {endsAt ? (
              <p role="status">
                Your subscription is cancelled. You keep Pro until <Time at={endsAt} />.
              </p>
            ) : asking ? (
              <>
                <p className="mb-2">Cancel your subscription? You keep Pro until the end of the period you paid for.</p>
                <div className="flex flex-wrap gap-3">
                  <button className="button" disabled={busy} onClick={cancel}>
                    Yes, cancel
                  </button>
                  <button className="button-quiet" disabled={busy} onClick={() => setAsking(false)}>
                    Keep Pro
                  </button>
                </div>
              </>
            ) : (
              <button className="button-quiet" disabled={busy} onClick={() => setAsking(true)}>
                Cancel subscription
              </button>
            )}
          </div>
        )}
      </div>
      <div className="mt-10 border-t border-border pt-6">
        <button className="button-quiet" disabled={busy} onClick={signOut}>
          Sign out
        </button>
      </div>
    </Page>
  );
}
