"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";
import { Icon } from "@/components/icon";
import { useSession } from "@/components/session";
import { api, type ApiError, type Board, type Card } from "@/lib/api";
import { Actions } from "./card-actions";
import { Activity } from "./card-activity";
import { Checklists } from "./card-checklists";
import { Comments } from "./card-comments";
import { Details } from "./card-details";
import { Files } from "./card-files";
import { Labels } from "./card-labels";
import { Links } from "./card-links";
import { People } from "./card-people";
import { type Report, type Run } from "./card-parts";
import { Title } from "./card-title";
import type { Act, Move } from "./use-board";

/** What the last reading of a card answered. A failed reading keeps the card that was on screen. */
type Reading = { id: string; card?: Card; missing?: true; failure?: string };

const list = new Intl.ListFormat("en-GB", { style: "long", type: "conjunction" });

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
  // The element that had focus when the dialog opened. Focus goes back to it once, when the dialog goes away.
  const opener = useRef<HTMLElement | null>(null);
  // The card now open, for the title button that takes the focus when the opener is gone.
  const current = useRef(cardId);
  const back = useRef(false);
  const titleId = useId();
  const questionId = useId();
  const [reading, setReading] = useState<Reading | null>(null);
  // What each part has not saved, by its key. An empty name means nothing is unsaved there.
  const [unsaved, setUnsaved] = useState<Record<string, string>>({});
  // The same report, written at once, so Escape never reads a list that is a render behind the typing.
  const pending = useRef<Record<string, string>>({});
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [news, setNews] = useState("");
  const [error, setError] = useState("");

  // When the opener is gone, the focus goes to the card's title button where it is now, else to the page's heading.
  const giveBack = useCallback(() => {
    if (back.current) return;
    back.current = true;
    if (opener.current!.isConnected) {
      opener.current!.focus();
      return;
    }
    const title = document.querySelector<HTMLElement>(`[data-card-title="${current.current}"]`);
    (title ?? document.querySelector<HTMLElement>("h1"))?.focus();
  }, []);

  useEffect(() => {
    current.current = cardId;
  }, [cardId]);

  useEffect(() => {
    back.current = false;
    opener.current = document.activeElement as HTMLElement;
    shell.current!.showModal();
    // The page can take the dialog away without a close event, for example on Back.
    return giveBack;
  }, [giveBack]);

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

  const report = useCallback<Report>((key, name) => {
    pending.current = { ...pending.current, [key]: name };
    setUnsaved((previous) => ({ ...previous, [key]: name }));
  }, []);
  const unsavedNames = [...new Set(Object.values(unsaved).filter(Boolean))];
  const showQuestion = asking && unsavedNames.length > 0;

  function closed() {
    giveBack();
    onClose();
  }

  // It reads the newest names from the ref, so it never needs to be made again.
  const requestClose = useCallback(() => {
    if (Object.values(pending.current).some(Boolean)) setAsking(true);
    else shell.current!.close();
  }, []);

  useEffect(() => {
    // Chrome closes a dialog by force on Escape when the person has not clicked or typed since the last close, and then
    // the cancel event cannot be stopped and unsaved text is lost. So Escape is taken here, from the document, with the
    // newest unsaved names, and the listener goes away with the dialog.
    function escape(event: KeyboardEvent) {
      if (event.key !== "Escape" || event.isComposing || event.defaultPrevented || !shell.current?.open) return;
      event.preventDefault();
      requestClose();
    }
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [requestClose]);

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

  // The board answers the sentence of a failed move, or nothing when the card was moved.
  async function moveCard(cardId: string, listId: string, before: string | null) {
    const failed = await move(cardId, listId, before);
    setNews(failed ? "" : "Moved the card.");
    setError(failed);
  }

  return (
    <dialog
      ref={shell}
      aria-labelledby={titleId}
      className="fixed inset-y-0 right-0 left-auto m-0 hidden h-dvh max-h-dvh w-[44rem] max-w-full flex-col border-l border-border bg-surface p-0 text-foreground backdrop:bg-black/40 open:flex"
      onCancel={(event) => {
        event.preventDefault();
        requestClose();
      }}
      onClose={closed}
      onClick={(event) => {
        if (event.target === shell.current) requestClose();
      }}
    >
      <div className="flex items-start justify-between gap-3 border-b border-border px-4 py-3">
        {card ? (
          <Title id={titleId} board={board} card={card} run={run} busy={busy} report={report} />
        ) : (
          <h2 id={titleId} className="text-base">
            Card
          </h2>
        )}
        <button type="button" className="icon-button shrink-0" aria-label="Close" onClick={requestClose}>
          <Icon name="x" />
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto p-4 text-sm">
        <p role="status" className="empty:hidden">
          {news}
        </p>
        {error && <p role="alert" className="mt-3">{error}</p>}
        {failure && <p role="alert" className="mt-3">{failure}</p>}
        {showQuestion && (
          <div role="group" aria-labelledby={questionId} className="mt-3 flex flex-col gap-2">
            <p id={questionId}>Leave without saving {list.format(unsavedNames)}?</p>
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
        {missing && <p className="mt-3">This card is no longer here.</p>}
        {!card && !missing && !failure && <p className="mt-3">Loading</p>}
        {card && (
          <div className="mt-4 grid gap-6 lg:grid-cols-[minmax(0,1fr)_16rem]">
            <div className="flex min-w-0 flex-col gap-6">
              <Details only="description" board={board} card={card} run={run} busy={busy} report={report} />
              <Checklists board={board} card={card} run={run} busy={busy} report={report} />
              <Comments board={board} card={card} run={run} busy={busy} report={report} />
              {card.links.length > 0 && <Links board={board} card={card} run={run} busy={busy} />}
              <Activity board={board} card={card} />
            </div>
            <aside aria-label="Card details" className="flex min-w-0 flex-col gap-4">
              <Details only="due" board={board} card={card} run={run} busy={busy} report={report} />
              <Labels board={board} card={card} run={run} busy={busy} report={report} />
              <People board={board} card={card} run={run} busy={busy} />
              {config.files && <Files board={board} card={card} run={run} busy={busy} />}
              <Actions board={board} card={card} run={run} busy={busy} move={moveCard} onGone={() => shell.current!.close()} />
            </aside>
          </div>
        )}
      </div>
    </dialog>
  );
}
