"use client";

import { useState } from "react";
import { useSession } from "@/components/session";
import { importBank, lookBank, type BankImported, type BankLook } from "@/lib/api";
import { mappingOf, planOf, type BankMapping, type Ctx } from "@/lib/money";
import { BankColumns } from "./bank-columns";
import { BankLines } from "./bank-lines";

/** A bank file: pick it, look at what it holds, match its columns, choose the lines, then import. Nothing is saved until the import. */
/** The file as it is being imported: the file, what its look said, and the columns chosen. */
type Session = { file: File; look: BankLook; mapping: BankMapping };

/** A bank file: pick it, look at what it holds, match its columns, choose the lines, then import. Nothing is saved until the import. */
export function BankImport({ ctx }: { ctx: Ctx }) {
  const { fail } = useSession();
  const [session, setSession] = useState<Session | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<BankImported | null>(null);

  async function choose(file: File) {
    setBusy(true);
    setError("");
    setResult(null);
    try {
      const look = await lookBank(ctx.ledger.id, file);
      setSession({ file, look, mapping: mappingOf(look.plan) });
    } catch (failure) {
      setError(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  // Reads the file again with the columns chosen, so that the lines and the counts follow them.
  async function lookAgain(current: Session, mapping: BankMapping) {
    const planned = planOf(mapping);
    if ("problem" in planned) return setError(planned.problem);
    setBusy(true);
    setError("");
    try {
      setSession({ ...current, look: await lookBank(ctx.ledger.id, current.file, planned.plan), mapping });
    } catch (failure) {
      setError(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  async function importNow(current: Session) {
    if (current.look.needs_order && current.mapping.order === "") return setError("Say which day order the file uses.");
    const planned = planOf(current.mapping);
    if ("problem" in planned) return setError(planned.problem);
    setBusy(true);
    setError("");
    try {
      setResult(await importBank(ctx.ledger.id, current.file, planned.plan));
      setSession(null);
    } catch (failure) {
      setError(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="bank-heading" className="mt-6">
      <h2 id="bank-heading">Bank file</h2>
      <p className="mt-2 text-sm text-muted">Pick a CSV file from your bank. Nothing is saved until you import it.</p>
      {ctx.writable && (
        <label className="mt-4 flex max-w-md flex-col gap-1">
          Bank file (CSV)
          <input
            type="file"
            accept=".csv,text/csv"
            className="input"
            disabled={busy}
            onChange={(event) => {
              const file = event.target.files?.[0];
              if (file) void choose(file);
            }}
          />
        </label>
      )}
      {busy && (
        <p role="status" className="mt-4">
          Reading the file
        </p>
      )}
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {result && (
        <p role="status" className="mt-4">
          Imported {result.imported} {result.imported === 1 ? "line" : "lines"}. Left out: {result.left_out.already_here} already here, {result.left_out.invalid} not valid.
        </p>
      )}
      {session && (
        <div className="mt-6 flex flex-col gap-6">
          <p>
            {session.look.rows} {session.look.rows === 1 ? "row" : "rows"}: {session.look.counts.new} new, {session.look.counts.already_here} already here, {session.look.counts.invalid} not valid.
          </p>
          <BankColumns
            ctx={ctx}
            columns={session.look.columns}
            mapping={session.mapping}
            needsOrder={session.look.needs_order}
            busy={busy}
            onChange={(patch) => setSession({ ...session, mapping: { ...session.mapping, ...patch } })}
            onLookAgain={() => lookAgain(session, session.mapping)}
          />
          <BankLines ctx={ctx} look={session.look} mapping={session.mapping} busy={busy} onChange={(patch) => setSession({ ...session, mapping: { ...session.mapping, ...patch } })} />
          <div>
            <button type="button" className="button" disabled={busy} onClick={() => importNow(session)}>
              Import the lines
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
