"use client";

import { type PointerEvent as ReactPointerEvent, useId, useState } from "react";
import { Time } from "@/components/time";
import type { Board, CardSummary } from "@/lib/api";
import { COLOURS, DUE_WORDS, dueState, personName } from "@/lib/boards";
import { MoveCard } from "./move-card";

function initials(name: string) {
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((word) => word.charAt(0))
    .join("")
    .toUpperCase();
}

/** A card in a list: its title opens it, and it has a Move control for a keyboard and a screen reader. */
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

  return (
    <li
      data-card-id={card.id}
      onPointerDown={(event) => onStart(event, card.id)}
      className={`select-none rounded-md border border-border bg-background p-3 ${dragging ? "opacity-50" : ""}`}
    >
      <button type="button" data-card-title={card.id} className="break-words text-left font-medium" onClick={onOpen}>
        {card.title}
      </button>
      {labels.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-1">
          {labels.map((label) => (
            <span key={label.id} className={`rounded px-2 py-0.5 text-xs ${COLOURS[label.colour]}`}>
              {label.name}
            </span>
          ))}
        </div>
      )}
      {card.due_at && state !== "none" && (
        <p className="mt-2 text-sm">
          <span>{DUE_WORDS[state]}:</span> <Time at={card.due_at} />
        </p>
      )}
      <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-2 text-sm text-muted">
        {card.checklist.total > 0 && (
          <span>
            <span aria-hidden="true">
              {card.checklist.done}/{card.checklist.total}
            </span>
            <span className="sr-only">{`${card.checklist.done} of ${card.checklist.total} checklist items done`}</span>
          </span>
        )}
        {card.comment_count > 0 && (
          <span>
            {card.comment_count} {card.comment_count === 1 ? "comment" : "comments"}
          </span>
        )}
        {card.file_count > 0 && (
          <span>
            {card.file_count} {card.file_count === 1 ? "file" : "files"}
          </span>
        )}
        {people.length > 0 && (
          <div className="flex flex-wrap gap-1">
            {people.map((person) => (
              <span key={person.user_id} className="rounded-full bg-border px-2 text-xs text-foreground">
                <span aria-hidden="true">{initials(personName(person))}</span>
                <span className="sr-only">{personName(person)}</span>
              </span>
            ))}
          </div>
        )}
        {editable && (
          <button
            type="button"
            data-no-drag
            data-move-card={card.id}
            className="button-quiet ml-auto min-h-8 px-2 py-1 text-sm"
            aria-label={`Move ${card.title}`}
            aria-expanded={moving}
            aria-controls={form}
            onClick={() => setMoving(!moving)}
          >
            Move
          </button>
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
