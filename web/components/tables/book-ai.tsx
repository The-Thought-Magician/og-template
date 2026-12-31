"use client";

import { Ask } from "@/components/ask";
import { api, type Book } from "@/lib/api";
import { type BookAct } from "@/components/tables/use-book";

/** Undo for the last AI change to the book. A refusal is shown as the sentence the server gives. */
export function UndoLast({ book, act }: { book: Book; act: BookAct }) {
  return (
    <button type="button" className="button-quiet justify-self-start" onClick={() => void act(() => api("POST", `/api/books/${book.id}/undo`), "Undid the last AI change.")}>
      Undo the last AI change
    </button>
  );
}

/** Removes the example rows the AI made. Other rows stay. */
export function RemoveSamples({ book, act }: { book: Book; act: BookAct }) {
  // A book with no example rows has nothing to remove, so the button is not shown.
  if (!book.samples) return null;
  return (
    <Ask
      label="Remove the samples"
      name="Remove the sample rows"
      question="Remove the sample rows? Other rows stay."
      yes="Remove them"
      no="Keep them"
      disabled={false}
      onYes={() => act(() => api("DELETE", `/api/books/${book.id}/samples`), "Removed the sample rows.")}
    />
  );
}
