import { COLOURS } from "./boards";
import type { Change } from "./live";

/** A person is shown until this long after their last message. */
export const GONE_AFTER = 15_000;
/** How often this person's place is sent. */
export const EVERY = 2_000;

/** Someone else on this book or board, as their last message put them. `seen` is when it arrived. */
export type Present = { id: string; name: string; box: string; row: string; column: string; card: string; editing: boolean; seen: number };

const shades = Object.values(COLOURS);

/** The colour of a person's initials. The same id gets the same colour on every page. */
export function colourOf(id: string): string {
  let hash = 0;
  for (const char of id) hash = (hash * 31 + char.charCodeAt(0)) % 9973;
  return shades[hash % shades.length];
}

/** Up to two letters: "Ada Lovelace" is "AL" and "Someone" is "S". */
export function initials(name: string): string {
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((word) => word.charAt(0).toUpperCase())
    .join("");
}

/** Folds one live change into the people here. Only a presence message for this book or board, from someone else, counts. */
export function received(people: Present[], change: Change, now: number, scope: string, me: string): Present[] {
  if (change.kind !== "presence" || change.box !== scope || change.id === me) return people;
  const person: Present = {
    id: change.id,
    name: change.name,
    box: change.box,
    row: change.row,
    column: change.column,
    card: change.card,
    editing: change.editing === "1",
    seen: now,
  };
  return [...people.filter((item) => item.id !== change.id), person];
}

/** The people whose last message is recent enough. The same list comes back when nobody has gone. */
export function fresh(people: Present[], now: number): Present[] {
  const kept = people.filter((person) => now - person.seen < GONE_AFTER);
  return kept.length === people.length ? people : kept;
}

/** The other person editing this cell, if there is one. */
export function editorOf(people: Present[], row: string, column: string): Present | undefined {
  return people.find((person) => person.editing && person.row === row && person.column === column);
}

/** Where a person is in a grid, in words: the row by its number and the column by its title. */
export function gridWords(person: Present, rows: string[], titles: Record<string, string>): string {
  if (person.row === "") return "on this book";
  const number = rows.indexOf(person.row) + 1;
  const row = number ? `row ${number}` : "a row not shown here";
  const column = person.column ? `, ${titles[person.column] ?? "a column not shown here"}` : "";
  return `${person.editing ? "editing" : "on"} ${row}${column}`;
}

/** Where a person is on a board, in words: the card by its title. */
export function boardWords(person: Present, titles: Record<string, string>): string {
  if (person.card === "") return "on this board";
  const title = titles[person.card];
  return title === undefined ? "on a card not on this board" : `on the card "${title}"`;
}
