"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { assistantGoogle, disconnectGoogle, type AssistantGoogle, type AssistantGrant } from "@/lib/api";
import { googleNotice } from "@/lib/assistant";
import { useSession } from "../session";
import { GoogleGrant } from "./google-grant";

/** Mail and calendar, which the assistant uses through the owner's Google account. */
export function Google() {
  const { fail } = useSession();
  const router = useRouter();
  const outcome = useSearchParams().get("google");
  // Read once: the address is cleaned below, and the sentence must stay.
  const [notice] = useState(() => googleNotice(outcome));
  const [google, setGoogle] = useState<AssistantGoogle | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const heading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    assistantGoogle().then(setGoogle, (error) => setError(fail(error)));
  }, [fail]);

  useEffect(() => {
    // The address keeps the Google section on show, so the sentence stays on the screen it belongs to.
    if (outcome !== null) router.replace("/assistant?show=google");
  }, [outcome, router]);

  async function disconnect(service: AssistantGrant["service"]) {
    setBusy(true);
    setError("");
    try {
      const grant = await disconnectGoogle(service);
      setGoogle((now) => ({ ...now!, grants: now!.grants.map((item) => (item.service === grant.service ? grant : item)) }));
      // The button that was pressed is gone now, so focus goes to the heading.
      heading.current?.focus();
    } catch (error) {
      setError(fail(error));
    }
    setBusy(false);
  }

  return (
    <section aria-labelledby="google" className="flex flex-col gap-3">
      <h2 id="google" ref={heading} tabIndex={-1} className="text-base focus:outline-none">
        Google
      </h2>
      {notice && (
        <p role={notice.alert ? "alert" : "status"}>
          {notice.text}
        </p>
      )}
      {error && (
        <p role="alert">
          {error}
        </p>
      )}
      {!google && !error && (
        <p role="status">
          Loading
        </p>
      )}
      {google && !google.ready && <p className="text-muted">Google is not set up on this server, so nothing can be connected here.</p>}
      {google && (
        <ul className="list">
          {google.grants.map((grant) => (
            <GoogleGrant key={grant.service} grant={grant} ready={google.ready} busy={busy} onDisconnect={() => disconnect(grant.service)} />
          ))}
        </ul>
      )}
    </section>
  );
}
