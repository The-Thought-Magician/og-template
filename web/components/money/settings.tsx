"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { Ask } from "@/components/ask";
import { useSession } from "@/components/session";
import { Talk } from "@/components/talk";
import { changeLedger, deleteLedger } from "@/lib/api";
import { COMMON_CURRENCIES, currencyCode, OTHER, type Ctx } from "@/lib/money";
import { Categories } from "./categories";
import { CurrencyPicker } from "./currency-picker";

/** The ledger's name, its currency while it is empty, archiving it, deleting it (owners), and its categories. */
export function Settings({ ctx }: { ctx: Ctx }) {
  const { fail } = useSession();
  const router = useRouter();
  const ledger = ctx.ledger;
  const [title, setTitle] = useState(ledger.title);
  const [choice, setChoice] = useState(COMMON_CURRENCIES.includes(ledger.currency) ? ledger.currency : OTHER);
  const [other, setOther] = useState(COMMON_CURRENCIES.includes(ledger.currency) ? "" : ledger.currency);
  const [busy, setBusy] = useState(false);
  const [news, setNews] = useState("");
  const [error, setError] = useState("");

  async function run(change: () => Promise<unknown>, done: string) {
    setBusy(true);
    setError("");
    setNews("");
    try {
      await change();
      setNews(done);
      await ctx.reload();
    } catch (failure) {
      setError(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  function saveName(event: FormEvent) {
    event.preventDefault();
    void run(() => changeLedger(ledger.id, { title: title.trim() }), "Saved the name.");
  }

  function saveCurrency(event: FormEvent) {
    event.preventDefault();
    const currency = choice === OTHER ? currencyCode(other) : choice;
    if (!currency) return setError("Type three letters for the currency, such as USD.");
    void run(() => changeLedger(ledger.id, { currency }), "Saved the currency.");
  }

  async function remove() {
    setBusy(true);
    setError("");
    try {
      await deleteLedger(ledger.id);
      router.push("/money");
    } catch (failure) {
      setError(fail(failure));
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="settings-heading" className="mt-6 flex flex-col gap-8">
      <h2 id="settings-heading" className="text-base">
        Settings
      </h2>
      {news && <p role="status">{news}</p>}
      {error && <p role="alert">{error}</p>}
      {ctx.writable ? (
        // The name and its Save button share one row; on a phone the button goes under the box.
        <form className="flex max-w-xl flex-wrap items-end gap-3" onSubmit={saveName} aria-label="The name">
          <label className="flex min-w-0 flex-1 basis-64 flex-col gap-1">
            Name
            <input className="input" required maxLength={200} disabled={busy} value={title} onChange={(event) => setTitle(event.target.value)} />
            <Talk />
          </label>
          <button className="button" disabled={busy}>
            Save the name
          </button>
        </form>
      ) : (
        <p>Name: {ledger.title}</p>
      )}
      {ctx.writable && !ledger.has_entries && (
        <form className="panel flex max-w-md flex-col gap-4" onSubmit={saveCurrency} aria-label="The currency">
          <CurrencyPicker choice={choice} other={other} disabled={busy} onChoice={setChoice} onOther={setOther} />
          <button className="button self-start" disabled={busy}>
            Save the currency
          </button>
        </form>
      )}
      <p>
        Currency: {ledger.currency}.
        {ledger.has_entries ? " It cannot change once the ledger has an entry." : ""}
      </p>
      <Categories ctx={ctx} />
      {(ctx.member || ctx.owner) && (
        <section aria-labelledby="ledger-end-heading" className="flex flex-col gap-3">
          <h3 id="ledger-end-heading" className="text-base">
            Archive or delete
          </h3>
          <div className="flex flex-wrap items-start gap-3">
            {ctx.member &&
              (ledger.archived ? (
                <button type="button" className="button" disabled={busy} onClick={() => run(() => changeLedger(ledger.id, { archived: false }), "Brought the ledger back.")}>
                  Bring the ledger back
                </button>
              ) : (
                <Ask
                  label="Archive this ledger"
                  question="Archive this ledger? Nothing can be added or changed until you bring it back."
                  yes="Archive it"
                  no="Keep it"
                  disabled={busy}
                  onYes={() => run(() => changeLedger(ledger.id, { archived: true }), "Archived the ledger.")}
                />
              ))}
            {ctx.owner && (
              <Ask
                label="Delete this ledger"
                question="Delete this ledger with all its entries, categories and repeating entries? This cannot be undone."
                yes="Delete it"
                no="Keep it"
                disabled={busy}
                onYes={remove}
              />
            )}
          </div>
        </section>
      )}
    </section>
  );
}
