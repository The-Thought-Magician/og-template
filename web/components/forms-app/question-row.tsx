"use client";

import { Icon } from "@/components/icon";
import type { FormQuestion } from "@/lib/api";
import { KIND_WORDS } from "@/lib/form-design";

/**
 * One question in the list of a page. It can be dragged. The row shows one word-button, Change, and a menu
 * with the rarer moves: up, down, to another page, and remove. The menu is a native list laid over an icon,
 * so a keyboard and a phone use the system's own list.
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
  const words = question.kind === "section" ? `Section: ${question.label}` : question.label;
  const moves = Array.from({ length: pages }, (_, n) => n).filter((n) => n !== page);
  const key = question.key;

  // The values are words for the code, not for the screen: the option text says what happens.
  function act(value: string) {
    if (value === "up") onMove(-1);
    else if (value === "down") onMove(1);
    else if (value === "remove") onRemove();
    else onMoveToPage(Number(value.slice("page-".length)));
  }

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
      className="list-row"
    >
      <div className="min-w-0 flex-1">
        <p className="font-medium break-words">{words}</p>
        <p className="text-xs text-muted">
          {KIND_WORDS[question.kind]}
          {question.required ? ", required" : ""}
        </p>
      </div>
      <button type="button" className="button-quiet" disabled={disabled} aria-label={`Change ${words}`} onClick={onChange}>
        Change
      </button>
      <div className="relative inline-flex size-9 shrink-0 items-center justify-center rounded-md hover:bg-border/40 focus-within:ring-2 focus-within:ring-accent pointer-coarse:size-11">
        <Icon name="ellipsis" />
        <select
          data-focus={`more-${key}`}
          aria-label={`More actions for ${words}`}
          value=""
          disabled={disabled}
          className="absolute inset-0 size-full cursor-pointer opacity-0 disabled:cursor-default"
          onChange={(event) => act(event.target.value)}
        >
          <option value="" disabled>
            More actions
          </option>
          <option value="up" disabled={first}>
            Move up
          </option>
          <option value="down" disabled={last}>
            Move down
          </option>
          {moves.map((n) => (
            <option key={n} value={`page-${n}`}>
              {`Move to page ${n + 1}`}
            </option>
          ))}
          <option value="remove">Remove</option>
        </select>
      </div>
    </li>
  );
}
