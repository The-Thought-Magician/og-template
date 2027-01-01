"use client";

import { useCallback, useEffect, useState } from "react";
import { Ask } from "@/components/ask";
import { Icon } from "@/components/icon";
import { useSession } from "@/components/session";
import { SidePanel } from "@/components/side-panel";
import { api, type Automation, type AutomationRun, type MadeAutomation } from "@/lib/api";
import { automationsBase, isOwnerStep, lastRunWords, mayTurnOn, type Place, RUN_WORDS, titlesOf, triggerWords, turnOnWords } from "@/lib/automations";
import { DescribeAutomation, MakeAutomation } from "./make";

/**
 * The automations of one book or board: the list, the button that opens the way to make one, and the secret of a web
 * step, shown once. Making and changing happen in a panel, so the list stays short.
 */
export function Automations({ place }: { place: Place }) {
  const { config, fail } = useSession();
  const [list, setList] = useState<Automation[] | null>(null);
  const [making, setMaking] = useState(false);
  const [error, setError] = useState("");
  const [news, setNews] = useState("");
  const [secret, setSecret] = useState<{ title: string; value: string } | null>(null);
  const base = automationsBase(place);
  const titles = titlesOf(place);
  const member = place.role !== "viewer";

  const reload = useCallback(
    () =>
      api<Automation[]>("GET", base).then(
        (found) => {
          setList(found);
          setError("");
        },
        (failure) => setError(fail(failure)),
      ),
    [base, fail],
  );

  useEffect(() => {
    if (config.automations) void reload();
  }, [config.automations, reload]);

  if (!config.automations) return null;

  // The web step's secret is shown here once. Its title says which automation it belongs to.
  function saved(automation: MadeAutomation, words: string) {
    setNews(words);
    if (automation.secret) setSecret({ title: automation.title, value: automation.secret });
    void reload();
  }

  function made(automation: MadeAutomation) {
    setMaking(false);
    saved(automation, `Made ${automation.title}. It is in test mode.`);
  }

  function changed(automation: MadeAutomation) {
    saved(automation, `Changed ${automation.title}.`);
  }

  return (
    <section aria-labelledby="automations-heading" className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id="automations-heading" className="text-base font-medium">
          Automations
        </h2>
        {member && (
          <button type="button" className="button" onClick={() => setMaking(true)}>
            <Icon name="plus" />
            New automation
          </button>
        )}
      </div>
      <p role="status" className="empty:hidden">
        {news}
      </p>
      {error && <p role="alert">{error}</p>}
      {secret && (
        <div role="group" aria-label="Secret of a web step" className="flex flex-col gap-2 rounded-lg border border-border p-3">
          <p>
            Copy the secret for {secret.title} now. It is shown only once, and it signs what the web step sends.
          </p>
          <code className="break-all">{secret.value}</code>
          <div className="flex flex-wrap gap-3">
            <CopySecret value={secret.value} />
            <button type="button" className="button-quiet" onClick={() => setSecret(null)}>
              Done
            </button>
          </div>
        </div>
      )}
      {list === null && !error && <p role="status">Loading</p>}
      {list?.length === 0 && <p className="text-muted">No automations yet.</p>}
      {list && list.length > 0 && (
        <ul className="list">
          {list.map((automation) => (
            <AutomationRow key={automation.id} automation={automation} place={place} titles={titles} onChanged={reload} onSaved={changed} onNews={setNews} />
          ))}
        </ul>
      )}
      <SidePanel title="New automation" wide open={making && member} onClose={() => setMaking(false)}>
        <div className="flex flex-col gap-8">
          {config.ai && <DescribeAutomation base={base} onMade={made} />}
          <MakeAutomation place={place} base={base} onMade={made} />
        </div>
      </SidePanel>
    </section>
  );
}

function CopySecret({ value }: { value: string }) {
  const [status, setStatus] = useState("");
  return (
    <>
      <button
        type="button"
        className="button"
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(value);
            setStatus("Copied the secret.");
          } catch {
            setStatus("Could not copy. Select the secret and copy it by hand.");
          }
        }}
      >
        Copy
      </button>
      <span role="status">{status}</span>
    </>
  );
}

