"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Ask } from "@/components/ask";
import { useSession } from "@/components/session";
import { type Crm, type CrmTask, crmApi } from "@/lib/api";
import { dayText } from "@/lib/crm";
import type { Act } from "./use-act";
import { TaskForm } from "./task-form";

/**
 * One open task: a tick, its words, its day, who it is for, and its change and removal for a member. A task that is
 * ticked or removed leaves the list, and `onGone` is told, so that the focus can go somewhere.
 */
export function TaskItem({ crm, task, busy, act, onGone }: { crm: Crm; task: CrmTask; busy: boolean; act: Act; onGone: () => void }) {
  const { user } = useSession();
  const [changing, setChanging] = useState(false);
  const change = useRef<HTMLButtonElement>(null);
  // Set when the change form is left, so that the focus goes back to its Change button.
  const back = useRef(false);
  const member = crm.role !== "viewer";
  const forWhom = !task.person ? "Everybody's" : task.person.id === user!.id ? "Mine" : `For ${task.person.name}`;

  useEffect(() => {
    if (!changing && back.current) {
      back.current = false;
      change.current?.focus();
    }
  }, [changing]);

  const leave = () => {
    back.current = true;
    setChanging(false);
  };

  if (changing)
    return (
      <li className="py-3">
        <TaskForm crm={crm} task={task} busy={busy} act={act} onDone={leave} onCancel={leave} />
      </li>
    );
  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-2 py-3">
      {/* The words take a full line on a phone, so that they are not left a third of the width; on a wide screen they share the line. */}
      <div className="flex min-w-0 basis-full items-center gap-2 sm:flex-1 sm:basis-auto">
        {member && (
          <label className="flex min-h-11 min-w-11 items-center justify-center">
            <input
              type="checkbox"
              className="size-5"
              aria-label={`Done: ${task.text}`}
              checked={false}
              disabled={busy}
              onChange={async () => {
                if (await act(() => crmApi.changeTask(task.id, { done: true }), "Ticked off the task.")) onGone();
              }}
            />
          </label>
        )}
        <span className="min-w-0 flex-1 break-words font-medium">{task.text}</span>
      </div>
      <span className="text-sm text-muted">{dayText(task.day)}</span>
      <span className="text-sm text-muted">{forWhom}</span>
      {task.row && (
        <Link href={`/crm/${crm.id}/${task.row.id}`} className="link text-sm">
          {task.row.name}
        </Link>
      )}
      {member && (
        <>
          <button
            ref={change}
            type="button"
            className="button-quiet min-h-11"
            aria-label={`Change ${task.text}`}
            disabled={busy}
            onClick={() => setChanging(true)}
          >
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
              if (await act(() => crmApi.removeTask(task.id), "Removed the task.")) onGone();
            }}
          />
        </>
      )}
    </li>
  );
}
