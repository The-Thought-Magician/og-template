"use client";

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { Board } from "@/lib/api";
import { AddButton, Column, NewTitle } from "./column";
import { stays } from "./drop";
import { type Act, type Move } from "./use-board";
import { useDrag } from "./use-drag";

/** A move from a card's form. Once it has settled, focus goes back to that card's Move control. */
type Return = { cardId: string; settled: boolean };

/**
 * The columns of a board with their cards. A card is dragged, or moved with its Move control.
 * `board` may show fewer cards than `whole` because of a filter; the Move form works on `whole`.
 */
export function Lists({
  board,
  whole,
  act,
  move,
  onOpen,
  filtered,
}: {
  board: Board;
  whole: Board;
  act: Act;
  move: Move;
  onOpen: (cardId: string) => void;
  /** Whether a filter is on, so that a new card may be hidden by it. */
  filtered: boolean;
}) {
  const editable = board.role !== "viewer";
  const area = useRef<HTMLDivElement>(null);
  const back = useRef<Return | null>(null);
  const [addingList, setAddingList] = useState(false);
  const { drag, start, cancel, ghost } = useDrag(area, editable, (cardId, spot) => {
    const card = board.cards.find((item) => item.id === cardId);
    if (card && !stays(board, card, spot)) void move(cardId, spot.listId, spot.before);
  });

  // A newer reading of the board without the dragged card ends the drag.
  useLayoutEffect(() => {
    if (drag && !board.cards.some((card) => card.id === drag.cardId)) cancel();
  }, [board, drag, cancel]);

  // The card's form has moved the card. The focus went with its form, so it goes back once the move has settled.
  // A reading that comes after the settled move is the last one, so the effect runs after the card is in place.
  useEffect(() => {
    const pending = back.current;
    if (!pending?.settled) return;
    back.current = null;
    if (document.activeElement !== document.body) return;
    const control = area.current!.querySelector<HTMLElement>(`[data-move-card="${pending.cardId}"]`);
    (control ?? area.current!).focus();
  }, [board]);

  const formMove: Move = async (cardId, listId, before) => {
    const pending = { cardId, settled: false };
    back.current = pending;
    const failure = await move(cardId, listId, before);
    pending.settled = true;
    return failure;
  };

  const dragged = drag ? board.cards.find((card) => card.id === drag.cardId) : undefined;

  return (
    <div role="region" aria-label="Lists" tabIndex={-1} ref={area} className="relative flex min-h-[60dvh] flex-1 items-stretch gap-3 overflow-x-auto pb-2 lg:min-h-0">
      <div
        ref={ghost}
        aria-hidden="true"
        hidden={!drag}
        className="pointer-events-none fixed top-0 left-0 z-50 max-w-48 rounded-md border border-border bg-surface px-3 py-2 text-sm"
      >
        {dragged?.title}
      </div>
      {board.lists.map((list, index) => (
        <Column
          key={list.id}
          board={board}
          whole={whole}
          list={list}
          lists={board.lists}
          index={index}
          act={act}
          move={formMove}
          onOpen={onOpen}
          filtered={filtered}
          drag={drag}
          onStart={start}
          onArchived={() => area.current!.focus()}
        />
      ))}
      {editable &&
        (addingList ? (
          <NewTitle
            label="Title of the new list"
            button="Add list"
            path={`/api/boards/${board.id}/lists`}
            done="Added the list."
            act={act}
            className="flex w-64 shrink-0 flex-col gap-2 self-start rounded-lg border border-border p-2 sm:w-72"
            onDone={() => setAddingList(false)}
          />
        ) : (
          <div className="w-64 shrink-0 self-start sm:w-72">
            <AddButton label="Add a list" open={addingList} onOpen={() => setAddingList(true)} />
          </div>
        ))}
    </div>
  );
}
