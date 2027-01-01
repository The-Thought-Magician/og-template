"use client";

import { useState } from "react";
import { fileNameOf } from "@/components/tables/csv-export";
import { useSession } from "@/components/session";
import { exportLedger } from "@/lib/api";
import type { Ctx } from "@/lib/money";

/** Downloads the entries of the period as a CSV, named after the ledger. */
export function ExportButton({ ctx, from, to }: { ctx: Ctx; from: string; to: string }) {
  const { fail } = useSession();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function download() {
    setBusy(true);
    setError("");
    try {
      const blob = await (await exportLedger(ctx.ledger.id, { from, to })).blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = fileNameOf(ctx.ledger.title);
      link.click();
      URL.revokeObjectURL(url);
    } catch (failure) {
      setError(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mt-6 flex flex-wrap items-center gap-3">
      <button type="button" className="button-quiet" disabled={busy} onClick={download}>
        Export as CSV
      </button>
      {error && <p role="alert">{error}</p>}
    </div>
  );
}
