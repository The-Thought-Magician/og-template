"use client";

import { useState } from "react";

/** A second press is needed, as there is no way back. */
export function DeleteButton({ what, busy, onDelete }: { what: string; busy: boolean; onDelete: () => void }) {
  const [asked, setAsked] = useState(false);
  return (
    <button
      className="button-quiet"
      disabled={busy}
      onBlur={() => setAsked(false)}
      onClick={() => {
        if (asked) onDelete();
        setAsked(!asked);
      }}
    >
      {asked ? "Confirm delete" : "Delete"}
      <span className="sr-only">: {what}</span>
    </button>
  );
}
