"use client";

import Link from "next/link";
import { notFound, useParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { Page } from "@/components/page";
import { RecordDetails } from "@/components/crm/record-details";
import { TaskForm } from "@/components/crm/task-form";
import { Briefing } from "@/components/crm/briefing";
import { LogEmail } from "@/components/crm/log-email";
import { TaskItem } from "@/components/crm/task-item";
import { Timeline } from "@/components/crm/timeline";
import { useAct } from "@/components/crm/use-act";
import { WriteNote } from "@/components/crm/write-note";
import { useSession, useSignedIn } from "@/components/session";
import { type ApiError, type Crm, type CrmRowPage, crmApi } from "@/lib/api";

// The CRM section where a record's table is shown, for the link back.
const SECTION: Record<string, string> = { people: "people", companies: "companies", deals: "pipeline" };
const KIND: Record<string, string> = { people: "Person", companies: "Company", deals: "Deal" };

/** The people an email can be logged on from this record: its own person, and the people it links to. */
function peopleOf(page: CrmRowPage) {
  const own = page.table === "people" ? [{ id: page.id, name: page.name }] : [];
  return [...own, ...page.links.filter((link) => link.table === "people").map((link) => ({ id: link.id, name: link.name }))];
}

export default function RecordPage() {
  const user = useSignedIn();
  if (!useSession().config.crm) notFound();
  return user && <Detail />;
}

function Detail() {
  const { config, fail } = useSession();
  const { id, row } = useParams<{ id: string; row: string }>();
  const [crm, setCrm] = useState<Crm | null>(null);
  const [page, setPage] = useState<CrmRowPage | null>(null);
  const [missing, setMissing] = useState(false);
  const [error, setError] = useState("");
  const [version, setVersion] = useState(0);
  const tasksTitle = useRef<HTMLHeadingElement>(null);
  const { act, busy, error: changeError, news } = useAct(() => setVersion((count) => count + 1));

  useEffect(() => {
    crmApi.show(id).then(setCrm, (failure: ApiError) => (failure.status === 404 ? setMissing(true) : setError(fail(failure))));
  }, [id, fail]);

  useEffect(() => {
    crmApi.rowPage(id, row).then(
      (answer) => {
        setPage(answer);
        setError("");
      },
      (failure: ApiError) => {
        if (failure.status === 404 || failure.status === 422) setMissing(true);
        else setError(fail(failure));
      },
    );
  }, [id, row, version, fail]);

  if (missing) notFound();
  const member = crm ? crm.role !== "viewer" : false;

  return (
    <Page title={page ? page.name || "Untitled" : "Record"}>
      {page && <p className="mt-2 text-sm text-muted">{KIND[page.table]}</p>}
      {crm && page && (
        <p className="mt-2 text-sm">
          <Link href={`/crm/${crm.id}?show=${SECTION[page.table]}`} className="link">
            Back to the CRM
          </Link>
        </p>
      )}
      {news && <p role="status" className="mt-4">{news}</p>}
      {(error || changeError) && <p role="alert" className="mt-4">{error || changeError}</p>}
      {(!crm || !page) && !error && <p role="status" className="mt-4">Loading</p>}
      {crm && page && (
        <div className="mt-6 flex flex-col gap-10">
          {member && <WriteNote crm={crm} row={row} busy={busy} act={act} />}
          {config.ai && <Briefing crm={crm} row={row} />}
          {member && <LogEmail crm={crm} row={row} people={peopleOf(page)} busy={busy} act={act} />}
          <Timeline crm={crm} row={row} version={version} busy={busy} act={act} />
          <section aria-labelledby="details-title" className="flex max-w-3xl flex-col gap-3">
            <h2 id="details-title" className="text-base">
              Details
            </h2>
            <RecordDetails cells={page.cells} currency={crm.currency} />
          </section>
          <section aria-labelledby="record-tasks" className="flex max-w-3xl flex-col gap-3">
            <h2 id="record-tasks" ref={tasksTitle} tabIndex={-1} className="text-base">
              Tasks
            </h2>
            {page.tasks.length === 0 && <p className="text-sm">No open tasks for this.</p>}
            <ul className="divide-y divide-border">
              {page.tasks.map((task) => (
                <TaskItem key={task.id} crm={crm} task={task} busy={busy} act={act} onRemoved={() => tasksTitle.current?.focus()} />
              ))}
            </ul>
            {member && (
              <div className="panel mt-2">
                <TaskForm crm={crm} row={row} busy={busy} act={act} />
              </div>
            )}
          </section>
          <section aria-labelledby="linked-title" className="flex max-w-3xl flex-col gap-3">
            <h2 id="linked-title" className="text-base">
              Linked
            </h2>
            {page.links.length === 0 && <p className="text-sm">Nothing is linked to this yet.</p>}
            <ul className="list-disc pl-5 text-sm">
              {page.links.map((link) => (
                <li key={link.id}>
                  <Link href={`/crm/${crm.id}/${link.id}`} className="link">
                    {link.name || "Untitled"}
                  </Link>{" "}
                  <span className="text-muted">{KIND[link.table]}</span>
                </li>
              ))}
            </ul>
          </section>
        </div>
      )}
    </Page>
  );
}
