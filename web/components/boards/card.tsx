"use client";

import { type PointerEvent as ReactPointerEvent, useId, useState } from "react";
import { Icon } from "@/components/icon";
import type { Board, CardSummary } from "@/lib/api";
import { COLOURS, DUE_WORDS, dueState, personName, shortDay } from "@/lib/boards";
import { colourOf, initials } from "@/lib/presence";
import { MoveCard } from "./move-card";

/** A card in a list: its title opens it, and a Move control beside it serves a keyboard and a screen reader. */
export function CardItem({
  board,
  whole,
  card,
  editable,
  dragging,
  onOpen,
  onMove,
  onStart,
}: {
  board: Board;
  whole: Board;
  card: CardSummary;
  editable: boolean;
  dragging: boolean;
  onOpen: () => void;
  onMove: (listId: string, before: string | null) => void;
  onStart: (event: ReactPointerEvent<HTMLElement>, cardId: string) => void;
}) {
  const [moving, setMoving] = useState(false);
  const form = useId();
  const labels = board.labels.filter((label) => card.label_ids.includes(label.id));
  const people = board.people.filter((person) => card.people_ids.includes(person.user_id));
  const state = dueState(card, new Date());
  const late = state === "late";

  return (
    <li
      data-card-id={card.id}
      onPointerDown={(event) => onStart(event, card.id)}
      className={`rounded-md border border-border bg-surface p-2.5 text-sm select-none ${dragging ? "opacity-50" : ""}`}
    >
      <div className="flex items-start gap-1">
        <button type="button" data-card-title={card.id} className="min-w-0 flex-1 text-left font-medium break-words hover:underline" onClick={onOpen}>
          {card.title}
        </button>
        {editable && (
          <button
            type="button"
            data-no-drag
            data-move-card={card.id}
            className="icon-button -mt-1 -mr-1 text-muted"
            aria-label={`Move ${card.title}`}
            aria-expanded={moving}
            aria-controls={form}
            onClick={() => setMoving(!moving)}
          >
            <Icon name="ellipsis" />
          </button>
        )}
      </div>
      {labels.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-1">
          {labels.map((label) => (
            <span key={label.id} className={`rounded px-1.5 py-0.5 text-xs ${COLOURS[label.colour]}`}>
              {label.name}
            </span>
          ))}
        </div>
      )}
      <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1.5 text-xs text-muted">
        {card.due_at && state !== "none" && (
          <span className={`inline-flex items-center gap-1 ${late ? "text-danger" : ""}`}>
            <Icon name="calendar" className="size-3.5" />
            <span>{`${DUE_WORDS[state]} ${shortDay(card.due_at)}`}</span>
          </span>
        )}
        {card.checklist.total > 0 && (
          <span className="inline-flex items-center gap-1">
            <Icon name="check" className="size-3.5" />
            <span aria-hidden="true">
              {card.checklist.done}/{card.checklist.total}
            </span>
            <span className="sr-only">{`${card.checklist.done} of ${card.checklist.total} checklist items done`}</span>
          </span>
        )}
        {card.comment_count > 0 && (
          <span className="inline-flex items-center gap-1">
            <Icon name="mail" className="size-3.5" />
            {card.comment_count} {card.comment_count === 1 ? "comment" : "comments"}
          </span>
        )}
        {card.file_count > 0 && (
          <span className="inline-flex items-center gap-1">
            <Icon name="link" className="size-3.5" />
            {card.file_count} {card.file_count === 1 ? "file" : "files"}
          </span>
        )}
        {people.length > 0 && (
          <span className="ml-auto flex -space-x-1">
            {people.map((person) => (
              <span
                key={person.user_id}
                className={`flex size-5 items-center justify-center rounded-full text-xs font-medium ring-2 ring-surface ${colourOf(person.user_id)}`}
              >
                <span aria-hidden="true">{initials(personName(person))}</span>
                <span className="sr-only">{personName(person)}</span>
              </span>
            ))}
          </span>
        )}
      </div>
      {editable && (
        <div id={form} data-no-drag>
          {moving && (
            <MoveCard
              board={whole}
              card={card}
              onMove={(listId, before) => {
                setMoving(false);
                onMove(listId, before);
              }}
            />
          )}
        </div>
      )}
    </li>
  );
}
