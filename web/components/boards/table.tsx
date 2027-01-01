"use client";

import { useState } from "react";
import type { Board, CardSummary } from "@/lib/api";
import { COLOURS, DUE_WORDS, dueState, personName, shortDay } from "@/lib/boards";

type Key = "title" | "list" | "due";
type Sort = { key: Key; ascending: boolean };

/** The cards in the order of the sort. Without a sort they keep the order of the board. */
function sorted(board: Board, sort: Sort | null): CardSummary[] {
  if (!sort) return board.cards;
  const sign = sort.ascending ? 1 : -1;
  // The position of a list on the board decides the order of its cards, not the list's name.
  const place = (card: CardSummary) => board.lists.findIndex((list) => list.id === card.list_id);
  return [...board.cards].sort((a, b) => {
    if (sort.key === "list") return sign * (place(a) - place(b));
    if (sort.key === "title") return sign * a.title.localeCompare(b.title);
    // A card without a date goes last whichever way the dates are sorted.
    if (!a.due_at || !b.due_at) return Number(!a.due_at) - Number(!b.due_at);
    return sign * (Date.parse(a.due_at) - Date.parse(b.due_at));
  });
}

/** The sort after a click on a column: a new column goes up first, the same column turns around. */
function next(sort: Sort | null, key: Key): Sort {
  return sort?.key === key ? { key, ascending: !sort.ascending } : { key, ascending: true };
}

function SortHeader({ label, column, sort, onSort }: { label: string; column: Key; sort: Sort | null; onSort: (next: Sort) => void }) {
  const shown = sort?.key === column ? sort : null;
  return (
    <th scope="col" aria-sort={shown ? (shown.ascending ? "ascending" : "descending") : undefined} className="py-1.5 pr-3 font-medium">
      <button type="button" className="text-left font-medium hover:underline focus:underline" onClick={() => onSort(next(sort, column))}>
        {label}
      </button>
      {shown && <span aria-hidden="true"> {shown.ascending ? "↑" : "↓"}</span>}
    </th>
  );
}

/** The cards as a table. Title, list and due date can be sorted; the rest is read only. */
export function TableView({ board, onOpen }: { board: Board; onOpen: (cardId: string) => void }) {
  const [sort, setSort] = useState<Sort | null>(null);
  const now = new Date();
  const titles = new Map(board.lists.map((list) => [list.id, list.title] as const));

  return (
    <div className="max-h-[70dvh] overflow-auto rounded-lg border border-border">
      <table className="w-full text-left text-sm">
        <caption className="mb-2 text-left text-xs text-muted">Cards on {board.title}</caption>
        <thead className="sticky top-0 z-[1] bg-surface">
          <tr className="border-b border-border">
            <SortHeader label="Title" column="title" sort={sort} onSort={setSort} />
            <SortHeader label="List" column="list" sort={sort} onSort={setSort} />
            <th scope="col" className="py-1.5 pr-3 font-medium">
              Labels
            </th>
            <th scope="col" className="py-1.5 pr-3 font-medium">
              People
            </th>
            <SortHeader label="Due" column="due" sort={sort} onSort={setSort} />
            <th scope="col" className="py-1.5 font-medium">
              Checklist
            </th>
          </tr>
        </thead>
        <tbody>
          {board.cards.length === 0 ? (
            <tr>
              <td colSpan={6} className="py-3 text-muted">
                No cards.
              </td>
            </tr>
          ) : (
            sorted(board, sort).map((card) => {
              const labels = board.labels.filter((label) => card.label_ids.includes(label.id));
              const names = board.people.filter((person) => card.people_ids.includes(person.user_id)).map(personName);
              return (
                <tr key={card.id} className="border-b border-border align-top hover:bg-border/40">
                  <th scope="row" className="py-1.5 pr-3 font-normal">
                    <button type="button" className="break-words text-left font-medium" onClick={() => onOpen(card.id)}>
                      {card.title}
                    </button>
                  </th>
                  <td className="py-1.5 pr-3">{titles.get(card.list_id)}</td>
                  <td className="py-1.5 pr-3">
                    {labels.map((label) => (
                      <span key={label.id} className={`mr-1 rounded px-2 py-0.5 text-xs ${COLOURS[label.colour]}`}>
                        {label.name}
                      </span>
                    ))}
                  </td>
                  <td className="py-1.5 pr-3">{names.length > 0 ? names.join(", ") : "Nobody"}</td>
                  <td className="py-1.5 pr-3">
                    {card.due_at && <>{shortDay(card.due_at)}, </>}
                    <span>{DUE_WORDS[dueState(card, now)]}</span>
                  </td>
                  <td className="py-1.5">{card.checklist.total > 0 ? `${card.checklist.done} of ${card.checklist.total}` : "None"}</td>
                </tr>
              );
            })
          )}
        </tbody>
      </table>
    </div>
  );
}
