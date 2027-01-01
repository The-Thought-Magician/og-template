"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { addBrowserSite, assistantBrowser, removeBrowserSite, type AssistantBrowser, type BrowserSite } from "@/lib/api";
import { Ask } from "../ask";
import { SidePanel } from "../side-panel";
import { useSession } from "../session";

const COMMAND = "google-chrome --user-data-dir=$HOME/.og-assistant-chrome --remote-debugging-port=9224 --remote-debugging-address=127.0.0.1";

/** Whether the browser is set up, and if it is set up but not running, the command that starts it. */
function State({ browser }: { browser: AssistantBrowser }) {
  if (!browser.on) return <p>The browser is off. Its setting, ASSISTANT_BROWSER_URL, is not set on the server.</p>;
  if (!browser.running)
    return (
      <p>
        The browser is not running. Start it on this computer with this command:
        <code className="mt-2 block text-xs break-all">{COMMAND}</code>
      </p>
    );
  return <p>The browser is running.</p>;
}

/** The sites the assistant may open in its own browser. Only the owner adds or removes one. */
export function Browser() {
  const { fail } = useSession();
  const [browser, setBrowser] = useState<AssistantBrowser | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [adding, setAdding] = useState(false);
  const [address, setAddress] = useState("");
  const [addError, setAddError] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    assistantBrowser().then(setBrowser, (error) => setError(fail(error)));
  }, [fail]);

  async function remove(host: string) {
    setBusy(true);
    setError("");
    try {
      await removeBrowserSite(host);
      setBrowser((now) => ({ ...now!, sites: now!.sites.filter((site) => site.host !== host) }));
      // The button that was pressed is gone now, so focus goes to the heading.
      heading.current?.focus();
    } catch (error) {
      setError(fail(error));
    }
    setBusy(false);
  }

  async function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setAddError("");
    try {
      const site: BrowserSite = await addBrowserSite(address);
      setBrowser((now) => ({ ...now!, sites: [...now!.sites, site] }));
      setAddress("");
      setAdding(false);
    } catch (error) {
      setAddError(fail(error));
    }
    setBusy(false);
  }

  return (
    <section aria-labelledby="browser" className="flex flex-col gap-3">
      <h2 id="browser" ref={heading} tabIndex={-1} className="text-base focus:outline-none">
        Browser
      </h2>
      <p className="text-muted">The assistant opens only the sites you add here, in its own Chrome. You sign in to them there yourself, and it never sees a password.</p>
      {error && <p role="alert">{error}</p>}
      {!browser && !error && <p role="status">Loading</p>}
      {browser && (
        <>
          <State browser={browser} />
          <div>
            <button type="button" className="button-quiet" disabled={busy} onClick={() => setAdding(true)}>
              Add a site
            </button>
          </div>
          {browser.sites.length === 0 && <p className="text-muted">No sites yet.</p>}
          {browser.sites.length > 0 && (
            <ul className="list">
              {browser.sites.map((site) => (
                <li key={site.host} className="flex flex-wrap items-center justify-between gap-3 p-3">
                  <span className="break-all">{site.host}</span>
                  <Ask
                    plain
                    label="Remove"
                    name={`Remove ${site.host}`}
                    question={`Remove ${site.host}? The assistant can no longer open it.`}
                    yes="Yes, remove"
                    no="Keep it"
                    disabled={busy}
                    onYes={() => remove(site.host)}
                  />
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      <SidePanel
        title="Add a site"
        open={adding}
        onClose={() => {
          setAdding(false);
          setAddError("");
        }}
      >
        <form className="flex flex-col gap-4" onSubmit={add}>
          <label className="field">
            Site address
            <input className="input" inputMode="url" autoComplete="off" spellCheck={false} required value={address} onChange={(e) => setAddress(e.target.value)} />
          </label>
          <p className="text-muted">Only the site&apos;s name is kept, such as shop.example.com.</p>
          {addError && <p role="alert">{addError}</p>}
          <div>
            <button className="button" disabled={busy}>
              Add
            </button>
          </div>
        </form>
      </SidePanel>
    </section>
  );
}
