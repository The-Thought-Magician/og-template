"use client";

import { useId, useState } from "react";
import { setAiLimits, type AiStatus } from "@/lib/api";
import { readDollars, readRequests } from "@/lib/ai-limit";
import { useSession } from "../session";

// An empty field shows as empty, which means the default.
const text = (value: number | string | null) => (value === null ? "" : String(value));

/** The two limits as fields, what is used today, and the buttons that save them. */
export function LimitForm({ start, assistant }: { start: AiStatus; assistant: boolean }) {
  const { fail } = useSession();
  const ids = useId();
  const [status, setStatus] = useState(start);
  const [requests, setRequests] = useState(text(start.requests_a_day));
  const [dollars, setDollars] = useState(text(start.dollars_a_day));
  const [problems, setProblems] = useState({ requests: "", dollars: "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);

  // Typing again says nothing is saved yet, and clears the alert of the field typed in.
  function typed(problem: { requests?: string; dollars?: string }) {
    setSaved(false);
    setProblems((current) => ({ ...current, ...problem }));
  }

  // Each limit left out of the request goes back to its default, so both are always sent.
  async function send(requestsADay: number | null, dollarsADay: string | null) {
    setBusy(true);
    setError("");
    setSaved(false);
    try {
      const next = await setAiLimits({ requests_a_day: requestsADay, dollars_a_day: dollarsADay });
      setStatus(next);
      setRequests(text(next.requests_a_day));
      setDollars(text(next.dollars_a_day));
      setProblems({ requests: "", dollars: "" });
      setSaved(true);
    } catch (error) {
      setError(fail(error));
    }
    setBusy(false);
  }

  function save(event: React.FormEvent) {
    event.preventDefault();
    const asked = readRequests(requests);
    const money = readDollars(dollars);
    setProblems({ requests: "error" in asked ? asked.error : "", dollars: "error" in money ? money.error : "" });
    if ("error" in asked || "error" in money) return;
    // The dollars are kept as they are for someone who is not the assistant's owner.
    void send(asked.value, assistant ? money.value : status.dollars_a_day);
  }

  return (
    <>
      <p className="mt-2">
        Used today: {status.requests_used_today} requests
        {assistant && `, and $${status.dollars_used_today} of $${status.dollars_allowed_today} for the assistant`}.
      </p>
      <form onSubmit={save} noValidate className="mt-4 flex max-w-sm flex-col gap-4">
        <div className="flex flex-col gap-1">
          <label className="flex flex-col gap-1">
            Requests a day
            <input
              className="input"
              inputMode="numeric"
              value={requests}
              aria-invalid={problems.requests !== ""}
              aria-describedby={`${ids}-requests`}
              onChange={(event) => {
                setRequests(event.target.value);
                typed({ requests: "" });
              }}
            />
          </label>
          <p id={`${ids}-requests`} className="text-sm text-muted">
            {`Empty means the default, ${status.requests_default} a day. 0 means no AI requests today.`}
          </p>
          {problems.requests && <p role="alert">{problems.requests}</p>}
        </div>
        {assistant && (
          <div className="flex flex-col gap-1">
            <label className="flex flex-col gap-1">
              Dollars a day for the assistant
              <input
                className="input"
                inputMode="decimal"
                value={dollars}
                aria-invalid={problems.dollars !== ""}
                aria-describedby={`${ids}-dollars`}
                onChange={(event) => {
                  setDollars(event.target.value);
                  typed({ dollars: "" });
                }}
              />
            </label>
            <p id={`${ids}-dollars`} className="text-sm text-muted">
              {`Empty means the default, $${status.dollars_default} a day. 0 means no assistant spending today.`}
            </p>
            {problems.dollars && <p role="alert">{problems.dollars}</p>}
          </div>
        )}
        <div className="flex flex-wrap gap-3">
          <button className="button" disabled={busy}>
            Save the limits
          </button>
          <button type="button" className="button-quiet" disabled={busy} onClick={() => send(null, assistant ? null : status.dollars_a_day)}>
            Use the default
          </button>
        </div>
        {saved && <p role="status">Saved.</p>}
        {error && <p role="alert">{error}</p>}
      </form>
    </>
  );
}
