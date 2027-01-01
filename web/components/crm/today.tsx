"use client";

import { useEffect, useRef, useState } from "react";
import { Icon } from "@/components/icon";
import { useSession } from "@/components/session";
import { SidePanel } from "@/components/side-panel";
import { type ApiError, type Crm, type CrmTask, type CrmToday, crmApi } from "@/lib/api";
import { ReadNote } from "./read-note";
import { useAct } from "./use-act";
import { TaskForm } from "./task-form";
import { TaskItem } from "./task-item";

const GROUPS: { key: keyof CrmToday; title: string; none: string }[] = [
  { key: "late", title: "Late", none: "Nothing is late." },
  { key: "today", title: "Today", none: "Nothing is due today." },
  { key: "next", title: "Next 7 days", none: "Nothing in the next 7 days." },
];

/** The open tasks of the CRM: late, today and the next seven days. The person's own, or everybody's. */
export function Today({ crm }: { crm: Crm }) {
  const { fail } = useSession();
  const [everyone, setEveryone] = useState(false);
  const [adding, setAdding] = useState(false);
  // The task whose panel is open, if any. A failure is said inside an open panel, and on the page when none is open.
  const [editing, setEditing] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const [data, setData] = useState<CrmToday | null>(null);
  const [error, setError] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);
  // Counts the tasks that have gone, so that the heading takes the focus after the panel has given it back.
  const [gone, setGone] = useState(0);
  const { act, busy, error: changeError, news } = useAct(() => setVersion((count) => count + 1));
  const member = crm.role !== "viewer";

  useEffect(() => {
    if (gone > 0) heading.current?.focus();
  }, [gone]);

  useEffect(() => {
    crmApi.today(crm.id, everyone).then(
      (answer) => {
        setData(answer);
        setError("");
      },
      (failure: ApiError) => setError(fail(failure)),
    );
  }, [crm.id, everyone, version, fail]);

  return (
    <section aria-labelledby="today-title" className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id="today-title" ref={heading} tabIndex={-1} className="text-base">
          Tasks
        </h2>
        <div className="flex flex-wrap items-center gap-2">
          <div role="group" aria-label="Whose tasks" className="flex gap-1">
            <button type="button" className={everyone ? "button-quiet" : "button"} aria-pressed={!everyone} onClick={() => setEveryone(false)}>
              Mine
            </button>
            <button type="button" className={everyone ? "button" : "button-quiet"} aria-pressed={everyone} onClick={() => setEveryone(true)}>
              Everybody&apos;s
            </button>
          </div>
          {member && <ReadNote crm={crm} />}
          {member && (
            <button type="button" className="button" onClick={() => setAdding(true)}>
              <Icon name="plus" />
              New task
            </button>
          )}
        </div>
      </div>
      {news && <p role="status">{news}</p>}
      {(error || (changeError && !adding && editing === null)) && <p role="alert">{error || changeError}</p>}
      {!data && !error && <p role="status">Loading</p>}
      {data &&
        GROUPS.map(({ key, title, none }) => (
          <section key={key} aria-labelledby={`tasks-${key}`} className="flex flex-col gap-2">
            <h3 id={`tasks-${key}`} className="text-sm font-medium">
              {title}
            </h3>
            {data[key].length === 0 ? (
              <p className="text-sm text-muted">{none}</p>
            ) : (
              <ul className="list">
                {data[key].map((task: CrmTask) => (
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
          </section>
        ))}
      {member && (
        <SidePanel title="New task" open={adding} onClose={() => setAdding(false)}>
          {changeError && <p role="alert" className="mb-4">{changeError}</p>}
          <TaskForm crm={crm} busy={busy} act={act} onDone={() => setAdding(false)} />
        </SidePanel>
      )}
    </section>
  );
}
