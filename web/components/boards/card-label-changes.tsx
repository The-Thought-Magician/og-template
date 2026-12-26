"use client";

import { useState, type FormEvent } from "react";
import { Ask } from "@/components/ask";
import { api, type Board, type BoardColour, type Label } from "@/lib/api";
import type { Run } from "./card-parts";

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
const COLOUR_NAMES = Object.keys(NAMES) as BoardColour[];

function Colours({ label, value, busy, onChange }: { label: string; value: BoardColour; busy: boolean; onChange: (colour: BoardColour) => void }) {
  return (
    <select aria-label={label} className="input" disabled={busy} value={value} onChange={(event) => onChange(event.target.value as BoardColour)}>
      {COLOUR_NAMES.map((colour) => (
        <option key={colour} value={colour}>
          {NAMES[colour]}
        </option>
      ))}
    </select>
  );
}

/** The board's labels changed: each renamed, recoloured or deleted, and new ones made. */
export function LabelChanges({ board, busy, run, onGone }: { board: Board; busy: boolean; run: Run; onGone: () => void }) {
  const [name, setName] = useState("");
  const [colour, setColour] = useState<BoardColour>("blue");

  async function make(event: FormEvent) {
    event.preventDefault();
    const sent = name;
    if (await run(() => api("POST", `/api/boards/${board.id}/labels`, { name: sent, colour }), `Made the label ${sent}.`)) {
      setName("");
    }
  }

  return (
    <div className="mt-4 flex flex-col gap-4">
      <ul className="flex flex-col gap-4">
        {board.labels.map((label) => (
          <LabelRow key={label.id} label={label} busy={busy} run={run} onGone={onGone} />
        ))}
      </ul>
      <form aria-label="Make a label" className="flex flex-wrap items-end gap-3" onSubmit={make}>
        <label className="flex flex-col gap-1">
          Name of the new label
          <input className="input" required maxLength={200} disabled={busy} value={name} onChange={(event) => setName(event.target.value)} />
        </label>
        <label className="flex flex-col gap-1">
          Colour of the new label
          <Colours label="Colour of the new label" value={colour} busy={busy} onChange={setColour} />
        </label>
        <button className="button-quiet" disabled={busy}>
          Make the label
        </button>
      </form>
    </div>
  );
}

function LabelRow({ label, busy, run, onGone }: { label: Label; busy: boolean; run: Run; onGone: () => void }) {
  // What is typed for the name and the colour; null when the saved ones are shown.
  const [draft, setDraft] = useState<{ name: string; colour: BoardColour } | null>(null);
  const shown = draft ?? { name: label.name, colour: label.colour };

  async function save(event: FormEvent) {
    event.preventDefault();
    const sent = draft!;
    if (await run(() => api("POST", `/api/labels/${label.id}`, sent), "Saved the label.")) setDraft(null);
  }

  async function remove() {
    if (await run(() => api("DELETE", `/api/labels/${label.id}`), `Deleted the label ${label.name}.`)) onGone();
  }

  return (
    <li>
      <form className="flex flex-wrap items-end gap-2" onSubmit={save}>
        <input
          aria-label={`Name of ${label.name}`}
          className="input w-auto min-w-40"
          required
          maxLength={200}
          disabled={busy}
          value={shown.name}
          onChange={(event) => setDraft({ ...shown, name: event.target.value })}
        />
        <Colours label={`Colour of ${label.name}`} value={shown.colour} busy={busy} onChange={(colour) => setDraft({ ...shown, colour })} />
        <button className="button-quiet" aria-label={`Save the label ${label.name}`} disabled={busy || draft === null}>
          Save
        </button>
        <Ask
          label="Delete"
          name={`Delete the label ${label.name}`}
          question={`Delete the label ${label.name}? It comes off every card.`}
          yes="Yes, delete"
          no="Keep it"
          disabled={busy}
          onYes={remove}
        />
      </form>
    </li>
  );
}
