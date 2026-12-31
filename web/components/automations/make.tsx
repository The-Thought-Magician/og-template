"use client";

import { useEffect, useId, useState } from "react";
import { useSession } from "@/components/session";
import { Talk } from "@/components/talk";
import { GroupBox, type Scope } from "@/components/tables/filter-bar";
import { api, type Automation, type MadeAutomation, type TableForm } from "@/lib/api";
import {
  BOARD_TRIGGERS,
  BOOK_TRIGGERS,
  conditionsOf,
  type Form,
  formOf,
  freshStep,
  MAX_STEPS,
  type Place,
  readyToSave,
  restartsTest,
  startForm,
  stepKinds,
  TRIGGER_NAMES,
  type TriggerKind,
  triggerOf,
} from "@/lib/automations";
import { contextOf } from "@/lib/tables";
import { itemsOf } from "@/lib/table-filter";
import { type StepContext, StepEditor } from "./steps";

/** Describes an automation in a sentence. The draft comes back in test mode, as every new automation does. */
export function DescribeAutomation({ base, onMade }: { base: string; onMade: (made: MadeAutomation) => void }) {
  const { fail } = useSession();
  const id = useId();
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function describe(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      onMade(await api<MadeAutomation>("POST", `${base}/describe`, { text: text.trim() }));
      setText("");
    } catch (failure) {
      setError(fail(failure));
    }
    setBusy(false);
  }

  return (
    <form onSubmit={describe} aria-labelledby={`${id}-heading`} className="flex flex-col gap-3">
      <h3 id={`${id}-heading`} className="font-medium">
        Describe an automation
      </h3>
      <label htmlFor={`${id}-text`}>What should it do?</label>
      <textarea id={`${id}-text`} className="input w-full" rows={2} maxLength={1000} value={text} disabled={busy} onChange={(event) => setText(event.target.value)} />
      <Talk />
      {error && <p role="alert">{error}</p>}
      <div>
        <button type="submit" className="button" disabled={busy || text.trim() === ""}>
          Describe it
        </button>
      </div>
    </form>
  );
}

