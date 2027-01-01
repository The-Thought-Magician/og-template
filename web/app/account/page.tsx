"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { AiLeft } from "@/components/ai-left";
import { AiLimit } from "@/components/assistant/ai-limit";
import { useLive } from "@/components/live";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { Time } from "@/components/time";
import { api, request, type ApiError, type Invoice, type User } from "@/lib/api";
import { forgetVisitor } from "@/lib/platforms";
import { Talk } from "@/components/talk";

const STATES = { open: "Not paid", paid: "Paid", void: "Cancelled" };

// The amount arrives in the smallest unit, and currencies differ in how many of those make one.
function money(amount: number, currency: string) {
  const format = new Intl.NumberFormat(undefined, { style: "currency", currency });
  return format.format(amount / 10 ** format.resolvedOptions().maximumFractionDigits!);
}

function NameForm({ user, busy, press }: { user: User; busy: boolean; press: (action: () => Promise<void>) => void }) {
  const { setUser } = useSession();
  const [name, setName] = useState(user.name ?? "");
  const [saved, setSaved] = useState(false);

  function save(event: React.FormEvent) {
    event.preventDefault();
    setSaved(false);
    press(async () => {
      setUser(await api<User>("POST", "/api/auth/name", { name }));
      setSaved(true);
    });
  }

  return (
    <form onSubmit={save} className="mt-6 flex max-w-sm flex-col gap-2">
      <label className="flex flex-col gap-1">
        Your name
        <input className="input" autoComplete="name" maxLength={80} value={name} onChange={(e) => setName(e.target.value)} />
        <Talk />
      </label>
      <button className="button-quiet self-start" disabled={busy}>
        Save the name
      </button>
      {saved && <p role="status">Saved.</p>}
    </form>
  );
}

export default function Account() {
  const user = useSignedIn();
  return user && <Details user={user} />;
}

function Details({ user }: { user: User }) {
  const { config, setUser, refresh, fail } = useSession();
  const router = useRouter();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [asking, setAsking] = useState(false);
  const [endsAt, setEndsAt] = useState("");
  const [sent, setSent] = useState(false);
  const [invoices, setInvoices] = useState<Invoice[]>([]);

  const run = useCallback(
    async (action: () => Promise<void>) => {
      setError("");
      try {
        await action();
      } catch (error) {
        setError(fail(error));
        // A conflict means that the plan shown here is out of date.
        if ((error as ApiError).status === 409) await refresh().catch(fail);
      }
      setBusy(false);
    },
    [fail, refresh],
  );

  const reread = useCallback(() => refresh().catch((error) => setError(fail(error))), [refresh, fail]);

  // The usage count may be old by now.
  useEffect(() => {
    reread();
  }, [reread]);
  useLive("account", reread);

  useEffect(() => {
    if (!config.invoices) return;
    api<Invoice[]>("GET", "/api/billing/invoices").then(setInvoices, (error: ApiError) => {
      // Another service may have invoices while this account has none to show.
      if (![501, 503].includes(error.status)) setError(fail(error));
    });
  }, [config.invoices, fail]);

  function press(action: () => Promise<void>) {
    setBusy(true);
    run(action);
  }

  const pay = () =>
    press(async () => router.push((await api<{ url: string }>("POST", "/api/billing/checkout")).url));

  const cancel = () =>
    press(async () => {
      const { ends_at } = await api<{ ends_at: string }>("POST", "/api/billing/cancel");
      setEndsAt(ends_at);
      setAsking(false);
    });

  const manage = () =>
    press(async () => router.push((await api<{ url: string }>("POST", "/api/billing/portal")).url));

  const resend = () =>
    press(async () => {
      await request("POST", "/api/auth/confirm/resend");
      setSent(true);
    });

  const signOut = () =>
    press(async () => {
      await api("POST", "/api/auth/logout");
      forgetVisitor();
      setUser(null);
    });

  return (
    <Page title="Account">
      <dl className="panel mt-6 grid grid-cols-[auto_1fr] gap-x-6 gap-y-2">
        <dt className="text-muted">Email</dt>
        <dd>{user.email}</dd>
        <dt className="text-muted">Plan</dt>
        <dd>{user.plan === "pro" ? "Pro" : "Free"}</dd>
        <dt className="text-muted">Used today</dt>
        <dd>
          {user.used_today} of {user.daily_limit}
        </dd>
      </dl>
      {config.ai && <AiLeft />}
      {/* The API keeps the limits for the assistant's owner even when AI text is off. */}
      {(config.ai || user.assistant) && <AiLimit assistant={user.assistant} />}
      <NameForm user={user} busy={busy} press={press} />
      {!user.email_confirmed && (
        <div className="mt-6">
          <p className="mb-2">Your email is not confirmed yet.</p>
          <button className="button-quiet" disabled={busy} onClick={resend}>
            Send the email again
          </button>
          {sent && <p role="status" className="mt-2">Sent. Look in your inbox.</p>}
        </div>
      )}
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {!config.payments && <p className="mt-6">Payments are not set up.</p>}
      <div className="mt-6 flex flex-col gap-6">
        {config.payments && user.plan === "free" && (
          <button className="button self-start" disabled={busy} onClick={pay}>
            Upgrade to Pro
          </button>
        )}
        {config.payments && user.plan === "free" && (
          <div>
            <p className="mb-2">Paid already? It can take a minute to show here.</p>
            <button className="button-quiet" disabled={busy} onClick={() => press(refresh)}>
              Refresh
            </button>
          </div>
        )}
        {config.portal && (user.plan === "pro" || invoices.length > 0) && (
          <button className="button-quiet self-start" disabled={busy} onClick={manage}>
            Manage payment
          </button>
        )}
        {config.payments && user.plan === "pro" && (
          <div>
            {endsAt ? (
              <p role="status">
                Your subscription is cancelled. You keep Pro until <Time at={endsAt} />.
              </p>
            ) : asking ? (
              <>
                <p className="mb-2">Cancel your subscription? You keep Pro until the end of the period you paid for.</p>
                <div className="flex flex-wrap gap-3">
                  <button className="button" disabled={busy} onClick={cancel}>
                    Yes, cancel
                  </button>
                  <button className="button-quiet" disabled={busy} onClick={() => setAsking(false)}>
                    Keep Pro
                  </button>
                </div>
              </>
            ) : (
              <button className="button-quiet" disabled={busy} onClick={() => setAsking(true)}>
                Cancel subscription
              </button>
            )}
          </div>
        )}
      </div>
      {invoices.length > 0 && (
        <section className="mt-10">
          <h2>Invoices</h2>
          <ul className="panel mt-4 divide-y divide-border">
            {invoices.map((invoice) => (
              <li key={invoice.id} className="flex flex-wrap items-center justify-between gap-x-6 gap-y-1 py-3">
                <Time at={invoice.created_at} />
                <span className="tabular-nums">{money(invoice.amount, invoice.currency)}</span>
                <span className="text-muted">{STATES[invoice.status]}</span>
                {invoice.url && (
                  <a className="link" href={invoice.url}>
                    View
                  </a>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}
      <div className="mt-10 border-t border-border pt-6">
        <button className="button-quiet" disabled={busy} onClick={signOut}>
          Sign out
        </button>
      </div>
    </Page>
  );
}
