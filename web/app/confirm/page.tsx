"use client";

import Link from "next/link";
import { useState } from "react";
import { PublicPage, QUIET_LINK } from "@/components/public-page";
import { useSession } from "@/components/session";
import { ApiError, api } from "@/lib/api";
import { useFragmentToken, useIsClient } from "@/lib/fragment-token";

export default function Confirm() {
  const ready = useIsClient();
  return <PublicPage title="Confirm your email">{ready && <ConfirmForm />}</PublicPage>;
}

function ConfirmForm() {
  const token = useFragmentToken();
  const { refresh, fail } = useSession();
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      await api<void>("POST", "/api/auth/confirm", { token });
      setDone(true);
      await refresh().catch(fail);
    } catch (error) {
      setError(error as ApiError);
      setBusy(false);
    }
  }

  return (
    <>
      {token === null ? (
        <p>
          This link is not complete. Ask for a new one on the <Link href="/account" className="underline underline-offset-4">account page</Link>.
        </p>
      ) : done ? (
        <>
          <p role="status">Your email is confirmed.</p>
          <Link href="/" className={QUIET_LINK}>
            Go to the home page
          </Link>
        </>
      ) : (
        <div className="panel flex flex-col gap-4">
          {error && <p role="alert">{error.message}</p>}
          {error?.status === 400 && <p>If you are signed in, you can ask for a new one on the account page.</p>}
          <button className="button self-start" disabled={busy} onClick={confirm}>
            Confirm my email
          </button>
        </div>
      )}
    </>
  );
}
