"use client";

import Link from "next/link";
import { notFound, useParams, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { Icon } from "@/components/icon";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { SidePanel } from "@/components/side-panel";
import { Tabs } from "@/components/tabs";
import { Contacts } from "@/components/crm/contacts";
import { NewDeal } from "@/components/crm/new-deal";
import { CrmSettings } from "@/components/crm/settings";
import { Numbers } from "@/components/crm/numbers";
import { Pipeline } from "@/components/crm/pipeline";
import { ReadNote } from "@/components/crm/read-note";
import { Today } from "@/components/crm/today";
import { type ApiError, type Crm, crmApi } from "@/lib/api";

// What the pipeline shares with this page: how many deals were added here, the news of the last one, and the way to add one.
type Deals = { version: number; news: string; onAdd: (stage: string) => void };

// The sections, in the order of the tabs. Each one is shown when the address says `?show=` its key.
const SECTIONS: { key: string; title: string; view: (crm: Crm, deals: Deals) => React.ReactNode }[] = [
  {
    key: "today",
    title: "Today",
    view: (crm) => (
      <>
        <Today crm={crm} />
        <ReadNote crm={crm} />
      </>
    ),
  },
  {
    key: "pipeline",
    title: "Pipeline",
    view: (crm, deals) => <Pipeline crm={crm} version={deals.version} added={deals.news} onAdd={deals.onAdd} />,
  },
  { key: "people", title: "People", view: (crm) => <Contacts crm={crm} kind="people" /> },
  { key: "companies", title: "Companies", view: (crm) => <Contacts crm={crm} kind="companies" /> },
  { key: "numbers", title: "Numbers", view: (crm) => <Numbers crm={crm} /> },
  {
    key: "settings",
    title: "Settings",
    view: (crm) => (
      <>
        <CrmSettings crm={crm} />
        {/* The currency and the book are small print, so they come last. */}
        <p className="text-xs text-muted">
          Amounts are in {crm.currency}. <Link href={`/tables/${crm.book_id}`} className="link">Open the book in Tables</Link> for everything else.
        </p>
      </>
    ),
  },
];

export default function CrmPage() {
  const user = useSignedIn();
  if (!useSession().config.crm) notFound();
  return user && <Detail />;
}

function Detail() {
  const { fail } = useSession();
  const { id } = useParams<{ id: string }>();
  const params = useSearchParams();
  const [crm, setCrm] = useState<Crm | null>(null);
  const [missing, setMissing] = useState(false);
  const [error, setError] = useState("");
  // The New deal panel: closed when null, else open with this stage chosen ("" for the first stage).
  const [adding, setAdding] = useState<string | null>(null);
  // Counts the deals added here, so that the board reads them again, and says the last one added.
  const [version, setVersion] = useState(0);
  const [news, setNews] = useState("");

  useEffect(() => {
    crmApi.show(id).then(setCrm, (failure: ApiError) => {
      if (failure.status === 404) setMissing(true);
      else setError(fail(failure));
    });
  }, [id, fail]);

  if (missing) notFound();
  const shown = SECTIONS.find((section) => section.key === params.get("show")) ?? SECTIONS[0];
  const deals: Deals = { version, news, onAdd: setAdding };
  // A viewer reads the pipeline and cannot add to it.
  const canAdd = crm !== null && crm.role !== "viewer";

  // The panel closes, and the board reads the deals again and says which deal was added.
  function added(title: string) {
    setAdding(null);
    setNews(`Added ${title}.`);
    setVersion((count) => count + 1);
  }

  return (
    <Page
      title={crm ? crm.title : "CRM"}
      wide
      actions={
        shown.key === "pipeline" && canAdd ? (
          <button type="button" className="button" onClick={() => setAdding("")}>
            <Icon name="plus" />
            New deal
          </button>
        ) : undefined
      }
      tabs={<Tabs label="Sections" current={shown.key} items={SECTIONS.map((section) => ({ key: section.key, title: section.title, href: `/crm/${id}?show=${section.key}` }))} />}
    >
      {error && <p role="alert">{error}</p>}
      {!crm && !error && <p role="status">Loading</p>}
      {crm && <div className="flex flex-col gap-6">{shown.view(crm, deals)}</div>}
      {crm && (
        <SidePanel title="New deal" open={adding !== null} onClose={() => setAdding(null)}>
          <NewDeal crm={crm} stage={adding ?? ""} onAdded={added} />
        </SidePanel>
      )}
    </Page>
  );
}
