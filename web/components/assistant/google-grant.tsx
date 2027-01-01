"use client";

import { connectGoogleUrl, type AssistantGrant } from "@/lib/api";
import { ALLOWS } from "@/lib/assistant";
import { Ask } from "../ask";

const NAMES = { mail: "Mail", calendar: "Calendar" } as const;

/** One Google connection: what it allows, where it stands, and the buttons that change it. */
export function GoogleGrant({ grant, ready, busy, onDisconnect }: { grant: AssistantGrant; ready: boolean; busy: boolean; onDisconnect: () => void }) {
  const name = NAMES[grant.service];
  const canConnect = ready && (!grant.connected || grant.gone);
  const status = grant.gone
    ? "Google no longer accepts this connection. Connect again."
    : grant.connected
      ? "Connected."
      : "Not connected.";
  return (
    <li className="flex flex-col gap-2 p-3">
      <h3 className="text-base">{name}</h3>
      <p>{ALLOWS[grant.service]}</p>
      <p className="font-medium">{status}</p>
      <div className="flex flex-wrap items-start gap-3">
        {canConnect && (
          // A plain link: the start route answers with a redirect to Google.
          <a className="button" href={connectGoogleUrl(grant.service)}>
            {grant.connected ? "Connect again" : "Connect"}
          </a>
        )}
        {grant.connected && (
          <Ask
            label="Disconnect"
            name={`Disconnect ${name.toLowerCase()}`}
            question={`Disconnect ${name.toLowerCase()}? The assistant stops using it, and Google is asked to end the connection too.`}
            yes="Yes, disconnect"
            no="Keep it connected"
            disabled={busy}
            onYes={onDisconnect}
          />
        )}
      </div>
    </li>
  );
}
