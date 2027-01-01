"use client";

import { useRef } from "react";
import { Ask } from "@/components/ask";
import { api, type Board, type Card } from "@/lib/api";
import { MoveCard } from "./move-card";
import { canChange, Part, type Run } from "./card-parts";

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
  move: (cardId: string, listId: string, before: string | null) => Promise<void>;
  onGone: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  if (!canChange(board)) return card.archived ? <p>This card is archived.</p> : null;

  // Focus goes to the heading after a move, since the button that was used may be gone or disabled.
  // The dialog can go away during the move, when the card is taken to another board; then there is nothing to focus.
  async function moveHere(listId: string, before: string | null) {
    await move(card.id, listId, before);
    heading.current?.focus();
  }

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
    <Part title="Move and archive" headingRef={heading}>
      {!card.archived && <MoveCard key={card.list_id} board={board} card={card} onMove={moveHere} />}
      <div className="flex flex-wrap items-center gap-1">
        <button type="button" className="button-plain" disabled={busy} onClick={toggle}>
          {card.archived ? "Bring back" : "Archive"}
        </button>
        {card.archived && (
          <Ask
            plain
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
