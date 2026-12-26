"use client";

import Link from "next/link";
import { useState } from "react";
import { Page } from "@/components/page";
import { useSession } from "@/components/session";
import { ApiError, api } from "@/lib/api";
import { useFragmentToken, useIsClient } from "@/lib/fragment-token";

export default function Confirm() {
  const ready = useIsClient();
  return <Page title="Confirm your email">{ready && <ConfirmForm />}</Page>;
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
        <p className="mt-6 max-w-sm">
          This link is not complete. Ask for a new one on the <Link href="/account" className="link">account page</Link>.
        </p>
      ) : done ? (
        <>
          <p role="status" className="mt-6">
            Your email is confirmed.
          </p>
          <Link href="/" className="link mt-4">
            Go to the home page
          </Link>
        </>
      ) : (
        token && (
          <div className="panel mt-6 flex max-w-sm flex-col gap-4">
            {error && <p role="alert">{error.message}</p>}
            {error?.status === 400 && <p>If you are signed in, you can ask for a new one on the account page.</p>}
            <button className="button self-start" disabled={busy} onClick={confirm}>
              Confirm my email
            </button>
          </div>
        )
      )}
    </>
  );
}
