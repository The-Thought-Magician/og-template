"use client";

import { useId } from "react";
import type { FormQuestion } from "@/lib/api";
import { KIND_WORDS } from "@/lib/form-design";

/**
 * One question in the list of a page. It can be dragged, and every drag has a button too: up, down, to another
 * page, change or remove. Each place a focus can land carries a data-focus name for the builder.
 */
export function QuestionRow({
  question,
  first,
  last,
  pages,
  page,
  disabled,
  onMove,
  onMoveToPage,
  onChange,
  onRemove,
  onDragStart,
  onDragEnd,
  onDrop,
}: {
  question: FormQuestion;
  first: boolean;
  last: boolean;
  pages: number;
  page: number;
  disabled: boolean;
  onMove: (delta: number) => void;
  onMoveToPage: (to: number) => void;
  onChange: () => void;
  onRemove: () => void;
  onDragStart: () => void;
  onDragEnd: () => void;
  onDrop: () => void;
}) {
  const id = useId();
  const words = question.kind === "section" ? `Section: ${question.label}` : question.label;
  const moves = Array.from({ length: pages }, (_, n) => n).filter((n) => n !== page);
  const key = question.key;

  return (
    <li
      data-focus={`q-${key}`}
      tabIndex={-1}
      draggable={!disabled}
      onDragStart={(event) => {
        event.dataTransfer.setData("text/plain", key);
        onDragStart();
      }}
      onDragEnd={onDragEnd}
      onDragOver={(event) => event.preventDefault()}
      onDrop={(event) => {
        event.preventDefault();
        onDrop();
      }}
      className="panel flex flex-wrap items-center gap-2"
    >
      <div className="min-w-0 basis-full">
        <p className="font-medium break-words">{words}</p>
        <p className="text-muted">
          {KIND_WORDS[question.kind]}
          {question.required ? ", required" : ""}
        </p>
      </div>
      <button type="button" data-focus={`up-${key}`} className="button-quiet" disabled={disabled || first} onClick={() => onMove(-1)}>
        Move up
      </button>
      <button type="button" data-focus={`down-${key}`} className="button-quiet" disabled={disabled || last} onClick={() => onMove(1)}>
        Move down
      </button>
      {moves.length > 0 && (
        <>
          <label htmlFor={`${id}-to`} className="sr-only">
            Move to page
          </label>
          <select id={`${id}-to`} className="input" value="" disabled={disabled} onChange={(event) => onMoveToPage(Number(event.target.value))}>
            <option value="">Move to page</option>
            {moves.map((n) => (
              <option key={n} value={n}>
                Page {n + 1}
              </option>
            ))}
          </select>
        </>
      )}
      <button type="button" className="button-quiet" disabled={disabled} aria-label={`Change ${words}`} onClick={onChange}>
        Change
      </button>
      <button type="button" className="button-quiet" disabled={disabled} aria-label={`Remove ${words}`} onClick={onRemove}>
        Remove
      </button>
    </li>
  );
}
