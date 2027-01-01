"use client";

import Link from "next/link";
import { useState } from "react";
import { Ask } from "@/components/ask";
import { useSession } from "@/components/session";
import { type Crm, type CrmTask, crmApi } from "@/lib/api";
import { dayText } from "@/lib/crm";
import type { Act } from "./use-act";
import { TaskForm } from "./task-form";

/** One open task: a tick, its words, its day, who it is for, and its change and removal for a member. */
export function TaskItem({ crm, task, busy, act, onRemoved }: { crm: Crm; task: CrmTask; busy: boolean; act: Act; onRemoved: () => void }) {
  const { user } = useSession();
  const [changing, setChanging] = useState(false);
  const member = crm.role !== "viewer";
  const forWhom = !task.person ? "Everybody's" : task.person.id === user!.id ? "Mine" : `For ${task.person.name}`;

  if (changing)
    return (
      <li className="py-3">
        <TaskForm crm={crm} task={task} busy={busy} act={act} onDone={() => setChanging(false)} onCancel={() => setChanging(false)} />
      </li>
    );
  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-2 py-3">
      {member && (
        <input
          type="checkbox"
          className="size-5"
          aria-label={`Done: ${task.text}`}
          disabled={busy}
          onChange={() => void act(() => crmApi.changeTask(task.id, { done: true }), "Ticked off the task.")}
        />
      )}
      <span className="min-w-0 flex-1 break-words font-medium">{task.text}</span>
      <span className="text-sm text-muted">{dayText(task.day)}</span>
      <span className="text-sm text-muted">{forWhom}</span>
      {task.row && (
        <Link href={`/crm/${crm.id}/${task.row.id}`} className="link text-sm">
          {task.row.name}
        </Link>
      )}
      {member && (
        <>
          <button type="button" className="button-quiet min-h-11" aria-label={`Change ${task.text}`} disabled={busy} onClick={() => setChanging(true)}>
            Change
          </button>
          <Ask
            label="Remove"
            name={`Remove ${task.text}`}
            question={`Remove the task ${task.text}? It cannot be brought back.`}
            yes="Remove the task"
            no="Keep it"
            disabled={busy}
            onYes={async () => {
              if (await act(() => crmApi.removeTask(task.id), "Removed the task.")) onRemoved();
            }}
          />
        </>
      )}
    </li>
  );
}
