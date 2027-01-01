"use client";

import { useState } from "react";
import { useSession } from "@/components/session";
import { type Crm, crmApi } from "@/lib/api";
import { todayUtc } from "@/lib/crm";
import { type Lines, linesOf, saveLines } from "@/lib/crm-note";

/**
 * Reads a pasted signature, email or note and proposes its people, company, task and stage as lines. Each line is
 * ticked to be saved and can be changed. Nothing is saved until the ticked lines are saved.
 */
export function ReadNote({ crm }: { crm: Crm }) {
  const { config, fail } = useSession();
  const [text, setText] = useState("");
  const [lines, setLines] = useState<Lines | null>(null);
  const [stage, setStage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [news, setNews] = useState("");

  async function read() {
    setBusy(true);
    setProblem("");
    setNews("");
    try {
      const proposal = await crmApi.suggest(crm.id, text.trim());
      setLines(linesOf(proposal, todayUtc()));
      setStage(proposal.stage);
    } catch (failure) {
      setProblem(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  async function save(current: Lines) {
    setBusy(true);
    setProblem("");
    const result = await saveLines(crm, current);
    setBusy(false);
    setLines(null);
    setStage(null);
    // The words stay when a line failed, so that the note can be read again.
    if (result.failed.length === 0) setText("");
    setNews(`Saved ${result.saved} ${result.saved === 1 ? "line" : "lines"}.`);
    if (result.failed.length > 0) setProblem(`Not saved: ${result.failed.join(", ")}.`);
  }

  const update = (change: (next: Lines) => void) => {
    const next = structuredClone(lines!);
    change(next);
    setLines(next);
  };
  // Only with AI on, and for a member: a viewer sees no control they cannot use.
  if (!config.ai || crm.role === "viewer") return null;
  const ticked = lines ? lines.people.filter((person) => person.on).length + (lines.company?.on ? 1 : 0) + (lines.task?.on ? 1 : 0) : 0;

  return (
    <section aria-labelledby="read-note-title" className="panel flex max-w-3xl flex-col gap-4">
      <h2 id="read-note-title" className="text-base">
        Read a note
      </h2>
      {news && <p role="status">{news}</p>}
      {problem && <p role="alert">{problem}</p>}
      <label className="flex flex-col gap-1">
        Paste a signature, an email or a note
        <textarea className="input min-h-28" maxLength={20000} value={text} disabled={busy} onChange={(event) => setText(event.target.value)} />
      </label>
      <button type="button" className="button self-start" disabled={busy || text.trim() === ""} onClick={() => void read()}>
        Read the note
      </button>
      {lines && (
        <div className="flex flex-col gap-4 border-t border-border pt-4">
          <p className="text-sm">Tick the lines to save. Change any word before you save.</p>
          {lines.people.map((person, index) => (
            <fieldset key={index} className="flex flex-col gap-2">
              <legend className="text-sm font-medium">Person</legend>
              <label className="flex min-h-11 items-center gap-2">
                <input type="checkbox" checked={person.on} disabled={busy} onChange={(event) => update((next) => (next.people[index].on = event.target.checked))} />
                Save this person
              </label>
              <label className="flex flex-col gap-1">
                Name
                <input className="input" value={person.name} disabled={busy} onChange={(event) => update((next) => (next.people[index].name = event.target.value))} />
              </label>
              <label className="flex flex-col gap-1">
                Email
                <input className="input" value={person.email} disabled={busy} onChange={(event) => update((next) => (next.people[index].email = event.target.value))} />
              </label>
              <label className="flex flex-col gap-1">
                Phone
                <input className="input" value={person.phone} disabled={busy} onChange={(event) => update((next) => (next.people[index].phone = event.target.value))} />
              </label>
            </fieldset>
          ))}
          {lines.company && (
            <fieldset className="flex flex-col gap-2">
              <legend className="text-sm font-medium">Company</legend>
              <label className="flex min-h-11 items-center gap-2">
                <input type="checkbox" checked={lines.company.on} disabled={busy} onChange={(event) => update((next) => (next.company!.on = event.target.checked))} />
                Save this company
              </label>
              <label className="flex flex-col gap-1">
                Name
                <input className="input" value={lines.company.name} disabled={busy} onChange={(event) => update((next) => (next.company!.name = event.target.value))} />
              </label>
              <label className="flex flex-col gap-1">
                Site
                <input className="input" value={lines.company.site} disabled={busy} onChange={(event) => update((next) => (next.company!.site = event.target.value))} />
              </label>
            </fieldset>
          )}
          {lines.task && (
            <fieldset className="flex flex-col gap-2">
              <legend className="text-sm font-medium">Task</legend>
              <label className="flex min-h-11 items-center gap-2">
                <input type="checkbox" checked={lines.task.on} disabled={busy} onChange={(event) => update((next) => (next.task!.on = event.target.checked))} />
                Add this task
              </label>
              <label className="flex flex-col gap-1">
                What to do
                <input className="input" maxLength={200} value={lines.task.text} disabled={busy} onChange={(event) => update((next) => (next.task!.text = event.target.value))} />
              </label>
              <label className="flex flex-col gap-1">
                Day
                <input className="input" type="date" value={lines.task.day} disabled={busy} onChange={(event) => update((next) => (next.task!.day = event.target.value))} />
              </label>
            </fieldset>
          )}
          {stage && <p className="text-sm">The note names the stage {stage}. Stages are set on a deal in the pipeline, so this is not saved here.</p>}
          <button type="button" className="button self-start" disabled={busy || ticked === 0} onClick={() => void save(lines)}>
            Save the ticked lines
          </button>
        </div>
      )}
    </section>
  );
}
