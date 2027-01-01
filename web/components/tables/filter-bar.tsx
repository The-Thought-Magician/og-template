"use client";

import { type FormEvent, useState } from "react";
import { useSession } from "@/components/session";
import { SidePanel } from "@/components/side-panel";
import { api, type Book, type BookTable, type TableColumn, type TablePage, type TableView } from "@/lib/api";
import {
  type Condition,
  type Draft,
  EMPTY_DRAFT,
  draftOf,
  freshCondition,
  type Group,
  isGroup,
  isSortable,
  itemsOf,
  type Node,
  removeAt,
  replaceAt,
  sameDraft,
  type Shape,
  shapeOf,
  type Sort,
  WITHIN,
  withItems,
  withOp,
} from "@/lib/table-filter";
import { cellText, type Context, type Family, OPERATORS } from "@/lib/tables";
import { Talk } from "@/components/talk";

/** What every part of the bar reads: the book, the table, what a cell reads as, and who is looking. */
export type Scope = { book: Book; table: BookTable; ctx: Context; member: boolean; self: string };

export type BarProps = {
  book: Book;
  table: BookTable;
  view: TableView;
  ctx: Context;
  member: boolean;
  draft: Draft;
  onDraft: (draft: Draft) => void;
  search: string;
  onSearch: (text: string) => void;
  /** Saves the draft as the view's filter and sort. Only members see the button. */
  onSave: (draft: Draft) => void;
  /** The view's own settings buttons, kept on this one row so that the toolbar is one line. */
  tools?: React.ReactNode;
};

/** The filter, sort and search of a table. Changes stay here until they are saved; a viewer may still filter, for themself. */
export function FilterBar({ book, table, view, ctx, member, draft, onDraft, search, onSearch, onSave, tools }: BarProps) {
  const { user } = useSession();
  const [open, setOpen] = useState(false);
  const scope: Scope = { book, table, ctx, member, self: user!.id };
  const unsaved = !sameDraft(draft, draftOf(view));
  const used = itemsOf(draft.filter).length > 0 || draft.sort.length > 0 || search !== "";

  // One row: the search, the filter and sort panel, the view's own buttons and Clear. A change that is not saved says so at the end of the row.
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex min-w-0 basis-full flex-col sm:min-w-48 sm:flex-1 sm:basis-auto">
          <span className="sr-only">Search this table</span>
          <input type="search" className="input" placeholder="Search this table" value={search} onChange={(event) => onSearch(event.target.value)} />
          <Talk />
        </label>
        <button type="button" className="button-quiet" onClick={() => setOpen(true)}>
          Filter and sort
        </button>
        {tools}
        {used && (
          <button
            type="button"
            className="button-quiet"
            onClick={() => {
              onDraft(EMPTY_DRAFT);
              onSearch("");
            }}
          >
            Clear
          </button>
        )}
        {unsaved && (
          <>
            <p className="text-sm text-muted">Not saved</p>
            {member && (
              <button type="button" className="button" onClick={() => onSave(draft)}>
                Save the view
              </button>
            )}
            <button type="button" className="button-quiet" onClick={() => onDraft(draftOf(view))}>
              Put back
            </button>
          </>
        )}
      </div>
      <SidePanel title="Filter and sort" open={open} onClose={() => setOpen(false)}>
        <div className="flex flex-col gap-6">
          <GroupBox scope={scope} group={draft.filter} nested={false} onChange={(filter) => onDraft({ ...draft, filter })} />
          <SortRows table={table} sort={draft.sort} onChange={(sort) => onDraft({ ...draft, sort })} />
        </div>
      </SidePanel>
    </div>
  );
}

