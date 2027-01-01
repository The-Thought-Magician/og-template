"use client";

import { Icon } from "@/components/icon";
import { useEffect, useId, useRef } from "react";
import { Time } from "@/components/time";
import type { SharedBoard, SharedCard } from "@/lib/api";
import { COLOURS } from "@/lib/boards";
import { Address } from "./card-links";

const list = new Intl.ListFormat("en-GB", { style: "long", type: "conjunction" });

/** One shared card in a native dialog. Nothing in it can be changed. */
export function SharedCardDialog({ board, card, onClose }: { board: SharedBoard; card: SharedCard; onClose: () => void }) {
  const shell = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const labels = board.labels.filter((label) => card.label_ids.includes(label.id));

  useEffect(() => {
    shell.current!.showModal();
  }, []);

  return (
    <dialog
      ref={shell}
      aria-labelledby={titleId}
      className="fixed inset-y-0 right-0 left-auto m-0 hidden h-dvh max-h-dvh w-[44rem] max-w-full flex-col overflow-y-auto border-l border-border bg-surface p-0 text-foreground backdrop:bg-black/40 open:flex"
      onClose={onClose}
      onClick={(event) => {
        if (event.target === shell.current) shell.current.close();
      }}
    >
      <div className="flex flex-col gap-6 p-5 sm:p-6">
        <div className="flex items-start justify-between gap-4">
          <h2 id={titleId} className="break-words text-base font-medium">
            {card.title}
          </h2>
          <button type="button" className="icon-button shrink-0" aria-label="Close" onClick={() => shell.current!.close()}>
            <Icon name="x" />
          </button>
        </div>
        {card.description && <p className="whitespace-pre-wrap break-words">{card.description}</p>}
        {card.due_at && (
          <p>
            <span>{card.due_done ? "Done" : "Due"}:</span> <Time at={card.due_at} />
          </p>
        )}
        {labels.length > 0 && (
          <div className="flex flex-wrap gap-1">
            {labels.map((label) => (
              <span key={label.id} className={`rounded px-2 py-0.5 text-xs ${COLOURS[label.colour]}`}>
                {label.name}
              </span>
            ))}
          </div>
        )}
        {card.people.length > 0 && <p>People: {list.format(card.people)}</p>}
        {card.checklists.map((checklist, index) => (
          <section key={index} className="flex flex-col gap-2" aria-label={checklist.title}>
            <h3 className="font-medium">{checklist.title}</h3>
            <ul className="flex flex-col gap-1">
              {checklist.items.map((item, at) => (
                <li key={at}>
                  <label className="flex items-start gap-2">
                    <input type="checkbox" className="mt-1" checked={item.done} disabled />
                    <span className="break-words">{item.text}</span>
                  </label>
                </li>
              ))}
            </ul>
          </section>
        ))}
        {card.comments.length > 0 && (
          <section className="flex flex-col gap-3" aria-label="Comments">
            <h3 className="font-medium">Comments</h3>
            <ul className="flex flex-col gap-3">
              {card.comments.map((comment, at) => (
                <li key={at}>
                  <p className="text-sm text-muted">
                    <span className="font-medium text-foreground">{comment.name}</span> <Time at={comment.created_at} />
                  </p>
                  <p className="whitespace-pre-wrap break-words">{comment.text}</p>
                </li>
              ))}
            </ul>
          </section>
        )}
        {card.links.length > 0 && (
          <section className="flex flex-col gap-3" aria-label="Links">
            <h3 className="font-medium">Links</h3>
            <ul className="flex flex-col gap-3">
              {card.links.map((link, at) => (
                <li key={at}>
                  <Address link={link} />
                </li>
              ))}
            </ul>
          </section>
        )}
        {card.files > 0 && <p>{`${card.files} ${card.files === 1 ? "file" : "files"}`}</p>}
      </div>
    </dialog>
  );
}
