"use client";

import { useState } from "react";
import { useSession } from "@/components/session";
import { api, type ApiError } from "@/lib/api";
import { useFragmentToken, useIsClient } from "@/lib/fragment-token";

/** The link in an automation's email. It stops that automation's emails to this address; nobody signs in here. */
export default function StopPage() {
  const ready = useIsClient();
  const { config } = useSession();
  return (
    <div className="mx-auto max-w-xl px-4 py-10">
      <title>{`Stop emails · ${config.app_name}`}</title>
      <h1 tabIndex={-1}>Stop these emails?</h1>
      {ready && <Stopping />}
    </div>
  );
}

/** The token comes from the address after #, which is taken out of the address at once, so that it stays out of the history. */
function Stopping() {
  const { fail } = useSession();
  const token = useFragmentToken();
  const [stopped, setStopped] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function stop() {
    setBusy(true);
    setError("");
    try {
      await api("POST", "/api/automation-stops", { token });
      setStopped(true);
    } catch (failure) {
      setError((failure as ApiError).status === 404 ? "This link is not valid any more." : fail(failure));
    }
    setBusy(false);
  }

  if (!token)
    return (
      <p role="alert" className="mt-4">
        This page needs the link from the email.
      </p>
    );
  return (
    <>
      {!stopped && (
        <>
          <p className="mt-4">This stops the emails of one automation to this address. Other emails stay as they are.</p>
          <button type="button" className="button mt-6" disabled={busy} onClick={stop}>
            Stop these emails
          </button>
        </>
      )}
      {stopped && (
        <p role="status" className="mt-4">
          These emails are stopped. You will not get more from this automation at this address.
        </p>
      )}
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
    </>
  );
}
