"use client";

import { type FormEvent, useCallback, useEffect, useId, useState } from "react";
import { Ask } from "@/components/ask";
import { useSession } from "@/components/session";
import { api, type Book, type BookTable, type FormField, type TableColumn, type TableForm, type TableKind } from "@/lib/api";
import { KIND_NAMES } from "@/lib/tables";
import { FormShare } from "./form-share";
import { Talk } from "@/components/talk";

/** The kinds a form can ask for. Link, person, file and worked-out columns cannot be asked. */
export const FORM_KINDS: TableKind[] = ["text", "long_text", "url", "email", "phone", "number", "checkbox", "date", "choice", "choices", "rating"];
export const askable = (column: TableColumn) => FORM_KINDS.includes(column.kind);

/**
 * The forms of a table: the list, a form to make or change, copy and remove. Members do all of it; an owner also sees
 * each form's public link and its daily limit. A viewer sees the list only.
 */
export function FormsPanel({ book, table }: { book: Book; table: BookTable }) {
  const { fail } = useSession();
  const panel = useId();
  const [open, setOpen] = useState(false);
  const [forms, setForms] = useState<TableForm[] | null>(null);
  const [editing, setEditing] = useState<TableForm | "new" | null>(null);
  const [sharing, setSharing] = useState("");
  const [news, setNews] = useState("");
  const [problem, setProblem] = useState("");
  const member = book.role !== "viewer";
  const owner = book.role === "owner";

  const load = useCallback(
    () =>
      api<TableForm[]>("GET", `/api/tables/${table.id}/forms`).then(setForms, (failure) => {
        setProblem(fail(failure));
      }),
    [table.id, fail],
  );

  useEffect(() => {
    if (open) void load();
  }, [open, load]);

  async function change(run: () => Promise<unknown>, done: string) {
    setNews("");
    setProblem("");
    try {
      await run();
      setNews(done);
      await load();
    } catch (failure) {
      setProblem(fail(failure));
    }
  }

  return (
    <section className="flex flex-col gap-3">
      <button type="button" className="button-quiet self-start" aria-expanded={open} aria-controls={panel} onClick={() => setOpen(!open)}>
        Forms of this table
      </button>
      {open && (
        <div id={panel} className="panel flex flex-col gap-4 p-4">
          {problem && <p role="alert">{problem}</p>}
          {news && <p role="status">{news}</p>}
          {!forms && !problem && <p role="status">Loading</p>}
          {forms?.length === 0 && <p>No forms yet.</p>}
          {forms && forms.length > 0 && (
            <ul className="flex flex-col divide-y divide-border">
              {forms.map((form) => (
                <li key={form.id} className="flex flex-col gap-3 py-3">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <span>
                      {form.title}
                      {form.open ? "" : ", closed"}
                      {form.shared ? ", public link on" : ""}
                    </span>
                    {member && (
                      <div className="flex flex-wrap gap-2">
                        <button type="button" className="button-quiet" aria-label={`Change ${form.title}`} onClick={() => setEditing(form)}>
                          Change
                        </button>
                        <button type="button" className="button-quiet" aria-label={`Copy ${form.title}`} onClick={() => change(() => api("POST", `/api/forms/${form.id}/copy`), `Copied ${form.title}.`)}>
                          Copy
                        </button>
                        {owner && (
                          <button type="button" className="button-quiet" aria-expanded={sharing === form.id} onClick={() => setSharing(sharing === form.id ? "" : form.id)}>
                            Public link and limit
                          </button>
                        )}
                        <Ask
                          label={`Remove ${form.title}`}
                          question={`Remove ${form.title}? Its public link stops working, and its answers stay in the table.`}
                          yes="Remove the form"
                          no="Keep it"
                          disabled={false}
                          onYes={() => change(() => api("DELETE", `/api/forms/${form.id}`), `Removed ${form.title}.`)}
                        />
                      </div>
                    )}
                  </div>
                  {owner && sharing === form.id && <FormShare form={form} onChange={load} />}
                </li>
              ))}
            </ul>
          )}
          {member && forms && forms.length < 20 && (
            <div>
              <button type="button" className="button" onClick={() => setEditing("new")}>
                Make a form
              </button>
            </div>
          )}
          {member && editing && (
            <FormEditor
              key={editing === "new" ? "new" : editing.id}
              table={table}
              form={editing === "new" ? null : editing}
              onDone={(message) => {
                setEditing(null);
                setNews(message);
                void load();
              }}
              onCancel={() => setEditing(null)}
            />
          )}
        </div>
      )}
    </section>
  );
}

type Draft = { title: string; about: string; thanks: string; open: boolean; fields: FormField[] };

