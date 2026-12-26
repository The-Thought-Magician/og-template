"use client";

import { useEffect, useState } from "react";
import { useSession } from "@/components/session";
import { api, type ApiError, type Board, type BoardSummary, type CardSummary } from "@/lib/api";
import { cardsOf } from "@/lib/boards";

/** The card after this one in its list, so that moving it without a change puts it back. */
function nextAfter(board: Board, card: CardSummary): string | null {
  const cards = cardsOf(board, card.list_id);
  return cards[cards.findIndex((item) => item.id === card.id) + 1]?.id ?? null;
}

/** A form to move a card to a board, a list and a place. It also lets a keyboard or screen reader move it. */
export function MoveCard({ board, card, onMove }: { board: Board; card: CardSummary; onMove: (listId: string, before: string | null) => void }) {
  const { fail } = useSession();
  const [boards, setBoards] = useState<BoardSummary[] | null>(null);
  const [boardId, setBoardId] = useState(board.id);
  const [listId, setListId] = useState(card.list_id);
  const [before, setBefore] = useState<string | null>(() => nextAfter(board, card));
  const [other, setOther] = useState<{ id: string; board: Board } | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    api<BoardSummary[]>("GET", `/api/teams/${board.team_id}/boards`).then(setBoards, (failure: ApiError) => setError(fail(failure)));
  }, [board.team_id, fail]);

  // A board chosen earlier may answer late; only the last one chosen is used.
  useEffect(() => {
    if (boardId === board.id) return;
    let ignore = false;
    api<Board>("GET", `/api/boards/${boardId}`).then(
      (answer) => {
        if (ignore) return;
        setOther({ id: boardId, board: answer });
        setListId(answer.lists[0]?.id ?? "");
        setBefore(null);
      },
      (failure: ApiError) => {
        if (!ignore) setError(fail(failure));
      },
    );
    return () => {
      ignore = true;
    };
  }, [boardId, board.id, fail]);

  const shown = boardId === board.id ? board : other?.id === boardId ? other.board : null;
  // The place is the card's own when it stays where it is, so that moving it without a change does nothing.
  const others = shown ? cardsOf(shown, listId).filter((item) => item.id !== card.id) : [];
  const position = (before === null ? others.length : others.findIndex((item) => item.id === before)) + 1;
  const choices: Pick<Board, "id" | "title">[] = boards ? boards.filter((item) => item.id === board.id || !item.archived) : [board];

  function pickBoard(id: string) {
    setBoardId(id);
    setListId(id === board.id ? card.list_id : "");
    setBefore(null);
  }

  return (
    <>
      <form
        aria-label="Move the card"
        className="mt-3 flex flex-wrap items-end gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          onMove(listId, before);
        }}
      >
        <label className="flex flex-col gap-1">
          Board
          <select className="input" value={boardId} onChange={(event) => pickBoard(event.target.value)}>
            {choices.map((item) => (
              <option key={item.id} value={item.id}>
                {item.title}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1">
          List
          <select
            className="input"
            value={listId}
            onChange={(event) => {
              setListId(event.target.value);
              setBefore(null);
            }}
          >
            {(shown?.lists ?? []).map((item) => (
              <option key={item.id} value={item.id}>
                {item.title}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1">
          Position
          <select className="input" value={position} onChange={(event) => setBefore(others[Number(event.target.value) - 1]?.id ?? null)}>
            {Array.from({ length: others.length + 1 }, (_, index) => (
              <option key={index + 1} value={index + 1}>
                {index + 1}
              </option>
            ))}
          </select>
        </label>
        <button className="button-quiet" disabled={!shown || !listId}>
          Move
        </button>
      </form>
      {error && (
        <p role="alert" className="mt-2">
          {error}
        </p>
      )}
    </>
  );
}
