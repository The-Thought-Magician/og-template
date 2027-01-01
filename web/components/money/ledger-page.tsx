"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { Page } from "@/components/page";
import { useSession } from "@/components/session";
import { type ApiError } from "@/lib/api";
import { ledgerContext, type Ctx } from "@/lib/money";
import { Budgets } from "./budgets";
import { BankImport } from "./bank-import";
import { Charts } from "./charts";
import { Claims } from "./claims";
import { MonthSection } from "./month";
import { Repeats } from "./repeats";
import { Settings } from "./settings";
import { SharedCosts } from "./shared-costs";

const SECTIONS = {
  month: { name: "This month", show: MonthSection },
  budgets: { name: "Budgets", show: Budgets },
  shared: { name: "Shared costs", show: SharedCosts },
  claims: { name: "Claims", show: Claims },
  repeats: { name: "Repeating", show: Repeats },
  import: { name: "Bank file", show: BankImport },
  charts: { name: "Charts", show: Charts },
  settings: { name: "Settings", show: Settings },
} as const;
type Key = keyof typeof SECTIONS;

/** One ledger: its name, its sections as links (`?show=`), and the section shown. */
export function LedgerPage({ id }: { id: string }) {
  const { user, config, fail } = useSession();
  const params = useSearchParams();
  const [found, setFound] = useState<Awaited<ReturnType<typeof ledgerContext>> | "missing">();
  const [failure, setFailure] = useState("");

  const load = useCallback(
    () =>
      ledgerContext(id).then(
        (answer) => {
          setFailure("");
          setFound(answer ?? "missing");
        },
        (error: ApiError) => setFailure(fail(error)),
      ),
    [id, fail],
  );

  useEffect(() => {
    void load();
  }, [load]);

  if (failure)
    return (
      <Page title="Money">
        <p role="alert" className="mt-4">
          {failure}
        </p>
      </Page>
    );
  if (found === "missing")
    return (
      <Page title="Money">
        <p className="mt-4">This ledger is not there, or you cannot see it.</p>
      </Page>
    );
  if (!found || !user)
    return (
      <Page title="Money">
        <p role="status" className="mt-4">
          Loading
        </p>
      </Page>
    );

  const member = found.ledger.role !== "viewer";
  const ctx: Ctx = {
    ...found,
    me: user.id,
    member,
    owner: found.ledger.role === "owner",
    writable: member && !found.ledger.archived,
    ai: config.ai,
    reload: load,
  };
  const show = params.get("show");
  const key: Key = show !== null && show in SECTIONS ? (show as Key) : "month";
  const Section = SECTIONS[key].show;

  return (
    <Page title={found.ledger.title}>
      {found.ledger.archived && (
        <p className="mt-4">{member ? "This ledger is archived. Bring it back in Settings to add or change things." : "This ledger is archived."}</p>
      )}
      <nav aria-label="Ledger sections" className="mt-4">
        <ul className="flex flex-wrap gap-x-4 gap-y-2">
          {(Object.keys(SECTIONS) as Key[]).map((item) => (
            <li key={item}>
              <Link href={`/money/${id}?show=${item}`} className="link aria-[current=page]:font-medium aria-[current=page]:text-foreground aria-[current=page]:no-underline" aria-current={item === key ? "page" : undefined}>
                {SECTIONS[item].name}
              </Link>
            </li>
          ))}
        </ul>
      </nav>
      <Section ctx={ctx} />
    </Page>
  );
}
