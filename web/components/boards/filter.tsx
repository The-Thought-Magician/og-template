"use client";

import Link from "next/link";
import { useId, useState } from "react";
import type { Board, CardSummary } from "@/lib/api";
import { dueState, personName } from "@/lib/boards";
import { Talk } from "@/components/talk";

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

/** Whether the filter holds any text or choice. The lists say so when a new card may be hidden. */
export function isSet(filter: Filter): boolean {
  return filter.text !== "" || filter.labels.length + filter.people.length + filter.due.length > 0;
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

/** The filter of the lists, table and calendar. The title search, the count and Clear are always there; the choices are behind Filters. */
export function FilterBar({ board, filter, onChange }: { board: Board; filter: Filter; onChange: (filter: Filter) => void }) {
  const now = new Date();
  const [open, setOpen] = useState(false);
  const panel = useId();
  const shown = board.cards.filter((card) => matches(card, filter, now)).length;
  const set = (change: Partial<Filter>) => onChange({ ...filter, ...change });
  const chosen = filter.labels.length + filter.people.length + filter.due.length;

  return (
    <div className="flex flex-col gap-3">
      {/* On a phone the search has a row of its own, and the count and the buttons share the next one. */}
      <div className="flex flex-wrap items-center gap-3">
        <label className="basis-full sm:min-w-48 sm:flex-1">
          <span className="sr-only">Search titles</span>
          <input type="search" className="input" placeholder="Search titles" value={filter.text} onChange={(event) => set({ text: event.target.value })} />
          <Talk />
        </label>
        <div className="flex flex-wrap items-center gap-3">
          <p aria-live="polite" className="text-sm text-muted tabular-nums">
            {`Showing ${shown} of ${board.cards.length} cards.`}
          </p>
          <button type="button" className="button-quiet" aria-expanded={open} aria-controls={panel} onClick={() => setOpen(!open)}>
            {chosen === 0 ? "Filters" : `Filters, ${chosen} on`}
          </button>
          {isSet(filter) && (
            <button type="button" className="button-quiet" onClick={() => onChange(empty)}>
              Clear
            </button>
          )}
        </div>
      </div>
      {open && (
        <div id={panel} className="panel flex flex-col gap-4">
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
          <p className="text-sm text-muted">
            Descriptions are searched on the{" "}
            <Link href="/boards" className="link">
              boards page
            </Link>
            .
          </p>
        </div>
      )}
    </div>
  );
}
