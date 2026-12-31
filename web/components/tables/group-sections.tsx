"use client";

import { useId, useState } from "react";
import type { Book, BookTable, TableColumn, TableView } from "@/lib/api";
import type { Condition, Group, Sort } from "@/lib/table-filter";
import { type Context, type Family, keyText } from "@/lib/tables";
import { Grid } from "./grid";
import type { BookAct } from "./use-book";
import { useRows } from "./use-rows";
import { useSummary } from "./use-summary";

/** The operator that keeps the rows of one group, by the family of the grouping column. Choices and people use a list. */
const OPERATOR: Record<Family, string> = { text: "is", number: "=", date: "is", checkbox: "is", choice: "any_of", choices: "any_of", file: "is" };

/** The condition that keeps the rows of one group. The empty group keeps the rows with no value. */
function groupCondition(column: TableColumn, key: unknown, family: Family): Condition {
  if (key === null || key === undefined) return { column: column.id, op: "empty" };
  if (family === "choice" || family === "choices") return { column: column.id, op: "any_of", value: [typeof key === "object" ? (key as { id: string }).id : key] };
  return { column: column.id, op: OPERATOR[family], value: key };
}

type Shared = {
  book: Book;
  table: BookTable;
  view: TableView;
  ctx: Context;
  /** The filter and sort of the bar, and the search, as the grid reads them. */
  filter: Group;
  sort: Sort[];
  search: string;
  version: number;
  act: BookAct;
  open: (id: string) => void;
};

/**
 * The rows of a grid view in groups, each with a heading and its count from the summary route. A group's rows are
 * read and drawn only when the group is opened.
 */
export function GroupSections(props: Shared) {
  const { table, view, ctx, filter, search, version } = props;
  const column = table.columns.find((item) => item.id === String(view.options.group))!;
  const summary = useSummary(table.id, { filter, search: search || undefined, by: column.id, step: ctx.family(column) === "date" ? "day" : undefined, measures: [{ measure: "count" }] }, version);
  const groups = summary.summary;

  return (
    <section aria-label="Groups" className="flex flex-col gap-4">
      {summary.error && <p role="alert">{summary.error}</p>}
      {summary.loading && <p role="status">Loading</p>}
      {groups?.groups.map((group) => (
        <GroupBlock key={JSON.stringify(group.key)} {...props} column={column} groupKey={group.key} count={group.count} />
      ))}
      {groups && groups.more > 0 && <p role="status">{`${groups.more} ${groups.more === 1 ? "group is" : "groups are"} left out.`}</p>}
    </section>
  );
}

type BlockProps = Shared & { column: TableColumn; groupKey: unknown; count: number };

/** One group: a button with its name and count opens its rows. */
function GroupBlock({ column, groupKey, count, ctx, ...shared }: BlockProps) {
  const [shown, setShown] = useState(false);
  const id = useId();
  const label = keyText(column, groupKey, ctx);
  const condition = groupCondition(column, groupKey, ctx.family(column));

  return (
    <section className="flex flex-col gap-2">
      <h3>
        <button type="button" aria-expanded={shown} aria-controls={id} className="button-quiet" onClick={() => setShown(!shown)}>
          {`${label} (${count} ${count === 1 ? "row" : "rows"})`}
        </button>
      </h3>
      <div id={id} hidden={!shown}>
        {shown && <GroupRows {...shared} ctx={ctx} condition={condition} />}
      </div>
    </section>
  );
}

/** The rows of one group, read with the filter, sort and search of the page. */
function GroupRows({ book, table, view, ctx, filter, sort, search, version, act, open, condition }: Shared & { condition: Condition }) {
  const rows = useRows(table.id, { filter: { all: [filter, condition] }, sort }, search, version);
  return (
    <>
      {rows.error && <p role="alert">{rows.error}</p>}
      {rows.news && <p role="status">{rows.news}</p>}
      {rows.loading && rows.rows.length === 0 && <p role="status">Loading</p>}
      <Grid
        book={book}
        table={table}
        view={view}
        ctx={ctx}
        rows={rows.rows}
        total={rows.total}
        hasMore={rows.hasMore}
        act={act}
        edit={rows.edit}
        remove={rows.remove}
        add={rows.add}
        move={rows.move}
        reload={rows.reload}
        more={rows.more}
        open={open}
      />
    </>
  );
}
