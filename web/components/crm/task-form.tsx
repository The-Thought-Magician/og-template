"use client";

import { useState } from "react";
import { Talk } from "@/components/talk";
import { type Crm, type CrmTask, crmApi } from "@/lib/api";
import { todayUtc } from "@/lib/crm";
import type { Act } from "./use-act";

/**
 * A task made or changed. A new task is the person's own unless "Everybody's" is ticked, and it is about `row`
 * when one is given. A change keeps its words when it fails.
 */
export function TaskForm({
  crm,
  task,
  row,
  busy,
  act,
  onDone,
  onCancel,
}: {
  crm: Crm;
  task?: CrmTask;
  row?: string;
  busy: boolean;
  act: Act;
  onDone?: () => void;
  onCancel?: () => void;
}) {
  const [text, setText] = useState(task?.text ?? "");
  const [day, setDay] = useState(task?.day ?? todayUtc());
  const [everybody, setEverybody] = useState(false);

  async function save(event: React.FormEvent) {
    event.preventDefault();
    const words = text.trim();
    if (task) {
      const changed = await act(() => crmApi.changeTask(task.id, { text: words, day }), "Saved the task.");
      if (changed) onDone?.();
      return;
    }
    const added = await act(() => crmApi.addTask(crm.id, { text: words, day, row, person: everybody ? null : undefined }), "Added the task.");
    if (added) {
      setText("");
      onDone?.();
    }
  }

  return (
    <form aria-label={task ? `Change the task ${task.text}` : "Add a task"} className="flex flex-col gap-3" onSubmit={save}>
      <label className="flex flex-col gap-1">
        What to do
        <input className="input" required maxLength={200} value={text} onChange={(event) => setText(event.target.value)} />
        <Talk />
      </label>
      <label className="flex flex-col gap-1">
        Day
        <input className="input" type="date" required value={day} onChange={(event) => setDay(event.target.value)} />
      </label>
      {!task && (
        <label className="flex min-h-11 items-center gap-2">
          <input type="checkbox" checked={everybody} onChange={(event) => setEverybody(event.target.checked)} />
          Everybody&apos;s task, not mine
        </label>
      )}
      <div className="flex flex-wrap gap-3">
        <button className="button" disabled={busy}>
          {task ? "Save the task" : "Add the task"}
        </button>
        {onCancel && (
          <button type="button" className="button-quiet" onClick={onCancel}>
            Keep it as it was
          </button>
        )}
      </div>
    </form>
  );
}
