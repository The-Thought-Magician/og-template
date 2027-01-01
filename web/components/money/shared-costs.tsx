"use client";

import { useCallback, useEffect, useState } from "react";
import { Ask } from "@/components/ask";
import { Empty } from "@/components/empty";
import { useSession } from "@/components/session";
import { SidePanel } from "@/components/side-panel";
import { removeSettlement, showBalances, listSettlements, type ApiError, type Balances, type Settlement } from "@/lib/api";
import { dayWords, moneyWords, payerName, type Ctx } from "@/lib/money";
import { SettleForm, type Start } from "./settle-form";

/** "You" takes the plain form of a verb, as in "You owe"; any other name takes the form with "s", as in "Amy owes". */
const says = (name: string, plain: string, third: string) => (name === "You" ? plain : third);

/** Who is owed and who owes, the payments that settle it, "Settle up" with the amount filled in, and the past payments. */
export function SharedCosts({ ctx }: { ctx: Ctx }) {
  const { fail } = useSession();
  const [balances, setBalances] = useState<Balances | null>(null);
  const [past, setPast] = useState<Settlement[] | null>(null);
  const [start, setStart] = useState<Start | null>(null);
  const [error, setError] = useState("");
  const [news, setNews] = useState("");
  const [busy, setBusy] = useState(false);
  const money = (units: number) => moneyWords(units, ctx.ledger.currency, ctx.ledger.decimals);
  // A person with an id is named from the ledger's people, so the reader is "You"; the server's name is used only when there is no id.
  const named = (id: string | null, name: string) => (id === null ? name : payerName(ctx.people, id, ctx.me));

  const load = useCallback(
    () =>
      Promise.all([showBalances(ctx.ledger.id), listSettlements(ctx.ledger.id)]).then(
        ([shown, payments]) => {
          setError("");
          setBalances(shown);
          setPast(payments);
        },
        (failure: ApiError) => setError(fail(failure)),
      ),
    [ctx.ledger.id, fail],
  );

  useEffect(() => {
    void load();
  }, [load]);

  async function remove(item: Settlement) {
    setBusy(true);
    setError("");
    setNews("");
    try {
      await removeSettlement(item.id);
      setNews(`Removed the payment from ${named(item.from_user, item.from_name)} to ${named(item.to_user, item.to_name)}.`);
      await load();
      document.getElementById("past-heading")!.focus();
    } catch (failure) {
      setError(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  async function settled(message: string) {
    setStart(null);
    setNews(message);
    await load();
    // The form has gone, so focus goes to the past payments, where the new one is listed.
    document.getElementById("past-heading")?.focus();
  }

  return (
    <section aria-labelledby="shared-heading" className="mt-6">
      <h2 id="shared-heading" className="text-base">
        Shared costs
      </h2>
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {news && (
        <p role="status" className="mt-4">
          {news}
        </p>
      )}
      {!balances && !error && (
        <p role="status" className="mt-4">
          Loading
        </p>
      )}
      {balances && past && (
        <>
          <h3 className="mt-6 text-base">Who is owed and who owes</h3>
          {balances.people.length === 0 ? (
            <div className="mt-2">
              <Empty icon="handshake" title="Nobody has a shared cost yet. Split an entry to see who owes whom." />
            </div>
          ) : (
            <ul className="list mt-2">
              {balances.people.map((person, index) => (
                <li key={person.user_id ?? index} className="flex min-h-11 items-center px-3 py-2">
                  {named(person.user_id, person.name)}{" "}
                  {person.net > 0 ? `${says(named(person.user_id, person.name), "are", "is")} owed ${money(person.net)}` : person.net < 0 ? `${says(named(person.user_id, person.name), "owe", "owes")} ${money(-person.net)}` : `${says(named(person.user_id, person.name), "are", "is")} square`}
                </li>
              ))}
            </ul>
          )}
          <h3 className="mt-6 text-base">Payments to settle up</h3>
          {balances.payments.length === 0 ? (
            <div className="mt-2">
              <Empty icon="check" title="Nothing to settle." />
            </div>
          ) : (
            <ul className="list mt-2">
              {balances.payments.map((payment, index) => (
                <li key={index} className="flex min-h-11 flex-wrap items-center justify-between gap-3 px-3 py-2">
                  <span>
                    {named(payment.from_user, payment.from_name)} {says(named(payment.from_user, payment.from_name), "pay", "pays")} {named(payment.to_user, payment.to_name)} {money(payment.amount)}
                  </span>
                  {ctx.writable && payment.from_user && payment.to_user && (
                    <button
                      type="button"
                      className="button-quiet"
                      disabled={busy}
                      onClick={() => setStart({ from_user: payment.from_user!, to_user: payment.to_user!, amount: payment.amount })}
                    >
                      Settle up
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}
          {start && ctx.writable && (
            <SidePanel title="Settle up" open onClose={() => setStart(null)}>
              <SettleForm key={`${start.from_user}${start.to_user}${start.amount}`} ctx={ctx} start={start} onDone={settled} />
            </SidePanel>
          )}
          <h3 id="past-heading" tabIndex={-1} className="mt-6 text-base">
            Past payments
          </h3>
          {past.length === 0 ? (
            <div className="mt-2">
              <Empty icon="banknote" title="No payments yet." />
            </div>
          ) : (
            <ul className="list mt-2">
              {past.map((item) => (
                <li key={item.id} className="flex min-h-11 flex-wrap items-center justify-between gap-3 px-3 py-2">
                  <span>
                    {named(item.from_user, item.from_name)} paid {named(item.to_user, item.to_name)} {money(item.amount)} on {dayWords(item.day)}
                  </span>
                  {ctx.writable && (ctx.owner || item.made_by === ctx.me) && (
                    <Ask
                      label={`Remove the payment from ${named(item.from_user, item.from_name)} to ${named(item.to_user, item.to_name)}`}
                      question={`Remove the payment of ${money(item.amount)} from ${named(item.from_user, item.from_name)} to ${named(item.to_user, item.to_name)}?`}
                      yes="Remove it"
                      no="Keep it"
                      disabled={busy}
                      onYes={() => remove(item)}
                    />
                  )}
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </section>
  );
}
