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
    if (outcome !== null) router.replace("/assistant");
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
    <section aria-labelledby="google" className="mt-10">
      <h2 id="google" ref={heading} tabIndex={-1}>
        Google
      </h2>
      {notice && (
        <p role={notice.alert ? "alert" : "status"} className="mt-3">
          {notice.text}
        </p>
      )}
      {error && (
        <p role="alert" className="mt-3">
          {error}
        </p>
      )}
      {!google && !error && (
        <p role="status" className="mt-2">
          Loading
        </p>
      )}
      {google && !google.ready && <p className="mt-2 text-muted">Google is not set up on this server, so nothing can be connected here.</p>}
      {google && (
        <ul className="mt-3 flex flex-col gap-4">
          {google.grants.map((grant) => (
            <GoogleGrant key={grant.service} grant={grant} ready={google.ready} busy={busy} onDisconnect={() => disconnect(grant.service)} />
          ))}
        </ul>
      )}
    </section>
  );
}
