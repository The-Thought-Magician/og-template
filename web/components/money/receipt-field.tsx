"use client";

import { useRef, useState } from "react";
import { useSession } from "@/components/session";
import { sendReceipt } from "@/lib/money";

/** Chooses a file and sends it as a receipt, when file storage is on. `onReady` gets the ready file's id and the file's name. */
export function ReceiptField({ label, attached, disabled, onReady }: { label: string; attached: string; disabled: boolean; onReady: (id: string, name: string) => Promise<void> }) {
  const { config, fail } = useSession();
  const input = useRef<HTMLInputElement>(null);
  const [percent, setPercent] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function send(file: File) {
    setBusy(true);
    setError("");
    try {
      const id = await sendReceipt(file, setPercent, new AbortController().signal);
      await onReady(id, file.name);
      input.current!.value = "";
    } catch (failure) {
      setError(fail(failure));
    } finally {
      setBusy(false);
      setPercent(null);
    }
  }

  // Receipts need file storage; without it there is nothing to attach.
  if (!config.files) return null;
  return (
    <div className="flex flex-col gap-2">
      <label className="flex flex-col gap-1">
        {label}
        <input
          ref={input}
          type="file"
          className="input text-center"
          disabled={disabled || busy}
          onChange={(event) => {
            const file = event.target.files?.[0];
            if (file) void send(file);
          }}
        />
      </label>
      {attached && <p className="text-sm">Attached: {attached}</p>}
      {busy && <p role="status">Sending {percent ?? 0}%</p>}
      {error && <p role="alert">{error}</p>}
    </div>
  );
}
