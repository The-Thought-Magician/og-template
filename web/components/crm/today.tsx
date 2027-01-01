"use client";

import { useEffect, useRef, useState } from "react";
import { useSession } from "@/components/session";
import { type ApiError, type Crm, type CrmTask, type CrmToday, crmApi } from "@/lib/api";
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
  const [version, setVersion] = useState(0);
  const [data, setData] = useState<CrmToday | null>(null);
  const [error, setError] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);
  const { act, busy, error: changeError, news } = useAct(() => setVersion((count) => count + 1));
  const member = crm.role !== "viewer";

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
    <section aria-labelledby="today-title" className="flex flex-col gap-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id="today-title" ref={heading} tabIndex={-1}>
          Tasks
        </h2>
        <div role="group" aria-label="Whose tasks" className="flex gap-2">
          <button type="button" className={everyone ? "button-quiet" : "button"} aria-pressed={!everyone} onClick={() => setEveryone(false)}>
            Mine
          </button>
          <button type="button" className={everyone ? "button" : "button-quiet"} aria-pressed={everyone} onClick={() => setEveryone(true)}>
            Everybody&apos;s
          </button>
        </div>
      </div>
      {news && <p role="status">{news}</p>}
      {(error || changeError) && <p role="alert">{error || changeError}</p>}
      {!data && !error && <p role="status">Loading</p>}
      {data &&
        GROUPS.map(({ key, title, none }) => (
          <section key={key} aria-labelledby={`tasks-${key}`}>
            <h3 id={`tasks-${key}`} className="text-base">
              {title}
            </h3>
            {data[key].length === 0 ? (
              <p className="mt-2 text-sm text-muted">{none}</p>
            ) : (
              <ul className="mt-2 divide-y divide-border">
                {data[key].map((task: CrmTask) => (
                  <TaskItem key={task.id} crm={crm} task={task} busy={busy} act={act} onRemoved={() => heading.current?.focus()} />
                ))}
              </ul>
            )}
          </section>
        ))}
      {member && (
        <section aria-labelledby="add-task" className="panel max-w-lg">
          <h3 id="add-task" className="text-base">
            Add a task
          </h3>
          <div className="mt-3">
            <TaskForm crm={crm} busy={busy} act={act} />
          </div>
        </section>
      )}
    </section>
  );
}
