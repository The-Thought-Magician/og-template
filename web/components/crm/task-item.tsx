"use client";

import Link from "next/link";
import { Ask } from "@/components/ask";
import { useSession } from "@/components/session";
import { SidePanel } from "@/components/side-panel";
import { type Crm, type CrmTask, crmApi } from "@/lib/api";
import { dayText } from "@/lib/crm";
import type { Act } from "./use-act";
import { TaskForm } from "./task-form";

/**
 * One open task in a tight list: a round tick, its words, and under them its day, who it is for and its record. The words
 * open the task in a panel, where it is changed or removed by a member. `editing` says whether that panel is open, and
 * `problem` is a failure, said inside it. A task that is ticked or removed leaves the list, and `onGone` is told, so that
 * the focus can go somewhere.
 */
export function TaskItem({
  crm,
  task,
  busy,
  act,
  editing,
  onEdit,
  problem,
  onGone,
}: {
  crm: Crm;
  task: CrmTask;
  busy: boolean;
  act: Act;
  editing: boolean;
  onEdit: (open: boolean) => void;
  problem: string;
  onGone: () => void;
}) {
  const { user } = useSession();
  const member = crm.role !== "viewer";
  const forWhom = !task.person ? "Everybody's" : task.person.id === user!.id ? "Mine" : `For ${task.person.name}`;

  return (
    // Two tight lines, so a row is at most 52px high with a mouse.
    <li className="flex items-center gap-3 px-3 py-1 text-sm">
      {member && (
        // The tick has a 44px area around it on a phone, so that it is easy to hit.
        <label className="flex min-h-11 min-w-11 shrink-0 items-center justify-center">
          <input
            type="checkbox"
            className="size-5 shrink-0 cursor-pointer appearance-none rounded-full border border-control checked:border-accent checked:bg-accent disabled:cursor-default disabled:opacity-60"
            aria-label={`Done: ${task.text}`}
            checked={false}
            disabled={busy}
            onChange={async () => {
              if (await act(() => crmApi.changeTask(task.id, { done: true }), "Ticked off the task.")) onGone();
            }}
          />
        </label>
      )}
      <div className="min-w-0 flex-1">
        {member ? (
          <button
            type="button"
            className="block max-w-full truncate py-0 text-left font-medium hover:underline pointer-coarse:py-3"
            aria-label={`Change ${task.text}`}
            disabled={busy}
            onClick={() => onEdit(true)}
          >
            {task.text}
          </button>
        ) : (
          <p className="truncate font-medium">{task.text}</p>
        )}
        <p className="truncate text-xs text-muted">
          {dayText(task.day)} · {forWhom}
          {task.row && (
            <>
              {" · "}
              <Link href={`/crm/${crm.id}/${task.row.id}`} className="link">
                {task.row.name}
              </Link>
            </>
          )}
        </p>
      </div>
      {member && (
        <SidePanel title="Change the task" open={editing} onClose={() => onEdit(false)}>
          {problem && <p role="alert" className="mb-4">{problem}</p>}
          <div className="flex flex-col gap-6">
            <TaskForm crm={crm} task={task} busy={busy} act={act} onDone={() => onEdit(false)} onCancel={() => onEdit(false)} />
            <Ask
              label="Remove the task"
              name={`Remove ${task.text}`}
              question={`Remove the task ${task.text}? It cannot be brought back.`}
              yes="Remove the task"
              no="Keep it"
              disabled={busy}
              onYes={async () => {
                if (await act(() => crmApi.removeTask(task.id), "Removed the task.")) {
                  onEdit(false);
                  onGone();
                }
              }}
            />
          </div>
        </SidePanel>
      )}
    </li>
  );
}