/** One automation: what it does, whether it is on and in test mode, its last run, and what a person may change. */
function AutomationRow({
  automation,
  place,
  titles,
  onChanged,
  onSaved,
  onNews,
}: {
  automation: Automation;
  place: Place;
  titles: Record<string, string>;
  onChanged: () => Promise<void>;
  onSaved: (made: MadeAutomation) => void;
  onNews: (text: string) => void;
}) {
  const { fail } = useSession();
  const [runs, setRuns] = useState<AutomationRun[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [changing, setChanging] = useState(false);
  const member = place.role !== "viewer";
  // A member may turn any automation off; turning one on, or into a real run, takes the rights the steps need.
  const mayStart = mayTurnOn(automation, place.role);
  // Email and web steps are for an owner: a member may change only an automation that has none.
  const ownerOnly = automation.steps.some((step) => isOwnerStep(step.kind));
  const mayChange = member && (place.role === "owner" || !ownerOnly);
  const trigger = triggerWords(automation.trigger, titles);

  // The runs are read when the row shows and again when its state changes, so the last run is current.
  useEffect(() => {
    api<AutomationRun[]>("GET", `/api/automations/${automation.id}/runs`).then(setRuns, (failure) => setError(fail(failure)));
  }, [automation.id, automation.turned_on, automation.test, automation.failures, fail]);

  async function run(change: () => Promise<unknown>, done: string) {
    setBusy(true);
    setError("");
    try {
      await change();
      onNews(done);
      await onChanged();
    } catch (failure) {
      setError(fail(failure));
    }
    setBusy(false);
  }

  const switching = (turnedOn: boolean, test: boolean) => run(() => api("POST", `/api/automations/${automation.id}/switch`, { turned_on: turnedOn, test }), turnedOn ? `Turned on ${automation.title}.` : `Turned off ${automation.title}.`);

  return (
    <li className="flex flex-col gap-2 p-3 text-sm">
      <h3 className="font-medium">{automation.title}</h3>
      <p>
        {automation.turned_on ? "On" : "Off"}
        {automation.test && <span> · Test mode</span>}
        {automation.failures >= 10 && <span> · Turned off after failed runs</span>}
      </p>
      <p className="text-muted">{trigger}</p>
      <p className="text-muted">
        {automation.steps.length} {automation.steps.length === 1 ? "step" : "steps"}. Last run: {lastRunWords(runs)}
      </p>
      {error && <p role="alert">{error}</p>}
      {member && !mayChange && <p className="text-muted">Only an owner can change this automation. It sends an email or calls a web address.</p>}
      {member && (
        <div className="flex flex-wrap items-center gap-1">
          {mayChange && !changing && (
            <button type="button" className="button-plain" disabled={busy} onClick={() => setChanging(true)}>
              Change
            </button>
          )}
          {automation.turned_on && (
            <button type="button" className="button-plain" disabled={busy} onClick={() => switching(false, automation.test)}>
              Turn off
            </button>
          )}
          {mayStart && !automation.turned_on && (
            <Ask
              label="Turn on"
              name={`Turn on ${automation.title}`}
              question={turnOnWords(automation, trigger)}
              yes="Turn it on"
              no="Keep it off"
              disabled={busy}
              onYes={() => switching(true, automation.test)}
            />
          )}
          <details className="relative">
            <summary className="button-plain cursor-pointer list-none">More</summary>
            <div className="flex flex-col items-start gap-2 pt-2">
              {mayStart &&
                (automation.turned_on && automation.test ? (
                  <Ask
                    label="Turn test mode off"
                    name={`Turn test mode off for ${automation.title}`}
                    question={`Turn test mode off? ${turnOnWords({ steps: automation.steps, test: false }, trigger)}`}
                    yes="Run it for real"
                    no="Keep test mode"
                    disabled={busy}
                    onYes={() => switching(true, false)}
                  />
                ) : (
                  <button type="button" className="button-plain" disabled={busy} onClick={() => switching(automation.turned_on, !automation.test)}>
                    {automation.test ? "Turn test mode off" : "Use test mode"}
                  </button>
                ))}
              <Ask
                label="Delete"
                name={`Delete ${automation.title}`}
                question="Delete this automation and its runs? This cannot be undone."
                yes="Delete it"
                no="Keep it"
                disabled={busy}
                onYes={() => run(() => api("DELETE", `/api/automations/${automation.id}`), `Deleted ${automation.title}.`)}
              />
            </div>
          </details>
        </div>
      )}
      <SidePanel title={`Change ${automation.title}`} wide open={changing} onClose={() => setChanging(false)}>
        <MakeAutomation
          place={place}
          base={automationsBase(place)}
          current={automation}
          onMade={(made) => {
            setChanging(false);
            onSaved(made);
          }}
          onCancel={() => setChanging(false)}
        />
      </SidePanel>
      <details>
        <summary className="link cursor-pointer">Runs</summary>
        {runs.length === 0 && <p className="mt-2 text-muted">No runs yet.</p>}
        {runs.length > 0 && (
          <ul className="mt-2 flex flex-col gap-2">
            {runs.map((item) => (
              <li key={item.id}>
                {RUN_WORDS[item.state]}. {item.what}
              </li>
            ))}
          </ul>
        )}
      </details>
    </li>
  );
}
