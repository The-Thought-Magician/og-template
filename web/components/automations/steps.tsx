"use client";

import { useId } from "react";
import { Talk } from "@/components/talk";
import type { AutomationStep, BookTable, Person, Role, TableColumn } from "@/lib/api";
import { freshStep, isOwnerStep, placeholderOf, type Place, STEP_NAMES, type StepKind } from "@/lib/automations";

/** What one step may be: the kinds the page allows, and whether this person may use addresses and mail. */
export type StepContext = { place: Place; table: BookTable | undefined; role: Role; emailOff: boolean; kinds: StepKind[] };

/** One step: its kind, then the fields that kind has. Text may hold a column in braces, picked from a list. */
export function StepEditor({ index, step, context, onChange, onRemove }: { index: number; step: AutomationStep; context: StepContext; onChange: (next: AutomationStep) => void; onRemove: () => void }) {
  const { role, place, table, emailOff, kinds } = context;
  const columns: TableColumn[] = table?.columns ?? [];
  const people = place.people;
  const choose = (kind: StepKind) => onChange(freshStep(kind, table?.id ?? "", people));

  return (
    <fieldset className="flex flex-col gap-3 rounded-md border border-border p-2.5">
      <legend className="px-1 text-xs text-muted">Step {index + 1}</legend>
      <label className="flex flex-col gap-1">
        Kind of step
        <select className="input" value={step.kind} onChange={(event) => choose(event.target.value as StepKind)}>
          {kinds.map((kind) => {
            const blocked = isOwnerStep(kind) && role !== "owner";
            return (
              <option key={kind} value={kind} disabled={blocked}>
                {blocked ? `${STEP_NAMES[kind]} (owners only)` : STEP_NAMES[kind]}
              </option>
            );
          })}
        </select>
      </label>
      {step.kind === "email" && emailOff && <p className="text-muted">Email is off here.</p>}
      {step.kind === "change" && table && <CellFields columns={columns} cells={step.cells} onChange={(cells) => onChange({ ...step, cells })} />}
      {step.kind === "make_row" && (
        <>
          <label className="flex flex-col gap-1">
            Table
            <select className="input" value={step.table_id} onChange={(event) => onChange({ ...step, table_id: event.target.value, cells: {} })}>
              <option value="">Choose a table</option>
              {place.tables.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.title}
                </option>
              ))}
            </select>
          </label>
          <CellFields columns={place.tables.find((item) => item.id === step.table_id)?.columns ?? []} cells={step.cells} onChange={(cells) => onChange({ ...step, cells })} />
        </>
      )}
      {step.kind === "make_card" && (
        <>
          <label className="flex flex-col gap-1">
            List
            <select className="input" value={step.list_id} onChange={(event) => onChange({ ...step, list_id: event.target.value })}>
              <option value="">Choose a list</option>
              {place.lists.map((list) => (
                <option key={list.id} value={list.id}>
                  {list.title}
                </option>
              ))}
            </select>
          </label>
          <TextWithColumns label="Title of the card" value={step.title} columns={columns} onChange={(title) => onChange({ ...step, title })} />
        </>
      )}
      {step.kind === "give" && (
        <>
          {place.kind === "book" && (
            <label className="flex flex-col gap-1">
              Person column of the row
              <select className="input" value={step.column ?? ""} onChange={(event) => onChange({ ...step, column: event.target.value || null })}>
                <option value="">Use the person chosen below</option>
                {columns.filter((column) => column.kind === "person").map((column) => (
                  <option key={column.id} value={column.id}>
                    {column.title}
                  </option>
                ))}
              </select>
            </label>
          )}
          <PersonPick label="Give to" people={people} value={step.user_id} onChange={(user_id) => onChange({ ...step, user_id })} />
        </>
      )}
      {step.kind === "notify" && (
        <>
          <PersonPick label="Notify" people={people} value={step.user_id} onChange={(user_id) => onChange({ ...step, user_id })} />
          <TextWithColumns label="Message" value={step.text} columns={columns} onChange={(text) => onChange({ ...step, text })} />
        </>
      )}
      {step.kind === "email" && role === "owner" && (
        <>
          <label className="flex flex-col gap-1">
            Send to
            <select
              className="input"
              value={step.column ? `column:${step.column}` : `user:${step.user_id}`}
              onChange={(event) => {
                const [kind, value] = event.target.value.split(":");
                onChange(kind === "column" ? { ...step, column: value, user_id: null } : { ...step, column: null, user_id: value });
              }}
            >
              {columns.filter((column) => column.kind === "person").map((column) => (
                <option key={column.id} value={`column:${column.id}`}>
                  The person in {column.title}
                </option>
              ))}
              {people.map((person) => (
                <option key={person.user_id} value={`user:${person.user_id}`}>
                  {person.name ?? person.email}
                </option>
              ))}
            </select>
          </label>
          <TextWithColumns label="Subject" value={step.subject} columns={columns} onChange={(subject) => onChange({ ...step, subject })} />
          <TextWithColumns label="Text of the email" value={step.text} columns={columns} onChange={(text) => onChange({ ...step, text })} multiline />
        </>
      )}
      {step.kind === "web" && role === "owner" && (
        <>
          <label className="flex flex-col gap-1">
            Web address (https)
            <input className="input" type="url" value={step.url} onChange={(event) => onChange({ ...step, url: event.target.value })} />
          </label>
          {columns.length > 0 && (
            <fieldset className="flex flex-col gap-2">
              <legend>Columns to send</legend>
              {columns.map((column) => (
                <label key={column.id} className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={step.columns.includes(column.id)}
                    onChange={(event) => onChange({ ...step, columns: event.target.checked ? [...step.columns, column.id] : step.columns.filter((item) => item !== column.id) })}
                  />
                  {column.title}
                </label>
              ))}
            </fieldset>
          )}
        </>
      )}
      <button type="button" className="button-quiet self-start" onClick={onRemove}>
        Remove step {index + 1}
      </button>
    </fieldset>
  );
}

