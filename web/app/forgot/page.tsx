"use client";

import { useState } from "react";
import { PublicPage } from "@/components/public-page";
import { request } from "@/lib/api";

export default function Forgot() {
  const [email, setEmail] = useState("");
  const [sent, setSent] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function send(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      await request("POST", "/api/auth/forgot", { email });
      setSent(email);
    } catch (error) {
      setError((error as Error).message);
      setBusy(false);
    }
  }

  return (
    <PublicPage title="Forgot your password">
      {sent ? (
        <p role="status">
          If there is an account for {sent}, a link is on its way. It works for one hour.
        </p>
      ) : (
        <form onSubmit={send} className="panel flex flex-col gap-4">
          <label className="field">
            Email
            <input className="input" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
          </label>
          {error && <p role="alert">{error}</p>}
          <button className="button w-full" disabled={busy}>
            Send the link
          </button>
        </form>
      )}
    </PublicPage>
  );
}
