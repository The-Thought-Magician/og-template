"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { Ask } from "@/components/ask";
import { Icon } from "@/components/icon";
import { api, type Board, type Card, type Checklist } from "@/lib/api";
import { ItemRow } from "./card-checklist-item";
import { canChange, Part, type Report, type Run, useUnsaved } from "./card-parts";
import { Talk } from "@/components/talk";

/** The checklists of the card, with their items. A new checklist is typed in a row that opens from its button. */
export function Checklists({ board, card, run, busy, report }: { board: Board; card: Card; run: Run; busy: boolean; report: Report }) {
  const member = canChange(board);
  const heading = useRef<HTMLHeadingElement>(null);
  const opener = useRef<HTMLButtonElement>(null);
  const [adding, setAdding] = useState(false);
  const [title, setTitle] = useState("");
  // Set when the row shuts, so that focus goes back to its button once the row is gone.
  const back = useRef(false);
  useUnsaved(report, "new-checklist", adding && title !== "" ? "the checklist title" : "");

  useEffect(() => {
    if (!adding && back.current) {
      back.current = false;
      opener.current!.focus();
    }
  }, [adding]);

  function shut() {
    back.current = true;
    setAdding(false);
  }

  async function add(event: FormEvent) {
    event.preventDefault();
    const sent = title;
    if (await run(() => api("POST", `/api/cards/${card.id}/checklists`, { title: sent }), "Added the checklist.")) {
      setTitle("");
      shut();
    }
  }

  return (
    <Part title="Checklists" headingRef={heading}>
      {card.checklists.length === 0 && <p>No checklists yet.</p>}
      {card.checklists.map((list) => (
        <ChecklistPart key={list.id} list={list} member={member} busy={busy} run={run} report={report} onGone={() => heading.current!.focus()} />
      ))}
      {member &&
        (adding ? (
          <form aria-label="Add a checklist" className="flex items-end gap-2" onSubmit={add}>
            <label className="flex min-w-0 flex-1 flex-col gap-1">
              Title of the new checklist
              <input className="input" required maxLength={200} autoFocus disabled={busy} value={title} onChange={(event) => setTitle(event.target.value)} />
              <Talk />
            </label>
            <button className="button-quiet shrink-0" disabled={busy}>
              Add the checklist
            </button>
            <button
              type="button"
              className="button-plain shrink-0"
              onClick={() => {
                setTitle("");
                shut();
              }}
            >
              Cancel
            </button>
          </form>
        ) : (
          <button ref={opener} type="button" className="button-plain self-start" onClick={() => setAdding(true)}>
            <Icon name="plus" />
            New checklist
          </button>
        ))}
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
      <div className="flex flex-wrap items-center gap-1">
        <h4 ref={heading} tabIndex={-1} className="mr-auto min-w-0 font-medium break-words">
          {list.title}
        </h4>
        {member && draft === null && (
          <button type="button" className="button-plain" aria-label={`Edit the checklist ${list.title}`} disabled={busy} onClick={() => setDraft(list.title)}>
            Edit
          </button>
        )}
        {member && (
          <Ask
            plain
            label="Delete the checklist"
            name={`Delete the checklist ${list.title}`}
            question={`Delete the checklist ${list.title}? Its items go too.`}
            yes="Yes, delete"
            no="Keep it"
            disabled={busy}
            onYes={remove}
          />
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
          <button type="button" className="button-plain" onClick={() => setDraft(null)}>
            Cancel
          </button>
        </form>
      )}
      <p className="text-sm text-muted">
        {done} of {list.items.length} done
      </p>
      <ul className="flex flex-col gap-1">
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
      {/* The item box and its Add stay on one row, also on a phone. The Add button is named in full by aria-label. */}
      {member && (
        <form aria-label={`Add an item to ${list.title}`} className="flex items-end gap-2" onSubmit={addItem}>
          <label className="flex min-w-0 flex-1 flex-col gap-1">
            New item in {list.title}
            <input className="input" required maxLength={200} disabled={busy} value={text} onChange={(event) => setText(event.target.value)} />
            <Talk />
          </label>
          <button className="button-quiet shrink-0" aria-label={`Add the item to ${list.title}`} disabled={busy}>
            Add the item
          </button>
        </form>
      )}
    </div>
  );
}
