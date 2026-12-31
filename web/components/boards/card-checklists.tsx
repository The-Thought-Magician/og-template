"use client";

import { useRef, useState, type FormEvent } from "react";
import { Ask } from "@/components/ask";
import { api, type Board, type Card, type Checklist } from "@/lib/api";
import { ItemRow } from "./card-checklist-item";
import { canChange, Part, type Report, type Run, useUnsaved } from "./card-parts";
import { Talk } from "@/components/talk";

/** The checklists of the card, with their items. */
export function Checklists({ board, card, run, busy, report }: { board: Board; card: Card; run: Run; busy: boolean; report: Report }) {
  const member = canChange(board);
  const heading = useRef<HTMLHeadingElement>(null);
  const [title, setTitle] = useState("");
  useUnsaved(report, "new-checklist", title !== "" ? "the checklist title" : "");

  async function add(event: FormEvent) {
    event.preventDefault();
    const sent = title;
    if (await run(() => api("POST", `/api/cards/${card.id}/checklists`, { title: sent }), "Added the checklist.")) {
      setTitle("");
    }
  }

  return (
    <Part title="Checklists" headingRef={heading}>
      {card.checklists.length === 0 && <p>No checklists yet.</p>}
      {card.checklists.map((list) => (
        <ChecklistPart key={list.id} list={list} member={member} busy={busy} run={run} report={report} onGone={() => heading.current!.focus()} />
      ))}
      {member && (
        <form aria-label="Add a checklist" className="flex flex-wrap items-end gap-3" onSubmit={add}>
          <label className="flex flex-col gap-1">
            Title of the new checklist
            <input className="input" required maxLength={200} disabled={busy} value={title} onChange={(event) => setTitle(event.target.value)} />
            <Talk />
          </label>
          <button className="button-quiet" disabled={busy}>
            Add the checklist
          </button>
        </form>
      )}
    </Part>
  );
}

function ChecklistPart({
  list,
  member,
  busy,
  run,
  report,
  onGone,
}: {
  list: Checklist;
  member: boolean;
  busy: boolean;
  run: Run;
  report: Report;
  onGone: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const [text, setText] = useState("");
  // What is typed for the title while it is changed; null when the title is shown as saved.
  const [draft, setDraft] = useState<string | null>(null);
  const done = list.items.filter((item) => item.done).length;
  useUnsaved(report, `checklist-${list.id}`, draft !== null && draft !== list.title ? "the checklist title" : "");
  useUnsaved(report, `new-item-${list.id}`, text !== "" ? "the checklist item" : "");

  async function rename(event: FormEvent) {
    event.preventDefault();
    const sent = draft!;
    if (await run(() => api("POST", `/api/checklists/${list.id}`, { title: sent }), "Saved the checklist title.")) setDraft(null);
  }

  async function addItem(event: FormEvent) {
    event.preventDefault();
    const sent = text;
    if (await run(() => api("POST", `/api/checklists/${list.id}/items`, { text: sent }), "Added the item.")) {
      setText("");
    }
  }

  async function remove() {
    if (await run(() => api("DELETE", `/api/checklists/${list.id}`), "Deleted the checklist.")) onGone();
  }

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-3">
        <h4 ref={heading} tabIndex={-1} className="font-medium">
          {list.title}
        </h4>
        {member && draft === null && (
          <button type="button" className="button-quiet" aria-label={`Edit the checklist ${list.title}`} disabled={busy} onClick={() => setDraft(list.title)}>
            Edit
          </button>
        )}
      </div>
      {draft !== null && (
        <form aria-label={`Change the title of ${list.title}`} className="flex flex-wrap items-end gap-3" onSubmit={rename}>
          <label className="flex flex-col gap-1">
            Title of {list.title}
            <input className="input" required maxLength={200} autoFocus disabled={busy} value={draft} onChange={(event) => setDraft(event.target.value)} />
            <Talk />
          </label>
          <button className="button-quiet" disabled={busy || draft === list.title}>
            Save the checklist title
          </button>
          <button type="button" className="button-quiet" onClick={() => setDraft(null)}>
            Cancel
          </button>
        </form>
      )}
      <p className="text-sm text-muted">
        {done} of {list.items.length} done
      </p>
      <ul className="flex flex-col gap-3">
        {list.items.map((item, index) => (
          <ItemRow
            key={item.id}
            item={item}
            above={list.items[index - 1]?.id ?? null}
            below={list.items[index + 2]?.id ?? null}
            first={index === 0}
            last={index === list.items.length - 1}
            member={member}
            busy={busy}
            run={run}
            report={report}
            onGone={() => heading.current!.focus()}
          />
        ))}
      </ul>
      {member && (
        <>
          <form aria-label={`Add an item to ${list.title}`} className="flex flex-wrap items-end gap-3" onSubmit={addItem}>
            <label className="flex flex-col gap-1">
              New item in {list.title}
              <input className="input" required maxLength={200} disabled={busy} value={text} onChange={(event) => setText(event.target.value)} />
              <Talk />
            </label>
            <button className="button-quiet" disabled={busy}>
              Add the item to {list.title}
            </button>
          </form>
          <div>
            <Ask
              label="Delete the checklist"
              name={`Delete the checklist ${list.title}`}
              question={`Delete the checklist ${list.title}? Its items go too.`}
              yes="Yes, delete"
              no="Keep it"
              disabled={busy}
              onYes={remove}
            />
          </div>
        </>
      )}
    </div>
  );
}
