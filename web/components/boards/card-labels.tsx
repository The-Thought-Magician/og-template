"use client";

import { useId, useRef, useState } from "react";
import { api, type Board, type Card, type Label } from "@/lib/api";
import { COLOURS } from "@/lib/boards";
import { LabelChanges } from "./card-label-changes";
import { canChange, Part, type Report, type Run } from "./card-parts";

/** The labels of the board, ticked on the card as checkboxes. One button opens the changes to them. */
export function Labels({ board, card, run, busy, report }: { board: Board; card: Card; run: Run; busy: boolean; report: Report }) {
  const member = canChange(board);
  const heading = useRef<HTMLHeadingElement>(null);
  const panel = useId();
  const [open, setOpen] = useState(false);
  const onCard = board.labels.filter((label) => card.label_ids.includes(label.id));

  async function tick(label: Label, adding: boolean) {
    await run(
      () => api(adding ? "POST" : "DELETE", `/api/cards/${card.id}/labels/${label.id}`),
      adding ? `Added the label ${label.name}.` : `Removed the label ${label.name}.`,
    );
  }

  if (!member)
    return (
      <Part title="Labels" headingRef={heading}>
        {onCard.length === 0 ? (
          <p>No labels.</p>
        ) : (
          <ul className="flex flex-wrap gap-2">
            {onCard.map((label) => (
              <li key={label.id} className={`rounded-md px-2 py-0.5 text-sm ${COLOURS[label.colour]}`}>
                {label.name}
              </li>
            ))}
          </ul>
        )}
      </Part>
    );

  return (
    <Part
      title="Labels"
      headingRef={heading}
      action={
        <button
          type="button"
          className="button-plain shrink-0"
          aria-expanded={open}
          aria-controls={panel}
          disabled={busy}
          onClick={() => setOpen(!open)}
        >
          Change the labels
        </button>
      }
    >
      <ul className="flex flex-col gap-2">
        {board.labels.map((label) => (
          <li key={label.id}>
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={card.label_ids.includes(label.id)}
                disabled={busy}
                onChange={(event) => tick(label, event.target.checked)}
              />
              <span className={`rounded-md px-2 py-0.5 text-sm ${COLOURS[label.colour]}`}>{label.name}</span>
            </label>
          </li>
        ))}
      </ul>
      <div id={panel}>
        {open && <LabelChanges board={board} busy={busy} run={run} report={report} onGone={() => heading.current!.focus()} />}
      </div>
    </Part>
  );
}