/** A text box that takes a column in braces: the list puts `{Column}` at the end of the text. */
function TextWithColumns({ label, value, columns, onChange, multiline }: { label: string; value: string; columns: TableColumn[]; onChange: (text: string) => void; multiline?: boolean }) {
  const id = useId();
  return (
    <div className="flex flex-col gap-1">
      <label htmlFor={id}>{label}</label>
      {multiline ? (
        <>
          <textarea id={id} className="input w-full" rows={3} value={value} onChange={(event) => onChange(event.target.value)} />
          <Talk />
        </>
      ) : (
        <>
          <input id={id} className="input w-full" value={value} onChange={(event) => onChange(event.target.value)} />
          <Talk />
        </>
      )}
      {columns.length > 0 && (
        <select aria-label={`Insert a column into ${label.toLowerCase()}`} className="input self-start" value="" onChange={(event) => event.target.value && onChange(`${value}${placeholderOf(event.target.value)}`)}>
          <option value="">Insert a column</option>
          {columns.map((column) => (
            <option key={column.id} value={column.title}>
              {column.title}
            </option>
          ))}
        </select>
      )}
    </div>
  );
}

/** The cells to set: one box for each column, empty ones are left as they are. */
function CellFields({ columns, cells, onChange }: { columns: TableColumn[]; cells: Record<string, string>; onChange: (cells: Record<string, string>) => void }) {
  return (
    <fieldset className="flex flex-col gap-3">
      <legend>Cells to set (empty ones are left as they are)</legend>
      {columns.map((column) => (
        <TextWithColumns
          key={column.id}
          label={column.title}
          value={cells[column.id] ?? ""}
          columns={columns}
          onChange={(text) => {
            const next = { ...cells, [column.id]: text };
            if (text === "") delete next[column.id];
            onChange(next);
          }}
        />
      ))}
    </fieldset>
  );
}

function PersonPick({ label, people, value, onChange }: { label: string; people: Person[]; value: string; onChange: (user: string) => void }) {
  return (
    <label className="flex flex-col gap-1">
      {label}
      <select className="input" value={value} onChange={(event) => onChange(event.target.value)}>
        {people.map((person) => (
          <option key={person.user_id} value={person.user_id}>
            {person.name ?? person.email}
          </option>
        ))}
      </select>
    </label>
  );
}
