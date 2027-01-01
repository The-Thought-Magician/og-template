"use client";

import { useEffect, useRef } from "react";

/** A modal dialog. It takes focus when it opens and gives focus back to what opened it when it closes. */
export function Dialog({ label, open, onClose, children }: { label: string; open: boolean; onClose: () => void; children: React.ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  const opener = useRef<HTMLElement | null>(null);

  useEffect(() => {
    const dialog = ref.current as HTMLDialogElement;
    if (open && !dialog.open) {
      opener.current = document.activeElement as HTMLElement;
      dialog.showModal();
    }
    if (!open && dialog.open) dialog.close();
  }, [open]);

  function closed() {
    onClose();
    opener.current?.focus();
  }

  return (
    <dialog ref={ref} aria-label={label} onClose={closed} className="panel m-auto max-w-lg">
      {open && children}
    </dialog>
  );
}
