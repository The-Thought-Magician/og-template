"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { api, type ApiError, type User } from "@/lib/api";

export default function Account() {
  const user = useSignedIn();
  return user && <Details user={user} />;
}

function Details({ user }: { user: User }) {
  const { config, setUser, refresh, fail } = useSession();
  const router = useRouter();
  const confirming = useSearchParams().get("checkout") === "success" && user.plan === "free";
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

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

  const pay = (kind: "checkout" | "portal") =>
    press(async () => router.push((await api<{ url: string }>("POST", `/api/billing/${kind}`)).url));

  const signOut = () =>
    press(async () => {
      await api("POST", "/api/auth/logout");
      setUser(null);
    });

  return (
    <Page title="Account">
      <dl className="mt-6 grid grid-cols-[auto_1fr] gap-x-6 gap-y-2">
        <dt className="text-muted">Email</dt>
        <dd>{user.email}</dd>
        <dt className="text-muted">Plan</dt>
        <dd>{user.plan === "pro" ? "Pro" : "Free"}</dd>
        <dt className="text-muted">Used today</dt>
        <dd>
          {user.used_today} of {user.daily_limit}
        </dd>
      </dl>
      {confirming && (
        <div className="mt-6">
          <p role="status" className="mb-2">
            Your payment is being confirmed.
          </p>
          <button className="button-quiet" disabled={busy} onClick={() => press(refresh)}>
            Refresh
          </button>
        </div>
      )}
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {!config.payments && <p className="mt-6">Payments are not set up.</p>}
      <div className="mt-6 flex flex-wrap gap-3">
        {config.payments &&
          (user.plan === "pro" ? (
            <button className="button" disabled={busy} onClick={() => pay("portal")}>
              Manage subscription
            </button>
          ) : (
            <button className="button" disabled={busy} onClick={() => pay("checkout")}>
              Upgrade to Pro
            </button>
          ))}
        <button className="button-quiet" disabled={busy} onClick={signOut}>
          Sign out
        </button>
      </div>
    </Page>
  );
}
