import { type ReactNode, type Ref, useEffect } from "react";
import type { Board } from "@/lib/api";

/** Runs one change, says what it did and reads the card again. False when it failed. `note` is added to the failure. */
export type Run = (change: () => Promise<unknown>, done?: string, note?: string) => Promise<boolean>;

/** Tells the dialog what a part has not saved, by a key of its own. An empty name means nothing is unsaved. */
export type Report = (key: string, name: string) => void;

/** Reports an unsaved change while the part shows it, and clears the report when the part goes. */
export function useUnsaved(report: Report, key: string, name: string) {
  useEffect(() => {
    report(key, name);
  }, [report, key, name]);
  useEffect(() => () => report(key, ""), [report, key]);
}

/** A viewer reads the card and changes nothing. */
export const canChange = (board: Board) => board.role !== "viewer";

/** A null name is a member without one: show their email from the board's people. Someone not there is a former member. */
export function nameOf(board: Pick<Board, "people">, id: string | null, name: string | null): string {
  if (name !== null) return name;
  return board.people.find((person) => person.user_id === id)?.email ?? "Former member";
}

/**
 * A part of the card under its heading. The heading can take focus when the row that had it is gone.
 * `action` sits at the right of the heading, such as an Edit button. The first part of a column has no line above it.
 */
export function Part({ title, headingRef, action, children }: { title: string; headingRef?: Ref<HTMLHeadingElement>; action?: ReactNode; children: ReactNode }) {
  return (
    <section aria-label={title} className="flex flex-col gap-3 border-t border-border pt-4 first-of-type:border-t-0 first-of-type:pt-0">
      <div className="flex min-h-7 items-center justify-between gap-2">
        <h3 ref={headingRef} tabIndex={-1} className="min-w-0 text-base font-medium break-words">
          {title}
        </h3>
        {action}
      </div>
      {children}
    </section>
  );
}
