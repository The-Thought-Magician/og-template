import type { Board, BoardColour, CardSummary, Person } from "@/lib/api";

// Whole class names, so that Tailwind finds them. Each chip is readable in light and dark.
export const COLOURS: Record<BoardColour, string> = {
  blue: "bg-blue-100 text-blue-950 dark:bg-blue-900 dark:text-blue-50",
  green: "bg-green-100 text-green-950 dark:bg-green-900 dark:text-green-50",
  yellow: "bg-yellow-100 text-yellow-950 dark:bg-yellow-900 dark:text-yellow-50",
  orange: "bg-orange-100 text-orange-950 dark:bg-orange-900 dark:text-orange-50",
  red: "bg-red-100 text-red-950 dark:bg-red-900 dark:text-red-50",
  purple: "bg-purple-100 text-purple-950 dark:bg-purple-900 dark:text-purple-50",
  pink: "bg-pink-100 text-pink-950 dark:bg-pink-900 dark:text-pink-50",
  grey: "bg-gray-100 text-gray-950 dark:bg-gray-900 dark:text-gray-50",
};

// The same colours as solid dots, for a swatch beside a title. The chips above are too pale to see as a dot.
export const DOTS: Record<BoardColour, string> = {
  blue: "bg-blue-500",
  green: "bg-green-500",
  yellow: "bg-yellow-500",
  orange: "bg-orange-500",
  red: "bg-red-500",
  purple: "bg-purple-500",
  pink: "bg-pink-500",
  grey: "bg-gray-500",
};

const DAY = 24 * 3_600_000;

export function cardsOf(board: Board, listId: string): CardSummary[] {
  return board.cards.filter((item) => item.list_id === listId);
}

export function personName(person: Person): string {
  return person.name ?? person.email;
}

export type DueState = "none" | "done" | "late" | "soon" | "later";

/** The due state in words. The cards, the table, the calendar and the card say it the same way. */
export const DUE_WORDS: Record<DueState, string> = { none: "No date", done: "Done", late: "Late", soon: "Due soon", later: "Due" };

/** A colour's name with a capital letter, as the people see it in a choice. */
export function colourName(colour: BoardColour): string {
  return colour.charAt(0).toUpperCase() + colour.slice(1);
}

export function dueState(card: CardSummary, now: Date): DueState {
  if (!card.due_at) return "none";
  if (card.due_done) return "done";
  const left = Date.parse(card.due_at) - now.getTime();
  if (left < 0) return "late";
  return left <= DAY ? "soon" : "later";
}

/**
 * The board with the card in front of `before` in its list, or at the end when `before` is null
 * or no longer in that list. The cards stay in the order of the lists.
 */
export function moved(board: Board, cardId: string, listId: string, before: string | null): Board {
  const card = board.cards.find((item) => item.id === cardId);
  if (!card) return board;
  const others = board.cards.filter((item) => item.id !== cardId);
  const target = others.filter((item) => item.list_id === listId);
  const at = target.findIndex((item) => item.id === before);
  const placed = { ...card, list_id: listId };
  const next = at < 0 ? [...target, placed] : [...target.slice(0, at), placed, ...target.slice(at)];
  return {
    ...board,
    cards: board.lists.flatMap((list) => (list.id === listId ? next : others.filter((item) => item.list_id === list.id))),
  };
}

/** A date short enough for a card: "5 Jan". */
export function shortDay(iso: string): string {
  return new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short" });
}
