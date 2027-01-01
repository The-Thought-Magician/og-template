"use client";

import { useEffect, useId, useRef, useState } from "react";
import { Talk } from "@/components/talk";

/**
 * Asks why a deal was lost before it moves to Lost. Closing it, or Escape, moves nothing; the deal stays where it was.
 * A save that fails keeps the reason typed.
 */
export function LostDialog({
  deal,
  busy,
  error,
  onSave,
  onCancel,
}: {
  deal: string;
  busy: boolean;
  /** A failed save, said inside the dialog, since the board behind it cannot be seen. */
  error: string;
  onSave: (reason: string) => void;
  onCancel: () => void;
}) {
  const shell = useRef<HTMLDialogElement>(null);
  const [reason, setReason] = useState("");
  const title = useId();

  useEffect(() => {
    shell.current!.showModal();
  }, []);

  return (
    <dialog
      ref={shell}
      aria-labelledby={title}
      className="panel m-auto w-[min(32rem,calc(100%-2rem))] p-0 backdrop:bg-black/50"
      onClose={onCancel}
    >
      <form
        className="flex flex-col gap-4 p-5"
        onSubmit={(event) => {
          event.preventDefault();
          onSave(reason.trim());
        }}
      >
        <h2 id={title} className="text-xl font-medium">
          Why was {deal} lost?
        </h2>
        {error && <p role="alert">{error}</p>}
        <label className="flex flex-col gap-1">
          Reason
          <textarea className="input min-h-24" required maxLength={500} value={reason} onChange={(event) => setReason(event.target.value)} />
          <Talk />
        </label>
        <div className="flex flex-wrap gap-3">
          <button className="button" disabled={busy}>
            Mark as lost
          </button>
          <button type="button" className="button-quiet" disabled={busy} onClick={() => shell.current!.close()}>
            Keep it as it was
          </button>
        </div>
      </form>
    </dialog>
  );
}
