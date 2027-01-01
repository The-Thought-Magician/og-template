"use client";

import { useEffect, useState } from "react";
import { useSession } from "@/components/session";
import { type Book, type BookTable, type Crm, type CrmDuplicates, crmApi, type TableRow } from "@/lib/api";
import { nameOfRow } from "@/lib/crm-duplicates";
import { contextOf } from "@/lib/tables";
import { CompareRows } from "./compare-rows";
import type { Act } from "./use-act";

/**
 * The likely duplicates of the people or companies of a CRM. Each pair in a group can be compared side by side. Nothing
 * is joined until the comparison asks and is answered.
 */
export function Duplicates({ crm, kind, book, table, act, version }: { crm: Crm; kind: "people" | "companies"; book: Book; table: BookTable; act: Act; version: number }) {
  const { fail } = useSession();
  const [found, setFound] = useState<CrmDuplicates | null>(null);
  const [error, setError] = useState("");
  const [pair, setPair] = useState<[TableRow, TableRow] | null>(null);
  const nameColumn = crm.roles[`${kind}.name`];
  const ctx = contextOf(book, Intl.DateTimeFormat().resolvedOptions().timeZone);

  useEffect(() => {
    crmApi.duplicates(crm.id, kind).then(
      (answer) => {
        setFound(answer);
        setError("");
      },
      (failure) => setError(fail(failure)),
    );
  }, [crm.id, kind, version, fail]);

  return (
    <section aria-labelledby="duplicates-title" className="flex max-w-3xl flex-col gap-3">
      <h2 id="duplicates-title" className="text-base">
        Likely duplicates
      </h2>
      {error && <p role="alert">{error}</p>}
      {!found && !error && <p role="status">Loading</p>}
      {found && found.groups.length === 0 && <p className="text-sm">No likely duplicates.</p>}
      {found && found.groups.length > 0 && (
        <ul className="flex flex-col gap-3">
          {found.groups.map((group, index) => (
            <li key={index} className="panel flex flex-col gap-2 p-3 text-sm">
              <p>{group.why}</p>
              <p className="break-words">{group.rows.map((row) => nameOfRow(row, nameColumn)).join(", ")}</p>
              <div className="flex flex-wrap gap-2">
                {crm.role !== "viewer" && group.rows.flatMap((left, position) =>
                  group.rows.slice(position + 1).map((right) => (
                    <button
                      key={`${left.id}-${right.id}`}
                      type="button"
                      className="button-quiet min-h-11"
                      onClick={() => setPair([left, right])}
                    >
                      Compare {nameOfRow(left, nameColumn)} and {nameOfRow(right, nameColumn)}
                    </button>
                  )),
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
      {found && found.more > 0 && <p className="text-sm">{found.more} more groups are not shown.</p>}
      {pair && (
        <CompareRows
          key={`${pair[0].id}-${pair[1].id}`}
          crm={crm}
          table={table}
          nameColumn={nameColumn}
          left={pair[0]}
          right={pair[1]}
          ctx={ctx}
          onJoined={(message) => void act(async () => {}, message)}
          onClose={() => setPair(null)}
        />
      )}
    </section>
  );
}
