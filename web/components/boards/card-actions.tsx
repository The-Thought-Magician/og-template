"use client";

import { Ask } from "@/components/ask";
import { api, type Board, type Card } from "@/lib/api";
import { MoveCard } from "./move-card";
import { canChange, Part, type Run } from "./card-parts";
import type { Move } from "./use-board";

/** Moves the card, archives it, brings it back and deletes it once it is archived. */
export function Actions({
  board,
  card,
  run,
  busy,
  move,
  onGone,
}: {
  board: Board;
  card: Card;
  run: Run;
  busy: boolean;
  move: Move;
  onGone: () => void;
}) {
  if (!canChange(board)) return card.archived ? <p>This card is archived.</p> : null;

  async function toggle() {
    await run(
      () => api("POST", `/api/cards/${card.id}`, { archived: !card.archived }),
      card.archived ? "Brought the card back." : "Archived the card.",
    );
  }

  async function remove() {
    if (await run(() => api("DELETE", `/api/cards/${card.id}`), "Deleted the card.")) onGone();
  }

  return (
    <Part title="Move and archive">
      {!card.archived && (
        <MoveCard key={card.list_id} board={board} card={card} onMove={(listId, before) => move(card.id, listId, before)} />
      )}
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" className="button-quiet" onClick={toggle}>
          {card.archived ? "Bring back" : "Archive"}
        </button>
        {card.archived && (
          <Ask
            label="Delete"
            name="Delete the card"
            question="Delete this card for good? This cannot be undone."
            yes="Yes, delete"
            no="Keep it"
            disabled={busy}
            onYes={remove}
          />
        )}
      </div>
    </Part>
  );
}
