"use client";

import { useState } from "react";
import { PublicPage } from "@/components/public-page";
import { useSession } from "@/components/session";
import { api, type ApiError } from "@/lib/api";
import { useFragmentToken, useIsClient } from "@/lib/fragment-token";

/** The link in an automation's email. It stops that automation's emails to this address; nobody signs in here. */
export default function StopPage() {
  const ready = useIsClient();
  return <PublicPage title="Stop these emails?">{ready && <Stopping />}</PublicPage>;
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
    return <p role="alert">This page needs the link from the email.</p>;
  return (
    <>
      {!stopped && (
        <>
          <p>This stops the emails of one automation to this address. Other emails stay as they are.</p>
          <button type="button" className="button w-full" disabled={busy} onClick={stop}>
            Stop these emails
          </button>
        </>
      )}
      {stopped && <p role="status">These emails are stopped. You will not get more from this automation at this address.</p>}
      {error && <p role="alert">{error}</p>}
    </>
  );
}
