"use client";

import { useEffect, useRef } from "react";
import type { Board } from "@/lib/api";
import { Column, NewTitle } from "./column";
import { stays } from "./drop";
import { type Act, type Move } from "./use-board";
import { useDrag } from "./use-drag";

/** The columns of a board with their cards. A card is dragged, or moved with its Move control. */
export function Lists({ board, act, move, onOpen }: { board: Board; act: Act; move: Move; onOpen: (cardId: string) => void }) {
  const editable = board.role !== "viewer";
  const area = useRef<HTMLDivElement>(null);
  const { drag, start, cancel } = useDrag(area, editable, (cardId, spot) => {
    const card = board.cards.find((item) => item.id === cardId);
    if (card && !stays(board, card, spot)) void move(cardId, spot.listId, spot.before);
  });

  // A newer reading of the board without the dragged card ends the drag.
  useEffect(() => {
    if (drag && !board.cards.some((card) => card.id === drag.cardId)) cancel();
  }, [board, drag, cancel]);

  return (
    <div role="region" aria-label="Lists" ref={area} className="flex items-start gap-4 overflow-x-auto pb-2">
      {board.lists.map((list, index) => (
        <Column
          key={list.id}
          board={board}
          list={list}
          lists={board.lists}
          index={index}
          act={act}
          move={move}
          onOpen={onOpen}
          drag={drag}
          onStart={start}
        />
      ))}
      {editable && (
        <NewTitle
          label="Title of the new list"
          button="Add list"
          path={`/api/boards/${board.id}/lists`}
          done="Added the list."
          act={act}
          className="panel flex w-72 shrink-0 flex-col gap-2 sm:w-80"
        />
      )}
    </div>
  );
}