/** A group of conditions, all or any. A nested group holds conditions only. */
export function GroupBox({ scope, group, nested, onChange, onRemove }: { scope: Scope; group: Group; nested: boolean; onChange: (group: Group) => void; onRemove?: () => void }) {
  const { table, ctx } = scope;
  const items = itemsOf(group);
  const mode = "all" in group ? "all" : "any";
  const setItems = (next: Node[]) => onChange(withItems(group, next));

  return (
    <div role="group" aria-label={nested ? "Group of conditions" : "Conditions"} className={nested ? "flex flex-col gap-3 rounded-lg border border-border p-3" : "flex flex-col gap-3"}>
      {items.length > 1 && (
        <label className="flex flex-wrap items-center gap-2">
          Match
          <select className="input min-h-9 w-auto py-1" value={mode} onChange={(event) => onChange(event.target.value === "all" ? { all: items } : { any: items })}>
            <option value="all">all of these</option>
            <option value="any">any of these</option>
          </select>
        </label>
      )}
      {items.map((node, index) =>
        isGroup(node) ? (
          <GroupBox key={index} scope={scope} group={node} nested onChange={(next) => setItems(replaceAt(items, index, next))} onRemove={() => setItems(removeAt(items, index))} />
        ) : (
          <ConditionRow key={index} scope={scope} condition={node} onChange={(next) => setItems(replaceAt(items, index, next))} onRemove={() => setItems(removeAt(items, index))} />
        ),
      )}
      <div className="flex flex-wrap gap-2">
        <button type="button" className="button-quiet" onClick={() => setItems([...items, freshCondition(table.columns[0], ctx.family(table.columns[0]))])}>
          Add a condition
        </button>
        {!nested && (
          <button type="button" className="button-quiet" onClick={() => setItems([...items, { all: [] }])}>
            Add a group
          </button>
        )}
        {onRemove && (
          <button type="button" className="button-quiet" onClick={onRemove}>
            Remove this group
          </button>
        )}
      </div>
    </div>
  );
}

/** One condition: its column, operator and value, each with the choices that fit the column. */
function ConditionRow({ scope, condition, onChange, onRemove }: { scope: Scope; condition: Condition; onChange: (next: Condition) => void; onRemove: () => void }) {
  const { table, ctx } = scope;
  const column = table.columns.find((item) => item.id === condition.column)!;
  const family = ctx.family(column);
  return (
    <div className="flex flex-wrap items-end gap-2">
      <label className="flex flex-col gap-1">
        Column
        <select
          className="input min-h-9 w-auto py-1"
          value={column.id}
          onChange={(event) => {
            const next = table.columns.find((item) => item.id === event.target.value)!;
            onChange(freshCondition(next, ctx.family(next)));
          }}
        >
          {table.columns.map((item) => (
            <option key={item.id} value={item.id}>
              {item.title}
            </option>
          ))}
        </select>
      </label>
      <label className="flex flex-col gap-1">
        Operator
        <select className="input min-h-9 w-auto py-1" value={condition.op} onChange={(event) => onChange(withOp(column, family, event.target.value))}>
          {OPERATORS[family].map((op) => (
            <option key={op.op} value={op.op}>
              {op.words}
            </option>
          ))}
        </select>
      </label>
      {shapeOf(family, condition.op) !== "none" && <ValueInput scope={scope} column={column} family={family} condition={condition} onChange={(value) => onChange({ ...condition, value })} />}
      <button type="button" className="button-quiet" aria-label={`Remove the condition on ${column.title}`} onClick={onRemove}>
        Remove
      </button>
    </div>
  );
}

/** The value of a condition, in the input its operator and column need. */
function ValueInput({ scope, column, family, condition, onChange }: { scope: Scope; column: TableColumn; family: Family; condition: Condition; onChange: (value: unknown) => void }) {
  const { book, ctx } = scope;
  const shape: Shape = shapeOf(family, condition.op);
  if (shape === "within")
    return (
      <label className="flex flex-col gap-1">
        Period
        <select className="input min-h-9 w-auto py-1" value={String(condition.value)} onChange={(event) => onChange(event.target.value)}>
          {WITHIN.map((item) => (
            <option key={item.value} value={item.value}>
              {item.words}
            </option>
          ))}
        </select>
      </label>
    );
  if (shape === "ids" && column.kind === "link") {
    const linked = book.tables.find((item) => item.id === column.options.table)!;
    return <LinkPicker linked={linked} ctx={ctx} value={condition.value as string[]} onChange={onChange} />;
  }
  if (shape === "ids") {
    const options =
      column.kind === "person" || column.kind === "created_by"
        ? book.people.filter((person) => scope.member || person.user_id === scope.self).map((person) => ({ id: person.user_id, name: person.name ?? "Team member" }))
        : (column.options.choices as { id: string; name: string }[]);
    return <IdsPicker label={column.title} options={options} value={condition.value as string[]} onChange={onChange} />;
  }
  return (
    <label className="flex flex-col gap-1">
      {shape === "day" ? "Day" : shape === "number" ? "Number" : "Value"}
      <input
        className="input min-h-9 w-auto py-1"
        type={shape === "day" ? "date" : "text"}
        inputMode={shape === "number" ? "decimal" : undefined}
        value={String(condition.value)}
        onChange={(event) => onChange(event.target.value)}
      />
      {shape === "text" && <Talk />}
    </label>
  );
}

