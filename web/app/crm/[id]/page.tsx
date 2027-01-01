"use client";

import Link from "next/link";
import { notFound, useParams, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { Contacts } from "@/components/crm/contacts";
import { CrmSettings } from "@/components/crm/settings";
import { Numbers } from "@/components/crm/numbers";
import { Pipeline } from "@/components/crm/pipeline";
import { ReadNote } from "@/components/crm/read-note";
import { Today } from "@/components/crm/today";
import { type ApiError, type Crm, crmApi } from "@/lib/api";

// The sections, in the order of the tabs. Each one is shown when the address says `?show=` its key.
const SECTIONS = [
  { key: "today", title: "Today" },
  { key: "pipeline", title: "Pipeline" },
  { key: "people", title: "People" },
  { key: "companies", title: "Companies" },
  { key: "numbers", title: "Numbers" },
  { key: "settings", title: "Settings" },
];

export default function CrmPage() {
  const user = useSignedIn();
  if (!useSession().config.crm) notFound();
  return user && <Detail />;
}

function Detail() {
  const { config, fail } = useSession();
  const { id } = useParams<{ id: string }>();
  const params = useSearchParams();
  const [crm, setCrm] = useState<Crm | null>(null);
  const [missing, setMissing] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    crmApi.show(id).then(setCrm, (failure: ApiError) => {
      if (failure.status === 404) setMissing(true);
      else setError(fail(failure));
    });
  }, [id, fail]);

  if (missing) notFound();
  const shown = SECTIONS.find((section) => section.key === params.get("show")) ?? SECTIONS[0];

  return (
    <Page title={crm ? crm.title : "CRM"}>
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {!crm && !error && (
        <p role="status" className="mt-4">
          Loading
        </p>
      )}
      {crm && (
        <div className="mt-4 flex flex-col gap-6">
          <p className="text-sm text-muted">
            Money in {crm.currency}. <Link href={`/tables/${crm.book_id}`} className="link">Open the book in Tables</Link> for everything else.
          </p>
          <nav aria-label="Sections" className="flex flex-wrap gap-4">
            {SECTIONS.map((section) => (
              <Link
                key={section.key}
                href={`/crm/${crm.id}?show=${section.key}`}
                className="link aria-[current=page]:font-medium aria-[current=page]:text-foreground aria-[current=page]:no-underline"
                aria-current={section.key === shown.key ? "page" : undefined}
              >
                {section.title}
              </Link>
            ))}
          </nav>
          {shown.key === "today" && <Today crm={crm} />}
          {shown.key === "today" && config.ai && crm.role !== "viewer" && <ReadNote crm={crm} />}
          {shown.key === "pipeline" && <Pipeline crm={crm} />}
          {shown.key === "people" && <Contacts crm={crm} kind="people" />}
          {shown.key === "companies" && <Contacts crm={crm} kind="companies" />}
          {shown.key === "numbers" && <Numbers crm={crm} />}
          {shown.key === "settings" && <CrmSettings crm={crm} />}
        </div>
      )}
    </Page>
  );
}
