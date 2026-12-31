"use client";

import { useState } from "react";
import { Ask } from "@/components/ask";
import { useSession } from "@/components/session";
import { api, type FormLink, type TableForm } from "@/lib/api";

const LIMIT_MAX = 100_000;

/** The public link of a form, shown once, and its daily limit of answers. Only an owner sees it. */
export function FormShare({ form, onChange }: { form: TableForm; onChange: () => void }) {
  const { fail } = useSession();
  const [link, setLink] = useState("");
  const [copied, setCopied] = useState("");
  const [limit, setLimit] = useState(String(form.daily_limit));
  const [news, setNews] = useState("");
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const limitValue = Number(limit);
  const limitOk = limit.trim() !== "" && Number.isInteger(limitValue) && limitValue >= 0 && limitValue <= LIMIT_MAX;

  /** Runs one change and says `done`, or the sentence why it failed. True when it worked. */
  async function run(change: () => Promise<unknown>, done: string): Promise<boolean> {
    setBusy(true);
    setNews("");
    setProblem("");
    try {
      await change();
      setNews(done);
      onChange();
      return true;
    } catch (failure) {
      setProblem(fail(failure));
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function make() {
    setCopied("");
    await run(async () => {
      setLink((await api<FormLink>("POST", `/api/forms/${form.id}/share`)).link);
    }, form.shared ? "Made a new link. The old one no longer works." : "Made the link.");
  }

  async function stop() {
    // The link stays on the page when the stop fails: it still works.
    if (await run(() => api("DELETE", `/api/forms/${form.id}/share`), "Stopped the public link.")) setLink("");
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(link);
      setCopied("Copied.");
    } catch {
      setCopied("Could not copy. Select the link and copy it yourself.");
    }
  }

  return (
    <div className="panel flex max-w-2xl flex-col gap-4 p-4">
      {link && (
        <div className="flex flex-col gap-3">
          <label className="flex flex-col gap-1">
            Public link to this form
            <input className="input" readOnly value={link} onFocus={(event) => event.target.select()} />
          </label>
          <p className="text-sm text-muted">The link is shown only now.</p>
          <button type="button" className="button-quiet self-start" onClick={copy}>
            Copy the link
          </button>
          {copied && <p role="status">{copied}</p>}
        </div>
      )}
      {form.shared ? (
        <>
          <p>The public link is on. Its address is not shown again.</p>
          <div>
            <button type="button" className="button" disabled={busy} onClick={make}>
              Make a new link
            </button>
          </div>
          <p className="text-sm text-muted">The old link stops working.</p>
          <Ask
            label="Stop the public link"
            question={`Stop the public link to ${form.title}? Its link stops working.`}
            yes="Yes, stop"
            no="Keep the link"
            disabled={busy}
            onYes={stop}
          />
        </>
      ) : (
        <div>
          <button type="button" className="button" disabled={busy} onClick={make}>
            Make the public link
          </button>
        </div>
      )}
      <form
        aria-label="Answers a day"
        className="flex flex-wrap items-end gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          void run(() => api("POST", `/api/forms/${form.id}/limit`, { daily_limit: limitValue }), `The form takes ${limitValue} answers a day.`);
        }}
      >
        <label className="flex flex-col gap-1">
          Answers a day, most
          <input type="number" className="input w-32" min={0} max={LIMIT_MAX} step={1} required value={limit} onChange={(event) => setLimit(event.target.value)} />
        </label>
        <button className="button-quiet" disabled={busy || !limitOk}>
          Save the limit
        </button>
      </form>
      <p className="text-sm text-muted">Each email address has its own daily limit too. Nothing is kept of an address but a hash.</p>
      {news && <p role="status">{news}</p>}
      {problem && <p role="alert">{problem}</p>}
    </div>
  );
}
