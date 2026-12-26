"use client";

import Link from "next/link";
import type { Board, CardSummary } from "@/lib/api";
import { dueState, personName } from "@/lib/boards";

export type Due = "late" | "soon" | "none";
export type Filter = { text: string; labels: string[]; people: string[]; due: Due[] };

export const empty: Filter = { text: "", labels: [], people: [], due: [] };
/** The people choice for cards that have nobody on them. A person's id is never this word. */
export const NOBODY = "nobody";

/**
 * A card shows when its title has the text, one of the chosen labels, one of the chosen people
 * and one of the chosen due states. A kind with nothing chosen does not count.
 */
export function matches(card: CardSummary, filter: Filter, now: Date): boolean {
  const text = filter.text.trim().toLowerCase();
  if (text && !card.title.toLowerCase().includes(text)) return false;
  if (filter.labels.length > 0 && !card.label_ids.some((id) => filter.labels.includes(id))) return false;
  if (filter.people.length > 0 && !filter.people.some((choice) => (choice === NOBODY ? card.people_ids.length === 0 : card.people_ids.includes(choice)))) return false;
  const state = dueState(card, now);
  if (filter.due.length > 0 && !filter.due.some((choice) => choice === state)) return false;
  return true;
}

function toggled<T extends string>(chosen: T[], value: T): T[] {
  return chosen.includes(value) ? chosen.filter((item) => item !== value) : [...chosen, value];
}

/** Tick boxes of one kind. Any of them may hold. */
function Choices<T extends string>({
  legend,
  options,
  chosen,
  onToggle,
}: {
  legend: string;
  options: { value: T; label: string }[];
  chosen: T[];
  onToggle: (value: T) => void;
}) {
  return (
    <fieldset className="flex flex-wrap items-center gap-x-4 gap-y-2">
      <legend className="mr-2 font-medium">{legend}</legend>
      {options.map((option) => (
        <label key={option.value} className="flex items-center gap-2">
          <input type="checkbox" checked={chosen.includes(option.value)} onChange={() => onToggle(option.value)} />
          {option.label}
        </label>
      ))}
    </fieldset>
  );
}

/** The filter of the lists, table and calendar. It says how many cards show. */
export function FilterBar({ board, filter, onChange }: { board: Board; filter: Filter; onChange: (filter: Filter) => void }) {
  const now = new Date();
  const shown = board.cards.filter((card) => matches(card, filter, now)).length;
  const set = (change: Partial<Filter>) => onChange({ ...filter, ...change });

  return (
    <div className="panel flex flex-col gap-4">
      <label className="flex flex-col gap-1">
        Search titles
        <input type="search" className="input" value={filter.text} onChange={(event) => set({ text: event.target.value })} />
      </label>
      {board.labels.length > 0 && (
        <Choices
          legend="Labels"
          options={board.labels.map((label) => ({ value: label.id, label: label.name }))}
          chosen={filter.labels}
          onToggle={(id) => set({ labels: toggled(filter.labels, id) })}
        />
      )}
      <Choices
        legend="People"
        options={[...board.people.map((person) => ({ value: person.user_id, label: personName(person) })), { value: NOBODY, label: "Nobody" }]}
        chosen={filter.people}
        onToggle={(id) => set({ people: toggled(filter.people, id) })}
      />
      <Choices
        legend="Due"
        options={[
          { value: "late", label: "Late" },
          { value: "soon", label: "Due soon" },
          { value: "none", label: "No date" },
        ]}
        chosen={filter.due}
        onToggle={(due) => set({ due: toggled(filter.due, due) })}
      />
      <p aria-live="polite" className="text-sm">
        {`Showing ${shown} of ${board.cards.length} cards.`}
      </p>
      <p className="text-sm text-muted">
        Descriptions are searched on the{" "}
        <Link href="/boards" className="link">
          boards page
        </Link>
        .
      </p>
      <button type="button" className="button-quiet self-start" onClick={() => onChange(empty)}>
        Clear
      </button>
    </div>
  );
}
