"use client";

import { useRef, useState, type FormEvent } from "react";
import { api, request, type Board, type Card, type Started } from "@/lib/api";
import { fileSize, put } from "@/lib/files";
import { canChange, Part, type Run } from "./card-parts";

/** The files of the card. A member attaches a file from their own, and takes one off the card. */
export function Files({ board, card, run, busy }: { board: Board; card: Card; run: Run; busy: boolean }) {
  const member = canChange(board);
  const heading = useRef<HTMLHeadingElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const [chosen, setChosen] = useState<File>();
  // The id of the chosen file when it is uploaded but its attaching failed. Pressing again only attaches it. Choosing another file forgets it.
  const [kept, setKept] = useState<string>();
  const [percent, setPercent] = useState<number | null>(null);

  // The file is uploaded, then attached. If the attaching fails, the file is still in the person's files.
  async function attach(file: File) {
    let stored = kept ?? "";
    const uploaded =
      stored !== "" ||
      (await run(async () => {
        const started = await api<Started>("POST", "/api/files", { name: file.name, size: file.size, type: file.type });
        stored = started.file.id;
        await put(started.upload, file, setPercent, new AbortController().signal).catch(async (error) => {
          // Frees the space now. If this fails too, the server removes it within a day.
          await request("DELETE", `/api/files/${stored}`).catch(() => {});
          throw error;
        });
        await api("POST", `/api/files/${stored}/finish`);
      }, `Uploaded ${file.name}.`));
    setPercent(null);
    const attached =
      uploaded &&
      (await run(
        () => api("POST", `/api/cards/${card.id}/files`, { file_id: stored }),
        `Attached ${file.name} to this card.`,
        "It is still in your files.",
      ));
    if (attached) {
      setChosen(undefined);
      setKept(undefined);
      input.current!.value = "";
    } else if (uploaded) {
      setKept(stored);
    }
  }

  async function download(file: Card["files"][number]) {
    await run(async () => {
      const link = document.createElement("a");
      link.href = (await api<{ url: string }>("GET", `/api/cards/${card.id}/files/${file.id}/download`)).url;
      link.click();
    });
  }

  async function remove(file: Card["files"][number]) {
    if (await run(() => api("DELETE", `/api/cards/${card.id}/files/${file.id}`), `Took ${file.name} off this card. It is still in the files.`)) {
      heading.current!.focus();
    }
  }

  return (
    <Part title="Files" headingRef={heading}>
      {card.files.length === 0 ? (
        <p>No files on this card.</p>
      ) : (
        <ul className="flex flex-col gap-2">
          {card.files.map((file) => (
            <li key={file.id} className="flex flex-wrap items-center gap-3">
              <span className="min-w-0 flex-1">
                {file.name}, {fileSize(file.size)}
              </span>
              <button type="button" className="button-plain" aria-label={`Download ${file.name}`} disabled={busy} onClick={() => download(file)}>
                Download
              </button>
              {member && (
                <button type="button" className="button-plain" aria-label={`Remove ${file.name} from this card`} disabled={busy} onClick={() => remove(file)}>
                  Remove
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {member && (
        <>
          <form
            aria-label="Attach a file"
            className="flex flex-col gap-3"
            onSubmit={(event: FormEvent) => {
              event.preventDefault();
              void attach(chosen!);
            }}
          >
            <label className="flex flex-col gap-1">
              Choose a file to attach
              <input
                ref={input}
                type="file"
                className="input py-2"
                disabled={busy}
                onChange={(event) => {
                  setChosen(event.target.files![0]);
                  setKept(undefined);
                }}
              />
            </label>
            <div className="flex flex-wrap items-center gap-3">
              <button className="button-quiet" disabled={busy || !chosen}>
                Attach the file
              </button>
              {percent !== null && <progress aria-label="Upload progress" className="h-2 min-w-0 flex-1 accent-accent" max={100} value={percent} />}
            </div>
          </form>
          <p className="text-sm text-muted">{"Removing a file takes it off this card only. It stays in its owner's files."}</p>
        </>
      )}
    </Part>
  );
}
