"use client";

import { Dialog } from "@/components/forms-app/dialog";

export type Choice = { label: string; choose: () => void; quiet?: boolean };

/** A question with choices in a dialog. Each choice is a button; Escape closes it without a choice. */
export function Confirm({ open, title, text, choices, busy = false, onClose }: { open: boolean; title: string; text: string; choices: Choice[]; busy?: boolean; onClose: () => void }) {
  return (
    <Dialog label={title} open={open} onClose={onClose}>
      <h2 className="text-lg font-medium">{title}</h2>
      <p className="mt-2">{text}</p>
      <div className="mt-4 flex flex-wrap gap-3">
        {choices.map((choice) => (
          <button key={choice.label} type="button" className={choice.quiet ? "button-quiet" : "button"} disabled={busy} onClick={choice.choose}>
            {choice.label}
          </button>
        ))}
      </div>
    </Dialog>
  );
}
