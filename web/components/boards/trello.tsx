"use client";

import Link from "next/link";
import { useState } from "react";
import { useSession } from "@/components/session";
import { api, type TrelloImport } from "@/lib/api";

const LIMIT = 20 * 1024 * 1024;

/** Each reason, with its sentence for one and for many. The count comes before it. */
const LEFT_OUT: Record<string, [string, string]> = {
  unreadable: ["part of the file could not be read and was left out.", "parts of the file could not be read and were left out."],
  repeated: ["item had an id that came up before and was left out.", "items had an id that came up before and were left out."],
  dangling: ["item points to a list or card not in the file and was left out.", "items point to a list or card not in the file and were left out."],
  due: ["due date could not be read or was out of range and was dropped.", "due dates could not be read or were out of range and were dropped."],
  not_web: ["attachment is not an http or https link and was left out.", "attachments are not http or https links and were left out."],
  extra_links: ["link was past the limit of 50 on its card and was left out.", "links were past the limit of 50 on their cards and were left out."],
  extra_checklists: [
    "checklist was past the limit of 20 on its card and was left out.",
    "checklists were past the limit of 20 on their cards and were left out.",
  ],
  extra_items: [
    "item was past the limit of 100 on its checklist and was left out.",
    "items were past the limit of 100 on their checklists and were left out.",
  ],
  cut: ["text was longer than our limit and was cut to length.", "texts were longer than our limit and were cut to length."],
};

/** Imports a board from the JSON file that Trello's menu exports. A closed part, for members. */
export function TrelloImport({ teamId, onImported }: { teamId: string; onImported: () => void }) {
  const { fail } = useSession();
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  const [made, setMade] = useState<TrelloImport | null>(null);

  async function importFile(event: React.FormEvent) {
    event.preventDefault();
    if (!file) {
      setMade(null);
      setFailure("Choose a file first.");
      return;
    }
    if (file.size > LIMIT) {
      setMade(null);
      setFailure("That file is larger than 20 MB.");
      return;
    }
    setBusy(true);
    setFailure("");
    setMade(null);
    try {
      // The bytes go as they are, with a JSON type whatever the browser made of the file.
      const answer = await api<TrelloImport>("POST", `/api/teams/${teamId}/import/trello`, new Blob([file], { type: "application/json" }));
      setMade(answer);
      onImported();
    } catch (reason) {
      setFailure(fail(reason));
    }
    setBusy(false);
  }

  return (
    <details className="mt-6">
      <summary className="cursor-pointer">Import from Trello</summary>
      <div className="mt-3 flex max-w-xl flex-col gap-3 text-sm">
        <ol className="list-decimal space-y-1 pl-5">
          <li>Open the board in Trello.</li>
          <li>Open its menu, then Print, export and share.</li>
          <li>Choose Export as JSON, and save the file.</li>
        </ol>
        <p>Trello puts only its latest 1,000 actions in the file, so older comments can be missing.</p>
        <p>Files come over as links. People are not matched to accounts.</p>
        <form className="flex flex-col gap-3" onSubmit={importFile}>
          <label className="flex flex-col gap-1">
            Trello file
            <input
              type="file"
              accept=".json,application/json"
              className="input"
              onChange={(event) => setFile(event.target.files?.[0] ?? null)}
            />
          </label>
          <button className="button self-start" disabled={busy}>
            Import the board
          </button>
        </form>
        {busy && <p role="status">Importing the board.</p>}
        {failure && <p role="alert">{failure}</p>}
        {made && (
          <div role="status" className="flex flex-col gap-2">
            <p>
              Imported {made.board.title}. {made.counts.lists} lists, {made.counts.cards} cards, {made.counts.comments} comments and{" "}
              {made.counts.links} links came over.
            </p>
            <p>
              <Link href={`/boards/${made.board.id}`} className="link">
                Open the board
              </Link>
            </p>
            {Object.keys(made.left_out).length > 0 && (
              <ul className="list-disc pl-5">
                {Object.entries(made.left_out).map(([reason, count]) => (
                  <li key={reason}>
                    {count} {count === 1 ? LEFT_OUT[reason][0] : LEFT_OUT[reason][1]}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>
    </details>
  );
}
