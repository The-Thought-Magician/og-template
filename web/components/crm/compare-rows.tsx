"use client";

import { useEffect, useId, useRef, useState } from "react";
import { Ask } from "@/components/ask";
import { useSession } from "@/components/session";
import { type BookTable, type Crm, crmApi, type TableRow } from "@/lib/api";
import { choosable, comparedColumns, nameOfRow, sameValue, startPicks, takesOf } from "@/lib/crm-duplicates";
import { type Context, cellText, counted, isEmpty } from "@/lib/tables";

type Moves = { links: number; tasks: number; lines: number };

/**
 * Two rows side by side. The one kept is picked, and each field that differs is picked from either row. Joining asks
 * first, and says what will move to the kept row. A failed join is said inside the dialog.
 */
export function CompareRows({
  crm,
  table,
  nameColumn,
  left,
  right,
  ctx,
  onJoined,
  onClose,
}: {
  crm: Crm;
  table: BookTable;
  nameColumn: string;
  left: TableRow;
  right: TableRow;
  ctx: Context;
  onJoined: (message: string) => void;
  onClose: () => void;
}) {
  const { fail } = useSession();
  const shell = useRef<HTMLDialogElement>(null);
  const title = useId();
  const [keep, setKeep] = useState(left.id);
  const [picks, setPicks] = useState(() => startPicks(table, left, right, isEmpty));
  // What the dropped row holds, kept with its id, so that a row picked to be dropped instead is counted again.
  const [counts, setCounts] = useState<{ id: string; moves: Moves } | null>(null);
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const kept = keep === left.id ? left : right;
  const dropped = keep === left.id ? right : left;
  const names = { kept: nameOfRow(kept, nameColumn), dropped: nameOfRow(dropped, nameColumn) };
  const moves = counts?.id === dropped.id ? counts.moves : null;

  useEffect(() => {
    shell.current!.showModal();
  }, []);

  useEffect(() => {
    const id = dropped.id;
    Promise.all([crmApi.rowPage(crm.id, id), crmApi.timeline(crm.id, id)]).then(
      ([page, lines]) => setCounts({ id, moves: { links: page.links.length, tasks: page.tasks.length, lines: lines.length } }),
      (failure) => setProblem(fail(failure)),
    );
  }, [crm.id, dropped.id, fail]);

  async function join() {
    setBusy(true);
    setProblem("");
    try {
      await crmApi.merge(crm.id, { keep: kept.id, drop: dropped.id, take: takesOf(picks, kept.id) });
      shell.current!.close();
      onJoined(`Joined ${names.dropped} into ${names.kept}.`);
    } catch (failure) {
      setProblem(fail(failure));
      setBusy(false);
    }
  }

  return (
    <dialog
      ref={shell}
      aria-labelledby={title}
      className="panel m-auto max-h-[90vh] w-[min(56rem,calc(100%-2rem))] overflow-y-auto p-0 backdrop:bg-black/50"
      onClose={onClose}
    >
      <div className="flex flex-col gap-5 p-5">
        <h2 id={title} className="text-xl font-medium">
          Compare {names.kept} and {names.dropped}
        </h2>
        {problem && <p role="alert">{problem}</p>}
        <fieldset className="flex flex-wrap gap-4">
          <legend className="text-sm font-medium">Keep</legend>
          {[left, right].map((row) => (
            <label key={row.id} className="flex min-h-11 items-center gap-2">
              <input type="radio" name={`keep-${title}`} checked={keep === row.id} disabled={busy} onChange={() => setKeep(row.id)} />
              {nameOfRow(row, nameColumn)}
            </label>
          ))}
        </fieldset>
        <div className="overflow-x-auto">
          <table className="text-sm">
            <caption className="sr-only">Each field of the two rows</caption>
            <thead>
              <tr>
                <th scope="col" className="pr-4 text-left">Field</th>
                <th scope="col" className="pr-4 text-left">{nameOfRow(left, nameColumn)}</th>
                <th scope="col" className="text-left">{nameOfRow(right, nameColumn)}</th>
              </tr>
            </thead>
            <tbody>
              {comparedColumns(table).map((column) => {
                const same = sameValue(left.cells[column.id], right.cells[column.id]);
                return (
                  <tr key={column.id}>
                    <th scope="row" className="py-1 pr-4 text-left font-normal">
                      {column.title}
                    </th>
                    {[left, right].map((row) => {
                      const words = cellText(column, row.cells[column.id], ctx) || "Empty";
                      return (
                        <td key={row.id} className="py-1 pr-4 align-top">
                          {same || !choosable(column) ? (
                            words
                          ) : (
                            <label className="flex min-h-11 items-center gap-2">
                              <input
                                type="radio"
                                name={`pick-${column.id}`}
                                checked={picks[column.id] === row.id}
                                disabled={busy}
                                aria-label={`Use ${column.title} from ${nameOfRow(row, nameColumn)}`}
                                onChange={() => setPicks({ ...picks, [column.id]: row.id })}
                              />
                              {words}
                            </label>
                          )}
                        </td>
                      );
                    })}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <p className="text-sm">
          Every link of both rows stays. Joining moves{" "}
          {moves
            ? `${counted(moves.links, "link", "links")}, ${counted(moves.tasks, "open task", "open tasks")} and ${counted(moves.lines, "timeline line", "timeline lines")}`
            : "its links, open tasks and timeline lines"}{" "}
          of {names.dropped} to {names.kept}, with its files and comments. {names.dropped} is then deleted.
        </p>
        <div className="flex flex-wrap items-center gap-3">
          <Ask
            label="Join these two"
            question={`Join ${names.dropped} into ${names.kept}? ${names.dropped} is deleted and cannot come back.`}
            yes="Join them"
            no="Keep both"
            disabled={busy || moves === null}
            onYes={join}
          />
          <button type="button" className="button-quiet" disabled={busy} onClick={() => shell.current!.close()}>
            Close
          </button>
        </div>
      </div>
    </dialog>
  );
}
