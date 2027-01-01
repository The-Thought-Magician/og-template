"use client";

import Link from "next/link";
import { useState } from "react";
import { PublicPage } from "@/components/public-page";
import { useSession } from "@/components/session";
import { api } from "@/lib/api";
import { useFragmentToken, useIsClient } from "@/lib/fragment-token";

export default function Reset() {
  const ready = useIsClient();
  return <PublicPage title="Reset your password">{ready && <ResetForm />}</PublicPage>;
}

function ResetForm() {
  const token = useFragmentToken();
  const { refresh, fail } = useSession();
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);

  async function save(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      await api<void>("POST", "/api/auth/reset", { token, password });
      setDone(true);
      // The API ended every session of the account, including this one.
      await refresh().catch(fail);
    } catch (error) {
      setError((error as Error).message);
      setBusy(false);
    }
  }

  return (
    <>
      {token === null ? (
        <p>
          This link is not complete. <Link href="/forgot" className="underline underline-offset-4">Ask for a new one</Link>.
        </p>
      ) : done ? (
        <p role="status">
          Your password is changed. <Link href="/login" className="underline underline-offset-4">Log in</Link> with the new one.
        </p>
      ) : (
        <form onSubmit={save} className="panel flex flex-col gap-4">
          <div className="flex flex-col gap-1">
            <label className="field">
              New password
              <input
                className="input"
                type="password"
                autoComplete="new-password"
                required
                minLength={8}
                maxLength={128}
                aria-describedby="password-hint"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </label>
            <p id="password-hint" className="text-sm text-muted">
              At least 8 characters
            </p>
          </div>
          {error && <p role="alert">{error}</p>}
          <button className="button w-full" disabled={busy}>
            Save the password
          </button>
        </form>
      )}
    </>
  );
}
