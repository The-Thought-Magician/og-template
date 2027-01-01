"use client";

import { useEffect, useRef, useState } from "react";
import { Time } from "@/components/time";
import type { SharedBoard, SharedCard } from "@/lib/api";
import { COLOURS, DOTS } from "@/lib/boards";
import { SharedCardDialog } from "./shared-card";

/** The lists side by side, read only. A card opens in a dialog; closing it gives the focus back to the card's button. */
export function SharedBoardView({ board }: { board: SharedBoard }) {
  const [shown, setShown] = useState<SharedCard | null>(null);
  const opener = useRef<HTMLElement | null>(null);

  useEffect(() => {
    if (!shown) opener.current?.focus();
  }, [shown]);

  return (
    <>
      <div className="flex items-center gap-3">
        <span aria-hidden="true" className={`size-3 shrink-0 rounded-full ${DOTS[board.colour]}`} />
        <h1 className="break-words">{board.title}</h1>
      </div>
      <div className="mt-6 flex gap-4 overflow-x-auto pb-4">
        {board.lists.map((list) => (
          <section key={list.id} aria-label={list.title} className="flex w-64 shrink-0 flex-col gap-2 self-stretch rounded-lg bg-border/25 p-2 sm:w-72">
            <h2 className="text-sm font-medium">{list.title}</h2>
            <ul className="flex flex-col gap-3">
              {board.cards
                .filter((card) => card.list_id === list.id)
                .map((card) => (
                  <li key={card.id} className="rounded-md border border-border bg-background p-3">
                    <button
                      type="button"
                      className="break-words text-left font-medium"
                      onClick={(event) => {
                        opener.current = event.currentTarget;
                        setShown(card);
                      }}
                    >
                      {card.title}
                    </button>
                    {card.label_ids.length > 0 && (
                      <div className="mt-2 flex flex-wrap gap-1">
                        {board.labels
                          .filter((label) => card.label_ids.includes(label.id))
                          .map((label) => (
                            <span key={label.id} className={`rounded px-2 py-0.5 text-xs ${COLOURS[label.colour]}`}>
                              {label.name}
                            </span>
                          ))}
                      </div>
                    )}
                    {card.due_at && (
                      <p className="mt-2 text-sm">
                        <span>{card.due_done ? "Done" : "Due"}:</span> <Time at={card.due_at} />
                      </p>
                    )}
                  </li>
                ))}
            </ul>
          </section>
        ))}
      </div>
      {shown && <SharedCardDialog card={shown} board={board} onClose={() => setShown(null)} />}
    </>
  );
}
