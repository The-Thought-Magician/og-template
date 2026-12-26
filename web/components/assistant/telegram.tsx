"use client";

import { useState } from "react";
import { api, type Overview } from "@/lib/api";
import { useSession } from "../session";
import type { Act } from "./act";

export function Telegram({ telegram, busy, act }: { telegram: Overview["telegram"]; busy: boolean; act: Act }) {
  const { fail } = useSession();
  const [code, setCode] = useState("");
  const [error, setError] = useState("");

  async function link() {
    setError("");
    try {
      setCode((await api<{ code: string }>("POST", "/api/assistant/telegram/code")).code);
    } catch (error) {
      setError(fail(error));
    }
  }

  return (
    <section aria-labelledby="telegram" className="mt-10">
      <h2 id="telegram">Telegram</h2>
      <p className="mt-2">{telegram.linked ? "An account is linked." : "No account is linked."}</p>
      {!telegram.configured && <p className="mt-2 text-muted">The bot token is not set. See docs/assistant.md.</p>}
      {code && (
        <p role="status" className="mt-2">
          Send this to your bot within 10 minutes: <code className="font-medium">/start {code}</code>
        </p>
      )}
      {error && (
        <p role="alert" className="mt-2">
          {error}
        </p>
      )}
      <div className="mt-3 flex flex-wrap gap-3">
        <button className="button-quiet" disabled={busy} onClick={link}>
          Get a link code
        </button>
        {telegram.linked && (
          <button className="button-quiet" disabled={busy} onClick={() => act("telegram/unlink")}>
            Unlink
          </button>
        )}
      </div>
    </section>
  );
}
