import type { Board, CardSummary } from "@/lib/api";
import { cardsOf } from "@/lib/boards";

export type Rect = { left: number; top: number; right: number; bottom: number };
/** A list on the page with the boxes of its cards. */
export type Area = { id: string; box: Rect; cards: { id: string; box: Rect }[] };
/** Where a card lands: in front of `before` in the list, or at the end of it when `before` is null. */
export type Spot = { listId: string; before: string | null };

function inside(box: Rect, x: number, y: number) {
  return x >= box.left && x < box.right && y >= box.top && y < box.bottom;
}

/** Where a card dragged to (x, y) lands. The dragged card is not a place of its own. */
export function dropAt(lists: Area[], x: number, y: number, dragged: string): Spot | null {
  const list = lists.find((item) => inside(item.box, x, y));
  if (!list) return null;
  const below = list.cards.find((item) => item.id !== dragged && (item.box.top + item.box.bottom) / 2 > y);
  return { listId: list.id, before: below?.id ?? null };
}

/** True when the drop leaves the card where it is: the same list, with the card after it still next. */
export function stays(board: Board, card: CardSummary, spot: Spot): boolean {
  const cards = cardsOf(board, card.list_id);
  const next = cards[cards.findIndex((item) => item.id === card.id) + 1]?.id ?? null;
  return spot.listId === card.list_id && spot.before === next;
}
