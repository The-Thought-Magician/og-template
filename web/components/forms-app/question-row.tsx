"use client";

import { useId } from "react";
import type { FormQuestion } from "@/lib/api";
import { KIND_WORDS } from "@/lib/form-design";

/**
 * One question in the list of a page. Moving is by the buttons, so a keyboard does it too: up, down, to
 * another page, change or remove.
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
}) {
  const id = useId();
  const words = question.kind === "section" ? `Section: ${question.label}` : question.label;
  const moves = Array.from({ length: pages }, (_, at) => at).filter((at) => at !== page);

  return (
    <li className="panel flex flex-wrap items-center gap-2">
      <div className="min-w-0 flex-1">
        <p className="font-medium break-words">{words}</p>
        <p className="text-muted">
          {KIND_WORDS[question.kind]}
          {question.required ? ", required" : ""}
        </p>
      </div>
      <button type="button" className="button-quiet" disabled={disabled || first} onClick={() => onMove(-1)}>
        Move up
      </button>
      <button type="button" className="button-quiet" disabled={disabled || last} onClick={() => onMove(1)}>
        Move down
      </button>
      {moves.length > 0 && (
        <>
          <label htmlFor={`${id}-to`} className="sr-only">
            Move to page
          </label>
          <select id={`${id}-to`} className="input" value="" disabled={disabled} onChange={(event) => onMoveToPage(Number(event.target.value))}>
            <option value="">Move to page</option>
            {moves.map((at) => (
              <option key={at} value={at}>
                Page {at + 1}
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