/** Tick boxes of choices or people. Any number of them may be ticked. */
function IdsPicker({ label, options, value, onChange }: { label: string; options: { id: string; name: string }[]; value: string[]; onChange: (ids: string[]) => void }) {
  return (
    <fieldset className="flex flex-col gap-1">
      <legend className="text-sm">{label}</legend>
      {options.map((option) => (
        <label key={option.id} className="flex items-center gap-2">
          <input
            type="checkbox"
            className="size-5 accent-accent"
            checked={value.includes(option.id)}
            onChange={(event) => onChange(event.target.checked ? [...value, option.id] : value.filter((id) => id !== option.id))}
          />
          {option.name}
        </label>
      ))}
    </fieldset>
  );
}

/** The rows of the linked table, found by a search. A row ticked earlier keeps its place even when it is not found again. */
function LinkPicker({ linked, ctx, value, onChange }: { linked: BookTable; ctx: Context; value: string[]; onChange: (ids: string[]) => void }) {
  const { fail } = useSession();
  const nameColumn = linked.columns[0];
  const [text, setText] = useState("");
  const [names, setNames] = useState<Map<string, string>>(() => new Map());
  const [found, setFound] = useState<string[]>([]);
  const [problem, setProblem] = useState("");

  async function search(event: FormEvent) {
    event.preventDefault();
    try {
      const page = await api<TablePage>("POST", `/api/tables/${linked.id}/query`, { search: text.trim() || undefined, limit: 50, zone: ctx.zone });
      setNames((prev) => new Map([...prev, ...page.rows.map((row) => [row.id, cellText(nameColumn, row.cells[nameColumn.id], ctx)] as const)]));
      setFound(page.rows.map((row) => row.id));
      setProblem("");
    } catch (failure) {
      setProblem(fail(failure));
    }
  }

  const shown = [...new Set([...value, ...found])];
  return (
    <div className="flex min-w-64 flex-col gap-2">
      <form className="flex gap-2" onSubmit={search}>
        <input aria-label={`Search ${linked.title}`} type="search" className="input min-h-9 py-1" value={text} onChange={(event) => setText(event.target.value)} />
        <Talk />
        <button className="button-quiet">Search</button>
      </form>
      {problem && <p role="alert">{problem}</p>}
      <IdsPicker label={`Rows of ${linked.title}`} options={shown.map((id) => ({ id, name: names.get(id) ?? "A linked row" }))} value={value} onChange={onChange} />
    </div>
  );
}

/** Up to three sorts, each by a column once. A choice list, link, file or lookup is not offered. */
function SortRows({ table, sort, onChange }: { table: BookTable; sort: Sort[]; onChange: (sort: Sort[]) => void }) {
  const free = table.columns.filter((column) => isSortable(column) && !sort.some((item) => item.column === column.id));
  return (
    <div className="flex flex-col gap-3">
      <p className="font-medium">Sort</p>
      {sort.map((item, index) => (
        <div key={index} className="flex flex-wrap items-end gap-2">
          <label className="flex flex-col gap-1">
            Sort by
            <select className="input min-h-9 w-auto py-1" value={item.column} onChange={(event) => onChange(replaceAt(sort, index, { ...item, column: event.target.value }))}>
              {table.columns
                .filter((column) => isSortable(column) && (column.id === item.column || free.includes(column)))
                .map((column) => (
                  <option key={column.id} value={column.id}>
                    {column.title}
                  </option>
                ))}
            </select>
          </label>
          <label className="flex flex-col gap-1">
            Direction
            <select className="input min-h-9 w-auto py-1" value={item.dir} onChange={(event) => onChange(replaceAt(sort, index, { ...item, dir: event.target.value as Sort["dir"] }))}>
              <option value="asc">A to Z</option>
              <option value="desc">Z to A</option>
            </select>
          </label>
          <button type="button" className="button-quiet" onClick={() => onChange(removeAt(sort, index))}>
            Remove this sort
          </button>
        </div>
      ))}
      {sort.length < 3 && (
        <button type="button" className="button-quiet self-start" disabled={free.length === 0} onClick={() => onChange([...sort, { column: free[0].id, dir: "asc" }])}>
          Add a sort
        </button>
      )}
    </div>
  );
}