/** A form to make or change: its title, texts, whether it is open, and its questions in order. */
function FormEditor({ table, form, onDone, onCancel }: { table: BookTable; form: TableForm | null; onDone: (message: string) => void; onCancel: () => void }) {
  const { fail } = useSession();
  const heading = useId();
  const [draft, setDraft] = useState<Draft>({
    title: form?.title ?? "",
    about: form?.about ?? "",
    thanks: form?.thanks ?? "",
    open: form?.open ?? true,
    fields: form?.fields ?? [],
  });
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const free = table.columns.filter((column) => askable(column) && !draft.fields.some((field) => field.column === column.id));
  const titleOf = (id: string) => table.columns.find((column) => column.id === id)?.title ?? "A removed column";

  function patch(index: number, change: Partial<FormField>) {
    setDraft({ ...draft, fields: draft.fields.map((field, at) => (at === index ? { ...field, ...change } : field)) });
  }

  function swap(index: number, step: number) {
    const fields = [...draft.fields];
    [fields[index], fields[index + step]] = [fields[index + step], fields[index]];
    setDraft({ ...draft, fields });
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setProblem("");
    const body = {
      title: draft.title.trim(),
      about: draft.about,
      thanks: draft.thanks,
      open: draft.open,
      fields: draft.fields.map((field) => ({ column: field.column, label: field.label.trim(), help: field.help, required: field.required })),
    };
    try {
      if (form) await api("POST", `/api/forms/${form.id}`, body);
      else await api("POST", `/api/tables/${table.id}/forms`, body);
      onDone(form ? `Saved ${body.title}.` : `Made ${body.title}.`);
    } catch (failure) {
      setProblem(fail(failure));
      setBusy(false);
    }
  }

  return (
    <form aria-labelledby={heading} className="flex max-w-2xl flex-col gap-4 border-t border-border pt-4" onSubmit={save}>
      <h3 id={heading} className="text-base">
        {form ? `Change ${form.title}` : "Make a form"}
      </h3>
      <label className="flex flex-col gap-1">
        Form name
        <input className="input" required maxLength={200} value={draft.title} onChange={(event) => setDraft({ ...draft, title: event.target.value })} />
        <Talk />
      </label>
      <label className="flex flex-col gap-1">
        About this form
        <textarea className="input min-h-20" maxLength={20000} value={draft.about} onChange={(event) => setDraft({ ...draft, about: event.target.value })} />
        <Talk />
      </label>
      <label className="flex flex-col gap-1">
        Thanks text, shown after an answer
        <textarea className="input min-h-20" maxLength={20000} value={draft.thanks} onChange={(event) => setDraft({ ...draft, thanks: event.target.value })} />
        <Talk />
      </label>
      <label className="flex items-center gap-2">
        <input type="checkbox" className="size-5 accent-accent" checked={draft.open} onChange={(event) => setDraft({ ...draft, open: event.target.checked })} />
        Open for answers
      </label>
      <fieldset className="flex flex-col gap-3">
        <legend className="font-medium">Questions, in order</legend>
        {draft.fields.length === 0 && <p>No questions yet. Add a column below.</p>}
        {draft.fields.map((field, index) => (
          <div key={field.column} className="panel flex flex-col gap-3 p-3">
            <p className="font-medium">{titleOf(field.column)}</p>
            <label className="flex flex-col gap-1">
              Question
              <input className="input" required maxLength={200} value={field.label} onChange={(event) => patch(index, { label: event.target.value })} />
              <Talk />
            </label>
            <label className="flex flex-col gap-1">
              Help under the question
              <input className="input" maxLength={20000} value={field.help} onChange={(event) => patch(index, { help: event.target.value })} />
              <Talk />
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" className="size-5 accent-accent" checked={field.required} onChange={(event) => patch(index, { required: event.target.checked })} />
              Required
            </label>
            <div className="flex flex-wrap gap-2">
              <button type="button" className="button-quiet" aria-label={`Move ${titleOf(field.column)} up`} disabled={index === 0} onClick={() => swap(index, -1)}>
                Up
              </button>
              <button type="button" className="button-quiet" aria-label={`Move ${titleOf(field.column)} down`} disabled={index >= draft.fields.length - 1} onClick={() => swap(index, 1)}>
                Down
              </button>
              <button type="button" className="button-quiet" aria-label={`Leave ${titleOf(field.column)} out of the form`} onClick={() => setDraft({ ...draft, fields: draft.fields.filter((_, at) => at !== index) })}>
                Leave out
              </button>
            </div>
          </div>
        ))}
        {free.length > 0 && (
          <label className="flex flex-col gap-1">
            Add a column
            <select
              aria-label="Add a column"
              className="input w-auto"
              value=""
              onChange={(event) => {
                const added = table.columns
                  .filter((item) => item.id === event.target.value)
                  .map((column) => ({ column: column.id, label: column.title, help: "", required: false }));
                setDraft({ ...draft, fields: [...draft.fields, ...added] });
              }}
            >
              <option value="">Choose a column</option>
              {free.map((column) => (
                <option key={column.id} value={column.id}>
                  {column.title}, {KIND_NAMES[column.kind]}
                </option>
              ))}
            </select>
          </label>
        )}
      </fieldset>
      {problem && <p role="alert">{problem}</p>}
      <div className="flex flex-wrap gap-3">
        <button className="button" disabled={busy || draft.title.trim() === "" || draft.fields.length === 0}>
          {form ? "Save the form" : "Make the form"}
        </button>
        <button type="button" className="button-quiet" onClick={onCancel}>
          Stop editing
        </button>
      </div>
    </form>
  );
}
