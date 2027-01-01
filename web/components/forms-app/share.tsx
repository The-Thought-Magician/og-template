"use client";

import { useId, useState } from "react";
import { QrCode } from "@/components/forms-app/qr-code";
import { useSession } from "@/components/session";
import { type FormApp, type FormLink, formApps } from "@/lib/api";

/** The public link of a form, shown once, with its QR code, and the text that puts the form in another site's page. */
export function Share({ form, sites }: { form: FormApp; sites: string[] }) {
  const { fail } = useSession();
  const id = useId();
  const [shared, setShared] = useState(form.shared);
  const [made, setMade] = useState<FormLink | null>(null);
  const [busy, setBusy] = useState(false);
  const [news, setNews] = useState("");
  const [problem, setProblem] = useState("");

  async function run(change: () => Promise<void>, done: string) {
    setBusy(true);
    setNews("");
    setProblem("");
    try {
      await change();
      setNews(done);
    } catch (failure) {
      setProblem(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  function make() {
    return run(async () => {
      setMade(await formApps.share(form.id));
      setShared(true);
    }, shared ? "Made a new link. The old one no longer works." : "Made the link.");
  }

  function take() {
    return run(async () => {
      await formApps.unshare(form.id);
      setShared(false);
      setMade(null);
    }, "Took the link away.");
  }

  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      setNews("Copied.");
    } catch {
      setProblem("Could not copy. Select the text and copy it yourself.");
    }
  }

  // The token sits in the fragment, which no server sees, so the page that frames the form gets it from its own address.
  const embed = made?.embed ? `<iframe src="${made.embed}#token=${new URL(made.link).hash.slice("#token=".length)}" width="100%" height="700" title="${form.title}"></iframe>` : null;

  return (
    <section aria-labelledby={`${id}-heading`} className="grid gap-6">
      <h2 id={`${id}-heading`} className="text-lg font-medium">
        Share the form
      </h2>
      <p>{shared ? "The form has a public link." : "The form has no public link yet."}</p>
      <div className="flex flex-wrap gap-3">
        <button type="button" className="button" disabled={busy} onClick={() => void make()}>
          {shared ? "Make a new link" : "Make the link"}
        </button>
        {shared && (
          <button type="button" className="button-quiet" disabled={busy} onClick={() => void take()}>
            Take the link away
          </button>
        )}
      </div>
      {made && (
        <div className="grid gap-4">
          <label htmlFor={`${id}-link`}>Public link to this form. It is shown only now.</label>
          <input id={`${id}-link`} className="input" readOnly value={made.link} onFocus={(event) => event.target.select()} />
          <div>
            <button type="button" className="button-quiet" onClick={() => void copy(made.link)}>
              Copy the link
            </button>
          </div>
          <QrCode text={made.link} />
          {sites.length === 0 && <p className="text-muted">To show the form in another site&apos;s page, list the sites in Settings first.</p>}
          {embed && sites.length > 0 && (
            <div className="grid gap-2">
              <label htmlFor={`${id}-embed`}>Text to put in another site&apos;s page</label>
              <textarea id={`${id}-embed`} className="input font-mono text-sm" rows={3} readOnly value={embed} onFocus={(event) => event.target.select()} />
              <div>
                <button type="button" className="button-quiet" onClick={() => void copy(embed)}>
                  Copy the text
                </button>
              </div>
            </div>
          )}
        </div>
      )}
      <p role="status">{news}</p>
      {problem && <p role="alert">{problem}</p>}
    </section>
  );
}
