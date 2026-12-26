"use client";

import { useEffect, useId, useRef, useState } from "react";
import { useSession } from "@/components/session";
import { api, type ApiError, type Board, type Card } from "@/lib/api";
import { Actions } from "./card-actions";
import { Activity } from "./card-activity";
import { Checklists } from "./card-checklists";
import { Comments } from "./card-comments";
import { type Draft, Details } from "./card-details";
import { Files } from "./card-files";
import { Labels } from "./card-labels";
import { People } from "./card-people";
import type { Run } from "./card-parts";
import type { Act, Move } from "./use-board";

/** What the last reading of a card answered. A failed reading keeps the card that was on screen. */
type Reading = { id: string; card?: Card; missing?: true; failure?: string };

/** One card over the board. It reads the card again whenever the board is read again. */
export function CardDialog({
  board,
  cardId,
  version,
  act,
  move,
  onClose,
}: {
  board: Board;
  cardId: string;
  version: number;
  act: Act;
  move: Move;
  onClose: () => void;
}) {
  const { config, fail } = useSession();
  const shell = useRef<HTMLDialogElement>(null);
  // The element that had focus when the dialog opened; it gets focus back when the dialog closes.
  const opener = useRef<HTMLElement | null>(null);
  const titleId = useId();
  const questionId = useId();
  const [reading, setReading] = useState<Reading | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [news, setNews] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    opener.current = document.activeElement as HTMLElement;
    shell.current!.showModal();
  }, []);

  useEffect(() => {
    // A reading that is overtaken by a newer one, or by another card, is dropped when it answers.
    let ignore = false;
    api<Card>("GET", `/api/cards/${cardId}`).then(
      (card) => {
        if (!ignore) setReading({ id: cardId, card });
      },
      (failed: ApiError) => {
        if (ignore) return;
        if (failed.status === 404) {
          setReading({ id: cardId, missing: true });
          return;
        }
        const failure = fail(failed);
        setReading((previous) => ({ id: cardId, card: previous?.id === cardId ? previous.card : undefined, failure }));
      },
    );
    return () => {
      ignore = true;
    };
  }, [cardId, version, fail]);

  const shown = reading?.id === cardId ? reading : null;
  const card = shown?.card;
  const missing = shown?.missing;
  const failure = shown?.failure;
  const moved = card !== undefined && card.board_id !== board.id;

  useEffect(() => {
    // The card is now on another board, so it is no longer here.
    if (moved) shell.current!.close();
  }, [moved]);

  // Closing asks first when the description has changes that are not saved.
  const unsaved = card !== undefined && draft !== null && draft.card === card.id && draft.text !== card.description;

  function closed() {
    opener.current!.focus();
    onClose();
  }

  function requestClose() {
    if (unsaved) setAsking(true);
    else shell.current!.close();
  }

  const run: Run = async (change, done = "", note = "") => {
    setBusy(true);
    setNews("");
    setError("");
    let failed = "";
    const worked = await act(
      () =>
        change().catch((reason: unknown) => {
          failed = `${fail(reason)} ${note}`.trim();
          throw reason;
        }),
      done,
    );
    setNews(worked ? done : "");
    setError(failed);
    setBusy(false);
    return worked;
  };

  return (
    <dialog
      ref={shell}
      aria-labelledby={titleId}
      className="panel m-auto max-h-[90vh] w-[min(48rem,calc(100%-2rem))] overflow-y-auto p-0 backdrop:bg-black/50"
      onCancel={(event) => {
        event.preventDefault();
        requestClose();
      }}
      onClose={closed}
      onClick={(event) => {
        if (event.target === shell.current) requestClose();
      }}
    >
      <div className="flex flex-col gap-6 p-5 sm:p-6">
        <div className="flex items-start justify-between gap-4">
          <h2 id={titleId} className="text-xl font-medium">
            {card?.title ?? "Card"}
          </h2>
          <button type="button" className="button-quiet shrink-0" onClick={requestClose}>
            Close
          </button>
        </div>
        <p role="status">{news}</p>
        {error && <p role="alert">{error}</p>}
        {failure && <p role="alert">{failure}</p>}
        {asking && (
          <div role="group" aria-labelledby={questionId} className="flex flex-col gap-2">
            <p id={questionId}>Leave without saving the description?</p>
            <div className="flex flex-wrap gap-3">
              <button type="button" className="button" onClick={() => shell.current!.close()}>
                Leave without saving
              </button>
              <button type="button" className="button-quiet" autoFocus onClick={() => setAsking(false)}>
                Keep editing
              </button>
            </div>
          </div>
        )}
        {missing && <p>This card is no longer here.</p>}
        {!card && !missing && !failure && <p>Loading</p>}
        {card && (
          <>
            <Details board={board} card={card} run={run} busy={busy} draft={draft} setDraft={setDraft} />
            <Labels board={board} card={card} run={run} busy={busy} />
            <People board={board} card={card} run={run} busy={busy} />
            <Checklists board={board} card={card} run={run} busy={busy} />
            <Comments board={board} card={card} run={run} busy={busy} />
            {config.files && <Files board={board} card={card} run={run} busy={busy} />}
            <Actions board={board} card={card} run={run} busy={busy} move={move} onGone={() => shell.current!.close()} />
            <Activity board={board} card={card} />
          </>
        )}
      </div>
    </dialog>
  );
}
