"use client";

import { useId, useLayoutEffect, useRef } from "react";
import { Icon } from "./icon";

/**
 * Opens a dialog as a modal when it mounts, and gives focus back to whatever had it when it goes.
 * The dialog must be mounted only while it is open. It opens in a layout effect, so a field in it can take
 * focus in its own effect afterwards; the dialog would otherwise move focus to its close button.
 */
export function useModalDialog() {
  const shell = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    shell.current?.showModal();
    return () => opener?.focus();
  }, []);
  return shell;
}

/** A panel on the right, full height, and wider with `wide` for a thing with much in it. It renders nothing when closed. Escape and Close shut it. */
export function SidePanel({ title, open, onClose, wide = false, children }: { title: string; open: boolean; onClose: () => void; wide?: boolean; children: React.ReactNode }) {
  if (!open) return null;
  return <Dialog title={title} onClose={onClose} wide={wide}>{children}</Dialog>;
}

function Dialog({ title, onClose, wide, children }: { title: string; onClose: () => void; wide: boolean; children: React.ReactNode }) {
  const shell = useModalDialog();
  const titleId = useId();
  return (
    <dialog
      ref={shell}
      aria-labelledby={titleId}
      onClose={onClose}
      className={`fixed inset-y-0 right-0 left-auto m-0 hidden h-dvh max-h-dvh ${wide ? "w-[44rem]" : "w-[28rem]"} max-w-full flex-col border-l border-border bg-surface p-0 text-foreground open:flex`}
    >
      <div className="flex items-center justify-between gap-3 border-b border-border px-4 py-3">
        <h2 id={titleId} className="text-base">
          {title}
        </h2>
        <button type="button" className="icon-button" aria-label="Close" onClick={() => shell.current?.close()}>
          <Icon name="x" />
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto p-4 text-sm">{children}</div>
    </dialog>
  );
}
