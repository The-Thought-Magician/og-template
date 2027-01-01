"use client";

import Link from "next/link";
import { notFound, useParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { Icon } from "@/components/icon";
import { Page } from "@/components/page";
import { SidePanel } from "@/components/side-panel";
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
  // The New task panel: open or shut, and the task whose panel is open, if any.
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  // Counts the tasks that have gone, so that the Tasks heading takes the focus after the panel has given it back.
  const [gone, setGone] = useState(0);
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

  useEffect(() => {
    if (gone > 0) tasksTitle.current?.focus();
  }, [gone]);

  if (missing) notFound();
  const member = crm ? crm.role !== "viewer" : false;

  return (
    <Page title={page ? page.name || "Untitled" : "Record"} wide>
      {page && <p className="text-sm text-muted">{KIND[page.table]}</p>}
      {crm && page && (
        <p className="text-sm">
          <Link href={`/crm/${crm.id}?show=${SECTION[page.table]}`} className="link">
            Back to the CRM
          </Link>
        </p>
      )}
      {news && <p role="status" className="mt-4">{news}</p>}
      {(error || (changeError && !adding && editing === null)) && <p role="alert" className="mt-4">{error || changeError}</p>}
      {(!crm || !page) && !error && <p role="status" className="mt-4">Loading</p>}
      {crm && page && (
        // From 1024px the record has two columns: what happened on the left, and the facts and the work on the right.
        <div className="mt-5 grid gap-8 lg:grid-cols-[minmax(0,1fr)_22rem]">
          <div className="flex min-w-0 flex-col gap-8">
            {member && <WriteNote crm={crm} row={row} busy={busy} act={act} />}
            {config.ai && <Briefing crm={crm} row={row} />}
            <Timeline
              crm={crm}
              row={row}
              version={version}
              busy={busy}
              act={act}
              action={member && <LogEmail crm={crm} row={row} own={page.table === "people"} busy={busy} act={act} />}
            />
          </div>
          <div className="flex min-w-0 flex-col gap-8">
            <section aria-labelledby="details-title" className="flex flex-col gap-3">
              <h2 id="details-title" className="text-base">
                Details
              </h2>
              <RecordDetails cells={page.cells} currency={crm.currency} />
            </section>
            <section aria-labelledby="record-tasks" className="flex flex-col gap-3">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h2 id="record-tasks" ref={tasksTitle} tabIndex={-1} className="text-base">
                  Tasks
                </h2>
                {member && (
                  <button type="button" className="button" onClick={() => setAdding(true)}>
                    <Icon name="plus" />
                    New task
                  </button>
                )}
              </div>
              {page.tasks.length === 0 ? (
                <p className="text-sm">No open tasks for this.</p>
              ) : (
                <ul className="list">
                  {page.tasks.map((task) => (
                    <TaskItem
                      key={task.id}
                      crm={crm}
                      task={task}
                      busy={busy}
                      act={act}
                      editing={editing === task.id}
                      onEdit={(open) => setEditing(open ? task.id : null)}
                      problem={changeError}
                      onGone={() => setGone((count) => count + 1)}
                    />
                  ))}
                </ul>
              )}
              {member && (
                <SidePanel title="New task" open={adding} onClose={() => setAdding(false)}>
                  {changeError && <p role="alert" className="mb-4">{changeError}</p>}
                  <TaskForm crm={crm} row={row} busy={busy} act={act} onDone={() => setAdding(false)} />
                </SidePanel>
              )}
            </section>
            <section aria-labelledby="linked-title" className="flex flex-col gap-3">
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
        </div>
      )}
    </Page>
  );
}
