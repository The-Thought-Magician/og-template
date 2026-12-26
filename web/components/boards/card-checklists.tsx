"use client";

import { useRef, useState, type FormEvent } from "react";
import { Ask } from "@/components/ask";
import { api, type Board, type Card, type Checklist } from "@/lib/api";
import { ItemRow } from "./card-checklist-item";
import { canChange, Part, type Run } from "./card-parts";

/** The checklists of the card, with their items. */
export function Checklists({ board, card, run, busy }: { board: Board; card: Card; run: Run; busy: boolean }) {
  const member = canChange(board);
  const heading = useRef<HTMLHeadingElement>(null);
  const [title, setTitle] = useState("");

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
        <ChecklistPart key={list.id} list={list} member={member} busy={busy} run={run} onGone={() => heading.current!.focus()} />
      ))}
      {member && (
        <form aria-label="Add a checklist" className="flex flex-wrap items-end gap-3" onSubmit={add}>
          <label className="flex flex-col gap-1">
            Title of the new checklist
            <input className="input" required maxLength={200} disabled={busy} value={title} onChange={(event) => setTitle(event.target.value)} />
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
  onGone,
}: {
  list: Checklist;
  member: boolean;
  busy: boolean;
  run: Run;
  onGone: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const [text, setText] = useState("");
  // A new question after each yes, so that the old button does not take the focus back.
  const [asked, setAsked] = useState(0);
  const done = list.items.filter((item) => item.done).length;

  async function addItem(event: FormEvent) {
    event.preventDefault();
    const sent = text;
    if (await run(() => api("POST", `/api/checklists/${list.id}/items`, { text: sent }), "Added the item.")) {
      setText("");
    }
  }

  async function remove() {
    if (await run(() => api("DELETE", `/api/checklists/${list.id}`), "Deleted the checklist.")) {
      setAsked((count) => count + 1);
      onGone();
    }
  }

  return (
    <div className="flex flex-col gap-3">
      <h4 ref={heading} tabIndex={-1} className="font-medium">
        {list.title}
      </h4>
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
            </label>
            <button className="button-quiet" disabled={busy}>
              Add the item to {list.title}
            </button>
          </form>
          <div>
            <Ask
              key={asked}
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