/** Makes an automation from its trigger, its conditions and its steps, or changes one. A new one is made in test mode. */
export function MakeAutomation({ place, base, onMade, current, onCancel }: { place: Place; base: string; onMade: (made: MadeAutomation) => void; current?: Automation; onCancel?: () => void }) {
  const { config, user, fail } = useSession();
  const id = useId();
  // A changed automation keeps the time zone it was made in, so that a title alone changes nothing.
  const zone = current && "zone" in current.trigger ? current.trigger.zone : Intl.DateTimeFormat().resolvedOptions().timeZone;
  const [form, setForm] = useState<Form>(() => (current ? formOf(current, place) : startForm(place)));
  const [forms, setForms] = useState<TableForm[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const table = place.tables.find((item) => item.id === form.table);
  const kinds = stepKinds(place, form.kind);
  const triggers = place.kind === "book" ? BOOK_TRIGGERS : BOARD_TRIGGERS;

  // A form answer is made for one of the forms of its table.
  useEffect(() => {
    if (form.kind !== "form_answer" || form.table === "") return;
    api<TableForm[]>("GET", `/api/tables/${form.table}/forms`).then(setForms, (failure) => setError(fail(failure)));
  }, [form.kind, form.table, fail]);

  const set = (patch: Partial<Form>) => setForm((prev) => ({ ...prev, ...patch }));
  // Switching the kind keeps only the steps the new kind takes.
  const setKind = (kind: TriggerKind) => setForm((prev) => ({ ...prev, kind, steps: prev.steps.filter((step) => stepKinds(place, kind).includes(step.kind)) }));
  const scope: Scope | null = place.book && table && user ? { book: place.book, table, ctx: contextOf(place.book, zone), member: true, self: user.id } : null;
  const context: StepContext = { place, table, role: place.role, emailOff: config.automation_email === false, kinds };
  const restarts = current !== undefined && restartsTest(form, place, current, zone);

  async function save(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const body = { title: form.title.trim(), trigger: triggerOf(form, zone), conditions: conditionsOf(form, place), steps: form.steps };
      const made = await api<MadeAutomation>("POST", current ? `/api/automations/${current.id}` : base, body);
      onMade(made);
      if (!current) setForm(startForm(place));
    } catch (failure) {
      setError(fail(failure));
    }
    setBusy(false);
  }

  return (
    <form onSubmit={save} aria-labelledby={`${id}-heading`} className="flex flex-col gap-5">
      <h3 id={`${id}-heading`} className="font-medium">
        {current ? "Change this automation" : "Make an automation"}
      </h3>
      <div className="flex flex-col gap-1">
        <label htmlFor={`${id}-title`}>Title</label>
        <input id={`${id}-title`} className="input w-full" maxLength={200} value={form.title} disabled={busy} onChange={(event) => set({ title: event.target.value })} />
        <Talk />
      </div>
      <label className="flex flex-col gap-1">
        When this happens
        <select className="input" value={form.kind} disabled={busy} onChange={(event) => setKind(event.target.value as TriggerKind)}>
          {triggers.map((kind) => (
            <option key={kind} value={kind}>
              {TRIGGER_NAMES[kind]}
            </option>
          ))}
        </select>
      </label>
      {place.kind === "book" && form.kind !== "every" && (
        <label className="flex flex-col gap-1">
          Table
          <select className="input" value={form.table} disabled={busy} onChange={(event) => set({ table: event.target.value, columns: [], column: "", form: "" })}>
            {place.tables.map((item) => (
              <option key={item.id} value={item.id}>
                {item.title}
              </option>
            ))}
          </select>
        </label>
      )}
      {form.kind === "row_changed" && table && (
        <fieldset className="flex flex-col gap-2">
          <legend>Columns that change</legend>
          {table.columns.map((column) => (
            <label key={column.id} className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={form.columns.includes(column.id)}
                onChange={(event) => set({ columns: event.target.checked ? [...form.columns, column.id] : form.columns.filter((item) => item !== column.id) })}
              />
              {column.title}
            </label>
          ))}
        </fieldset>
      )}
      {form.kind === "row_matches" && scope && (
        <div className="flex flex-col gap-2">
          <h4 className="font-medium">Rows that match</h4>
          <GroupBox scope={scope} group={form.filter} nested={false} onChange={(filter) => set({ filter })} />
        </div>
      )}
      {form.kind === "date_arrives" && table && (
        <label className="flex flex-col gap-1">
          Date column
          <select className="input" value={form.column} onChange={(event) => set({ column: event.target.value })}>
            <option value="">Choose a column</option>
            {table.columns
              .filter((column) => column.kind === "date")
              .map((column) => (
                <option key={column.id} value={column.id}>
                  {column.title}
                </option>
              ))}
          </select>
        </label>
      )}
      {form.kind === "form_answer" && (
        <label className="flex flex-col gap-1">
          Form
          <select className="input" value={form.form} onChange={(event) => set({ form: event.target.value })}>
            <option value="">Choose a form</option>
            {forms.map((item) => (
              <option key={item.id} value={item.id}>
                {item.title}
              </option>
            ))}
          </select>
        </label>
      )}
      {form.kind === "every" && (
        <div className="flex flex-wrap gap-4">
          <label className="flex flex-col gap-1">
            Time
            <input type="time" className="input" value={form.time} onChange={(event) => set({ time: event.target.value })} />
          </label>
          <label className="flex flex-col gap-1">
            Day
            <select className="input" value={form.weekday} onChange={(event) => set({ weekday: event.target.value })}>
              <option value="">Every day</option>
              {["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"].map((name, index) => (
                <option key={name} value={String(index)}>
                  {name}
                </option>
              ))}
            </select>
          </label>
          <p className="self-end">Time zone: {zone}</p>
        </div>
      )}
      {form.kind === "card_moved" && (
        <label className="flex flex-col gap-1">
          List
          <select className="input" value={form.list} onChange={(event) => set({ list: event.target.value })}>
            <option value="">Any list</option>
            {place.lists.map((list) => (
              <option key={list.id} value={list.id}>
                {list.title}
              </option>
            ))}
          </select>
        </label>
      )}
      {scope && form.kind !== "row_matches" && form.kind !== "every" && (
        <div className="flex flex-col gap-2">
          <h4 className="font-medium">Only when these hold</h4>
          {itemsOf(form.conditions).length === 0 && <p className="text-muted">No conditions: the trigger is enough.</p>}
          <GroupBox scope={scope} group={form.conditions} nested={false} onChange={(conditions) => set({ conditions })} />
        </div>
      )}
      <div className="flex flex-col gap-3">
        <h4 className="font-medium">Steps</h4>
        {form.steps.length === 0 && <p className="text-muted">No steps yet. Add one to start.</p>}
        {form.steps.map((step, index) => (
          <StepEditor
            key={index}
            index={index}
            step={step}
            context={context}
            onChange={(next) => setForm((prev) => ({ ...prev, steps: prev.steps.map((item, at) => (at === index ? next : item)) }))}
            onRemove={() => set({ steps: form.steps.filter((_, at) => at !== index) })}
          />
        ))}
        <button type="button" className="button-quiet self-start" disabled={busy || form.steps.length >= MAX_STEPS} onClick={() => set({ steps: [...form.steps, freshStep(kinds[0], form.table, place.people)] })}>
          Add a step
        </button>
        {form.steps.length >= MAX_STEPS && <p className="text-muted">An automation has at most {MAX_STEPS} steps.</p>}
      </div>
      {restarts && <p>After this change the automation goes back to test mode, and its waiting runs are dropped.</p>}
      {error && <p role="alert">{error}</p>}
      <div>
        <button type="submit" className="button" disabled={busy || !readyToSave(form)}>
          {current ? "Save the change" : "Make the automation"}
        </button>
        {onCancel && (
          <button type="button" className="button-quiet ml-3" disabled={busy} onClick={onCancel}>
            Cancel
          </button>
        )}
        {!current && <p className="mt-2 text-sm text-muted">It is made in test mode: its runs say what they would do and change nothing.</p>}
      </div>
    </form>
  );
}
