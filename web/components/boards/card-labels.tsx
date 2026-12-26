"use client";

import { useRef, useState, type FormEvent } from "react";
import { Ask } from "@/components/ask";
import { api, type Board, type BoardColour, type Card, type Label } from "@/lib/api";
import { COLOURS } from "@/lib/boards";
import { canChange, Part, type Run } from "./card-parts";

const NAMES: Record<BoardColour, string> = {
  blue: "Blue",
  green: "Green",
  yellow: "Yellow",
  orange: "Orange",
  red: "Red",
  purple: "Purple",
  pink: "Pink",
  grey: "Grey",
};

/** The labels of the board: ticked on the card, made, renamed and deleted from here. */
export function Labels({ board, card, run, busy }: { board: Board; card: Card; run: Run; busy: boolean }) {
  const member = canChange(board);
  const heading = useRef<HTMLHeadingElement>(null);
  const [name, setName] = useState("");
  const [colour, setColour] = useState<BoardColour>("blue");
  const onCard = board.labels.filter((label) => card.label_ids.includes(label.id));

  async function make(event: FormEvent) {
    event.preventDefault();
    const sent = name;
    if (await run(() => api("POST", `/api/boards/${board.id}/labels`, { name: sent, colour }), `Made the label ${sent}.`)) {
      setName("");
    }
  }

  if (!member)
    return (
      <Part title="Labels" headingRef={heading}>
        {onCard.length === 0 ? (
          <p>No labels.</p>
        ) : (
          <ul className="flex flex-wrap gap-2">
            {onCard.map((label) => (
              <li key={label.id} className={`rounded-md px-2 py-0.5 text-sm ${COLOURS[label.colour]}`}>
                {label.name}
              </li>
            ))}
          </ul>
        )}
      </Part>
    );

  return (
    <Part title="Labels" headingRef={heading}>
      <ul className="flex flex-col gap-3">
        {board.labels.map((label) => (
          <LabelRow
            key={label.id}
            label={label}
            on={card.label_ids.includes(label.id)}
            cardId={card.id}
            busy={busy}
            run={run}
            onGone={() => heading.current!.focus()}
          />
        ))}
      </ul>
      <form aria-label="Make a label" className="flex flex-wrap items-end gap-3" onSubmit={make}>
        <label className="flex flex-col gap-1">
          Name of the new label
          <input className="input" required maxLength={200} disabled={busy} value={name} onChange={(event) => setName(event.target.value)} />
        </label>
        <label className="flex flex-col gap-1">
          Colour of the new label
          <select className="input" disabled={busy} value={colour} onChange={(event) => setColour(event.target.value as BoardColour)}>
            {(Object.keys(NAMES) as BoardColour[]).map((value) => (
              <option key={value} value={value}>
                {NAMES[value]}
              </option>
            ))}
          </select>
        </label>
        <button className="button-quiet" disabled={busy}>
          Make the label
        </button>
      </form>
    </Part>
  );
}

function LabelRow({
  label,
  on,
  cardId,
  busy,
  run,
  onGone,
}: {
  label: Label;
  on: boolean;
  cardId: string;
  busy: boolean;
  run: Run;
  onGone: () => void;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  // A new question after each yes, so that the old button does not take the focus back.
  const [asked, setAsked] = useState(0);

  async function tick(adding: boolean) {
    await run(
      () => api(adding ? "POST" : "DELETE", `/api/cards/${cardId}/labels/${label.id}`),
      adding ? `Added the label ${label.name}.` : `Removed the label ${label.name}.`,
    );
  }

  async function rename(event: FormEvent) {
    event.preventDefault();
    const sent = draft!;
    if (await run(() => api("POST", `/api/labels/${label.id}`, { name: sent }), "Saved the label name.")) {
      setDraft(null);
    }
  }

  async function remove() {
    if (await run(() => api("DELETE", `/api/labels/${label.id}`), `Deleted the label ${label.name}.`)) {
      setAsked((count) => count + 1);
      onGone();
    }
  }

  return (
    <li className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-3">
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={on} disabled={busy} onChange={(event) => tick(event.target.checked)} />
          <span className={`rounded-md px-2 py-0.5 text-sm ${COLOURS[label.colour]}`}>{label.name}</span>
        </label>
        <Ask
          key={asked}
          label="Delete"
          name={`Delete the label ${label.name}`}
          question={`Delete the label ${label.name}? It comes off every card.`}
          yes="Yes, delete"
          no="Keep it"
          disabled={busy}
          onYes={remove}
        />
      </div>
      <form className="flex flex-wrap items-center gap-2" onSubmit={rename}>
        <input
          aria-label={`Name of ${label.name}`}
          className="input w-auto min-w-40 flex-1"
          required
          maxLength={200}
          disabled={busy}
          value={draft ?? label.name}
          onChange={(event) => setDraft(event.target.value)}
        />
        <button className="button-quiet" aria-label={`Save the name of ${label.name}`} disabled={busy || draft === null}>
          Save
        </button>
      </form>
    </li>
  );
}
