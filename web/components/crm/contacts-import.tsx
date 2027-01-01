"use client";

import Link from "next/link";
import { useState } from "react";
import { isTarget } from "@/components/tables/csv-import";
import type { BookAct } from "@/components/tables/use-book";
import { Icon } from "@/components/icon";
import { useSession } from "@/components/session";
import { SidePanel } from "@/components/side-panel";
import { api, type BookTable, type Crm, type CrmImported, type CsvLook, crmApi } from "@/lib/api";

/** The column of the table that each column of the file goes to. A column with the same title, ignoring case, is paired by itself. */
function pairsOf(table: BookTable, columns: CsvLook["columns"]): Record<string, string> {
  return Object.fromEntries(
    columns.map((column) => [column.title, table.columns.find((item) => isTarget(item) && item.title.toLowerCase() === column.title.toLowerCase())?.id ?? ""]),
  );
}

/**
 * A button that opens a panel to import a CSV file of people or companies into the CRM table. The file is read first and
 * each of its columns is paired with a column of the table, or left out. After the import, the likely duplicates it made
 * are listed.
 */
export function ContactsImport({ crm, kind, table, act }: { crm: Crm; kind: "people" | "companies"; table: BookTable; act: BookAct }) {
  const { fail } = useSession();
  const [file, setFile] = useState<File | null>(null);
  const [look, setLook] = useState<CsvLook | null>(null);
  const [pairs, setPairs] = useState<Record<string, string>>({});
  const [result, setResult] = useState<CrmImported | null>(null);
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(false);
  const nameColumn = crm.roles[`${kind}.name`];
  const paired = Object.values(pairs).filter((to) => to !== "");

  async function chooseFile(chosen: File | undefined) {
    setFile(chosen ?? null);
    setLook(null);
    setResult(null);
    setProblem("");
    if (!chosen) return;
    setBusy(true);
    try {
      const read = await api<CsvLook>("POST", `/api/teams/${crm.team_id}/import/csv/look`, new Blob([chosen], { type: "text/csv" }));
      setLook(read);
      setPairs(pairsOf(table, read.columns));
    } catch (failure) {
      setFile(null);
      setProblem(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  // The button is shown only when a file has been read, so the file is there.
  // The page's act keeps the book in step and says the news, but its failure is shown on the page, which is behind this panel.
  // So the failure is kept here and said inside the panel.
  async function importFile() {
    const into = { into: "existing", table: table.id, columns: Object.entries(pairs).filter(([, to]) => to !== "").map(([from, to]) => ({ from, to })) };
    let failure = "";
    setBusy(true);
    setProblem("");
    await act(async () => {
      try {
        setResult(await crmApi.importCsv(crm.id, into, new Blob([file!], { type: "text/csv" })));
      } catch (caught) {
        failure = fail(caught);
        throw caught;
      }
    }, "Imported the file.");
    setProblem(failure);
    setBusy(false);
  }

  return (
    <>
      <button type="button" className="button-quiet" onClick={() => setOpen(true)}>
        <Icon name="upload" />
        Import a CSV file
      </button>
      <SidePanel wide title="Import a CSV file" open={open} onClose={() => setOpen(false)}>
        <div className="flex flex-col gap-4">
          {problem && <p role="alert">{problem}</p>}
          <label className="flex flex-col gap-1">
            CSV file of {kind}
            <input type="file" accept=".csv,text/csv" disabled={busy} onChange={(event) => void chooseFile(event.target.files?.[0])} />
          </label>
          {look && (
            <>
              <p className="text-sm">
                {look.rows} {look.rows === 1 ? "row" : "rows"} in the file. Pair each column with a column of the table, or leave it out.
              </p>
              <div className="overflow-x-auto">
                <table className="text-sm">
                  <thead>
                    <tr>
                      <th scope="col" className="pr-4 text-left">Column in the file</th>
                      <th scope="col" className="text-left">Column of the table</th>
                    </tr>
                  </thead>
                  <tbody>
                    {look.columns.map((column) => (
                      <tr key={column.title}>
                        <th scope="row" className="pr-4 py-1 text-left font-normal">
                          {column.title}
                        </th>
                        <td className="py-1">
                          <select
                            className="input min-h-11"
                            aria-label={`Column of the table for ${column.title}`}
                            value={pairs[column.title]}
                            disabled={busy}
                            onChange={(event) => setPairs({ ...pairs, [column.title]: event.target.value })}
                          >
                            <option value="">Leave it out</option>
                            {table.columns.filter(isTarget).map((item) => (
                              <option key={item.id} value={item.id}>
                                {item.title}
                              </option>
                            ))}
                          </select>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <button type="button" className="button self-start" disabled={busy || paired.length === 0} onClick={() => void importFile()}>
                Import the file
              </button>
            </>
          )}
          {result && (
            <section aria-labelledby="import-duplicates-title" className="flex flex-col gap-2">
              <h3 id="import-duplicates-title" className="text-sm font-medium">
                Likely duplicates from this file
              </h3>
              {result.duplicates.groups.length === 0 && <p className="text-sm">No likely duplicates in this file.</p>}
              <ul className="list-disc pl-5 text-sm">
                {result.duplicates.groups.map((group, index) => (
                  <li key={index}>
                    {group.why}:{" "}
                    {group.rows.map((row, position) => (
                      <span key={row.id}>
                        {position > 0 && ", "}
                        <Link href={`/crm/${crm.id}/${row.id}`} className="link">
                          {String(row.cells[nameColumn] ?? "")}
                        </Link>
                      </span>
                    ))}
                  </li>
                ))}
              </ul>
              {result.duplicates.more > 0 && <p className="text-sm">{result.duplicates.more} more groups are not shown.</p>}
            </section>
          )}
          </div>
      </SidePanel>
    </>
  );
}
