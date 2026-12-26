"use client";

import { useState } from "react";
import type { Board, CardSummary } from "@/lib/api";
import { dueState } from "@/lib/boards";

const WORDS: Record<ReturnType<typeof dueState>, string> = {
  none: "No date",
  done: "Done",
  late: "Late",
  soon: "Due soon",
  later: "Due",
};

type Dated = CardSummary & { due_at: string };
type Cell = { date: Date; key: string; inMonth: boolean };

/** The day of an instant in the person's own time zone, as YYYY-MM-DD. */
function keyOf(date: Date): string {
  const pad = (part: number) => String(part).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

/** The first day of the month that holds `date`. */
function monthOf(date: Date): Date {
  return new Date(date.getFullYear(), date.getMonth(), 1);
}

/** The cards with a due date, by the day they fall on, the earliest first. */
function daysOf(board: Board): Map<string, CardSummary[]> {
  const dated = board.cards
    .filter((card): card is Dated => card.due_at !== null)
    .sort((a, b) => Date.parse(a.due_at) - Date.parse(b.due_at));
  const days = new Map<string, CardSummary[]>();
  for (const card of dated) {
    const key = keyOf(new Date(card.due_at));
    days.set(key, [...(days.get(key) ?? []), card]);
  }
  return days;
}

/** The weeks of a month, Monday first. Days before and after the month are cells too, marked as outside it. */
function weeksOf(shown: Date): Cell[][] {
  const year = shown.getFullYear();
  const month = shown.getMonth();
  // Monday is 0 and Sunday is 6. Each day is counted with the calendar, never by adding 24 hours.
  const offset = (shown.getDay() + 6) % 7;
  const days = new Date(year, month + 1, 0).getDate();
  const weeks = Math.ceil((offset + days) / 7);
  const cells = Array.from({ length: weeks * 7 }, (_, index) => {
    const date = new Date(year, month, index - offset + 1);
    return { date, key: keyOf(date), inMonth: date.getMonth() === month };
  });
  return Array.from({ length: weeks }, (_, week) => cells.slice(week * 7, week * 7 + 7));
}

/** A card on a day, with its due state in words. */
function Entry({ card, now, onOpen }: { card: CardSummary; now: Date; onOpen: (cardId: string) => void }) {
  return (
    <li className="mt-1">
      <button type="button" className="break-words text-left font-medium" onClick={() => onOpen(card.id)}>
        {card.title}
      </button>
      <span className="block text-xs text-muted">{WORDS[dueState(card, now)]}</span>
    </li>
  );
}

/** One month of the cards with a due date. A table on a wide screen; on a phone, the days that have cards. */
export function CalendarView({ board, onOpen }: { board: Board; onOpen: (cardId: string) => void }) {
  const [shown, setShown] = useState(() => monthOf(new Date()));
  const now = new Date();
  const days = daysOf(board);
  const cardsOn = (key: string) => days.get(key) ?? [];
  const weeks = weeksOf(shown);
  const name = new Intl.DateTimeFormat(undefined, { month: "long", year: "numeric" }).format(shown);
  const weekday = new Intl.DateTimeFormat(undefined, { weekday: "long" });
  const dayName = new Intl.DateTimeFormat(undefined, { weekday: "long", month: "long", day: "numeric" });
  const listed = weeks
    .flat()
    .filter((cell) => cell.inMonth)
    .map((cell) => ({ cell, cards: cardsOn(cell.key) }))
    .filter((day) => day.cards.length > 0);

  return (
    <section className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-lg font-medium">{name}</h2>
        <div className="flex gap-2">
          <button type="button" className="button-quiet" onClick={() => setShown(new Date(shown.getFullYear(), shown.getMonth() - 1, 1))}>
            Previous
          </button>
          <button type="button" className="button-quiet" onClick={() => setShown(monthOf(new Date()))}>
            Today
          </button>
          <button type="button" className="button-quiet" onClick={() => setShown(new Date(shown.getFullYear(), shown.getMonth() + 1, 1))}>
            Next
          </button>
        </div>
      </div>

      <div className="hidden overflow-x-auto sm:block">
        <table aria-label={name} className="w-full table-fixed border-collapse text-sm">
          <thead>
            <tr>
              {weeks[0].map((cell) => (
                <th key={cell.key} scope="col" className="border border-border p-1 text-left font-medium">
                  {weekday.format(cell.date)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {weeks.map((week) => (
              <tr key={week[0].key}>
                {week.map((cell) => (
                  <td key={cell.key} className={`h-28 border border-border p-1 align-top ${cell.inMonth ? "" : "bg-border/40"}`}>
                    {cell.inMonth && (
                      <>
                        <time dateTime={cell.key} className="font-medium">
                          {cell.date.getDate()}
                        </time>
                        <ul>
                          {cardsOn(cell.key).map((card) => (
                            <Entry key={card.id} card={card} now={now} onOpen={onOpen} />
                          ))}
                        </ul>
                      </>
                    )}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="sm:hidden">
        {listed.length === 0 ? (
          <p className="text-muted">No cards this month.</p>
        ) : (
          <ol aria-label="Days with cards" className="flex flex-col gap-3">
            {listed.map(({ cell, cards }) => (
              <li key={cell.key}>
                <h3 className="font-medium">{dayName.format(cell.date)}</h3>
                <ul>
                  {cards.map((card) => (
                    <Entry key={card.id} card={card} now={now} onOpen={onOpen} />
                  ))}
                </ul>
              </li>
            ))}
          </ol>
        )}
      </div>
    </section>
  );
}
