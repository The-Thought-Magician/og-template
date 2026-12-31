"use client";

import { useEffect, useId, useRef, useState } from "react";
import { useSession } from "@/components/session";
import { api, type Book, type BoardColour, type Files, request, type Started, type TableColumn, type TablePage, type TableRow } from "@/lib/api";
import { COLOURS, colourName } from "@/lib/boards";
import { put } from "@/lib/files";
import { cellText, type Context, fromZoned, parseText, zonedInput } from "@/lib/tables";
import type { BookAct } from "./use-book";
import { Talk } from "@/components/talk";

export type EditProps = {
  book: Book;
  rowId: string;
  column: TableColumn;
  value: unknown;
  ctx: Context;
  act: BookAct;
  /** Saves the value and ends editing. A step moves the active cell after the save. */
  commit: (value: unknown, step?: [number, number]) => void;
  /** Ends editing and saves nothing. */
  cancel: () => void;
  /** A file or link changed on the server: the rows are read again. */
  changed: () => void;
  /** The key that started the edit, which replaces the text of a text cell. */
  typed?: string;
};

const colours = Object.keys(COLOURS) as BoardColour[];

/** The editor for the kind of a column. Worked-out kinds have none: the grid says so instead. */
export function Editor(props: EditProps) {
  switch (props.column.kind) {
    case "checkbox":
      return <CheckEditor {...props} />;
    case "date":
      return <DateEditor {...props} />;
    case "choice":
      return <ChoiceEditor {...props} />;
    case "choices":
      return <ChoicesEditor {...props} />;
    case "person":
      return <PersonEditor {...props} />;
    case "rating":
      return <RatingEditor {...props} />;
    case "link":
      return <LinkEditor {...props} />;
    case "file":
      return <FileEditor {...props} />;
    default:
      return <TextEditor {...props} />;
  }
}

/** Text, long text, URL, email, phone and number. Enter or leaving saves; Escape cancels; Tab saves and moves on. */
function TextEditor({ column, value, ctx, commit, cancel, typed }: EditProps) {
  const [text, setText] = useState(typed ?? (value === null || value === undefined ? "" : String(value)));
  const [problem, setProblem] = useState("");
  const problemId = useId();
  // Set once the edit has ended, so that the blur that follows a key does nothing.
  const ended = useRef(false);

  function finish(step?: [number, number]) {
    if (ended.current) return;
    const parsed = parseText(column, text, ctx);
    if ("error" in parsed) {
      setProblem(parsed.error);
      return;
    }
    ended.current = true;
    commit(parsed.value, step);
  }

  function quit() {
    ended.current = true;
    cancel();
  }

  const shared = {
    "aria-label": column.title,
    "aria-describedby": problem ? problemId : undefined,
    "aria-invalid": problem ? true : undefined,
    value: text,
    autoFocus: true,
    onChange: (event: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => setText(event.target.value),
    onBlur: () => finish(),
  };
  const keys = (event: React.KeyboardEvent) => {
    if (event.key === "Escape") {
      event.preventDefault();
      quit();
    } else if (event.key === "Tab") {
      event.preventDefault();
      finish(event.shiftKey ? [0, -1] : [0, 1]);
    }
  };

  return (
    <>
      {column.kind === "long_text" ? (
        <textarea
          {...shared}
          rows={3}
          className="input min-h-20 py-1"
          onKeyDown={(event) => {
            if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
              event.preventDefault();
              finish();
            } else keys(event);
          }}
        />
      ) : (
        <input
          {...shared}
          type={column.kind === "number" ? "text" : column.kind === "email" ? "email" : column.kind === "url" ? "url" : column.kind === "phone" ? "tel" : "text"}
          inputMode={column.kind === "number" ? "decimal" : undefined}
          className="input min-h-9 py-1"
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              event.preventDefault();
              finish();
            } else keys(event);
          }}
        />
      )}
      {(column.kind === "text" || column.kind === "long_text") && <Talk />}
      {problem && (
        <span id={problemId} role="alert" className="text-sm">
          {problem}
        </span>
      )}
    </>
  );
}

function CheckEditor({ column, value, commit, cancel }: EditProps) {
  return (
    <input
      type="checkbox"
      aria-label={column.title}
      autoFocus
      defaultChecked={value === true}
      className="size-5 accent-accent"
      onChange={(event) => commit(event.target.checked ? true : null)}
      onKeyDown={(event) => {
        if (event.key === "Escape") cancel();
      }}
    />
  );
}

function DateEditor({ column, value, ctx, commit, cancel }: EditProps) {
  const time = column.options.time === true;
  const [text, setText] = useState(() => (typeof value === "string" ? (time ? zonedInput(value, ctx.zone) : value) : ""));
  const ended = useRef(false);

  function finish(step?: [number, number]) {
    if (ended.current) return;
    ended.current = true;
    if (text === "") commit(null, step);
    else commit(time ? fromZoned(text, ctx.zone) : text, step);
  }

  return (
    <input
      type={time ? "datetime-local" : "date"}
      aria-label={column.title}
      autoFocus
      value={text}
      className="input min-h-9 py-1"
      onChange={(event) => setText(event.target.value)}
      onBlur={() => finish()}
      onKeyDown={(event) => {
        if (event.key === "Enter") finish();
        else if (event.key === "Escape") {
          ended.current = true;
          cancel();
        } else if (event.key === "Tab") {
          event.preventDefault();
          finish(event.shiftKey ? [0, -1] : [0, 1]);
        }
      }}
    />
  );
}

/** A new choice made from the editor. The column gets it at once; the choice is picked after the book is read again. */
function MakeChoice({ column, act }: { column: TableColumn; act: BookAct }) {
  const [name, setName] = useState("");
  const [colour, setColour] = useState<BoardColour>("blue");
  const choices = column.options.choices as { id?: string; name: string; colour: BoardColour }[];
  return (
    <div className="flex flex-wrap items-center gap-2">
      <input aria-label={`New choice for ${column.title}`} className="input min-h-9 w-40 py-1" value={name} onChange={(event) => setName(event.target.value)} />
      <Talk />
      <select aria-label="Colour of the new choice" className="input min-h-9 w-32 py-1" value={colour} onChange={(event) => setColour(event.target.value as BoardColour)}>
        {colours.map((item) => (
          <option key={item} value={item}>
            {colourName(item)}
          </option>
        ))}
      </select>
      <button
        type="button"
        className="button-quiet"
        disabled={name.trim() === ""}
        onClick={async () => {
          if (await act(() => api("POST", `/api/columns/${column.id}`, { options: { choices: [...choices, { name: name.trim(), colour }] } }), `Added the choice ${name.trim()}.`)) setName("");
        }}
      >
        Make the choice
      </button>
    </div>
  );
}

function ChoiceEditor({ column, value, act, commit, cancel }: EditProps) {
  const choices = column.options.choices as { id: string; name: string }[];
  return (
    <div className="flex flex-col gap-2">
      <select
        aria-label={column.title}
        autoFocus
        className="input min-h-9 py-1"
        defaultValue={typeof value === "string" ? value : ""}
        onChange={(event) => commit(event.target.value || null)}
        onKeyDown={(event) => {
          if (event.key === "Escape") cancel();
        }}
      >
        <option value="">No choice</option>
        {choices.map((choice) => (
          <option key={choice.id} value={choice.id}>
            {choice.name}
          </option>
        ))}
      </select>
      <MakeChoice column={column} act={act} />
    </div>
  );
}

function ChoicesEditor({ column, value, act, commit, cancel }: EditProps) {
  const choices = column.options.choices as { id: string; name: string }[];
  const [picked, setPicked] = useState<string[]>(Array.isArray(value) ? (value as string[]) : []);
  return (
    <div className="flex flex-col gap-2">
      <fieldset className="flex flex-col gap-1">
        <legend className="text-sm">{column.title}</legend>
        {choices.map((choice) => (
          <label key={choice.id} className="flex items-center gap-2">
            <input
              type="checkbox"
              className="size-5 accent-accent"
              checked={picked.includes(choice.id)}
              onChange={(event) => setPicked(event.target.checked ? [...picked, choice.id] : picked.filter((id) => id !== choice.id))}
            />
            {choice.name}
          </label>
        ))}
      </fieldset>
      <div className="flex flex-wrap gap-2">
        <button type="button" className="button-quiet" onClick={() => commit(picked.length ? picked : null)}>
          Done
        </button>
        <button type="button" className="button-quiet" onClick={cancel}>
          Cancel
        </button>
      </div>
      <MakeChoice column={column} act={act} />
    </div>
  );
}

function PersonEditor({ column, value, book, commit, cancel }: EditProps) {
  return (
    <select
      aria-label={column.title}
      autoFocus
      className="input min-h-9 py-1"
      defaultValue={typeof value === "string" ? value : ""}
      onChange={(event) => commit(event.target.value || null)}
      onKeyDown={(event) => {
        if (event.key === "Escape") cancel();
      }}
    >
      <option value="">Nobody</option>
      {book.people.map((person) => (
        <option key={person.user_id} value={person.user_id}>
          {person.name ?? "Team member"}
        </option>
      ))}
    </select>
  );
}

function RatingEditor({ column, value, commit, cancel }: EditProps) {
  return (
    <select
      aria-label={column.title}
      autoFocus
      className="input min-h-9 py-1"
      defaultValue={typeof value === "number" ? String(value) : ""}
      onChange={(event) => commit(event.target.value ? Number(event.target.value) : null)}
      onKeyDown={(event) => {
        if (event.key === "Escape") cancel();
      }}
    >
      <option value="">No rating</option>
      {[1, 2, 3, 4, 5].map((rating) => (
        <option key={rating} value={rating}>
          {rating} of 5
        </option>
      ))}
    </select>
  );
}

/** Picks rows of the linked table by a search. Done sends only what was added or taken away. */
function LinkEditor({ book, column, value, ctx, commit, cancel }: EditProps) {
  const linked = book.tables.find((table) => table.id === column.options.table)!;
  const nameColumn = linked.columns[0];
  const shown = (value as { rows: { id: string; name: string }[] } | null)?.rows ?? [];
  const original = shown.map((row) => row.id);
  const [names, setNames] = useState<Map<string, string>>(() => new Map(shown.map((row) => [row.id, row.name] as const)));
  const [picked, setPicked] = useState<Set<string>>(() => new Set(original));
  const [text, setText] = useState("");
  const [found, setFound] = useState<TableRow[]>([]);
  const [problem, setProblem] = useState("");

  async function search() {
    try {
      const page = await api<TablePage>("POST", `/api/tables/${linked.id}/query`, { search: text.trim() || undefined, limit: 50, zone: ctx.zone });
      setFound(page.rows);
      setNames((prev) => new Map([...prev, ...page.rows.map((row) => [row.id, cellText(nameColumn, row.cells[nameColumn.id], ctx)] as const)]));
      setProblem("");
    } catch {
      setProblem("Could not search the table. Try again.");
    }
  }

  function done() {
    const add = [...picked].filter((id) => !original.includes(id));
    const remove = original.filter((id) => !picked.has(id));
    if (add.length || remove.length) commit({ add, remove });
    else cancel();
  }

  return (
    <div className="flex min-w-64 flex-col gap-2">
      <form
        className="flex gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          void search();
        }}
      >
        <input aria-label={`Search ${linked.title}`} type="search" className="input min-h-9 py-1" value={text} onChange={(event) => setText(event.target.value)} />
        <Talk />
        <button className="button-quiet">Search</button>
      </form>
      {problem && <p role="alert">{problem}</p>}
      <fieldset className="flex flex-col gap-1">
        <legend className="text-sm">Linked rows</legend>
        {[...new Set([...original, ...found.map((row) => row.id)])].map((id) => (
          <label key={id} className="flex items-center gap-2">
            <input
              type="checkbox"
              className="size-5 accent-accent"
              checked={picked.has(id)}
              onChange={(event) => {
                const next = new Set(picked);
                if (event.target.checked) next.add(id);
                else next.delete(id);
                setPicked(next);
              }}
            />
            {names.get(id) ?? ""}
          </label>
        ))}
      </fieldset>
      <div className="flex gap-2">
        <button type="button" className="button" onClick={done}>
          Done
        </button>
        <button type="button" className="button-quiet" onClick={cancel}>
          Cancel
        </button>
      </div>
    </div>
  );
}

/** Attaches a file of the person's own files, and takes one off the row. Needs files to be on. */
function FileEditor({ column, value, rowId, changed, cancel }: EditProps) {
  const { config, fail } = useSession();
  const [files, setFiles] = useState<Files["files"]>([]);
  const [chosen, setChosen] = useState("");
  const [problem, setProblem] = useState("");
  const attached = (value as { id: string; name: string }[] | null) ?? [];
  const [picked, setPicked] = useState<File>();
  // The id of a file that is uploaded but not attached yet. Pressing again only attaches it. Choosing another file forgets it.
  const [kept, setKept] = useState<string>();
  const [percent, setPercent] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [inputKey, setInputKey] = useState(0);

  useEffect(() => {
    if (!config.files) return;
    api<Files>("GET", "/api/files").then(
      (found) => setFiles(found.files),
      (failure) => setProblem(fail(failure)),
    );
  }, [config.files, fail]);

  if (!config.files) return <p role="alert">Files are turned off.</p>;

  async function attach() {
    try {
      await api("POST", `/api/rows/${rowId}/files/${column.id}`, { file_id: chosen });
      setChosen("");
      changed();
    } catch (failure) {
      setProblem(fail(failure));
    }
  }

  async function remove(id: string) {
    try {
      await api("DELETE", `/api/rows/${rowId}/files/${column.id}/${id}`);
      changed();
    } catch (failure) {
      setProblem(fail(failure));
    }
  }

  async function download(id: string) {
    try {
      const link = document.createElement("a");
      link.href = (await api<{ url: string }>("GET", `/api/rows/${rowId}/files/${column.id}/${id}/download`)).url;
      link.click();
    } catch (failure) {
      setProblem(fail(failure));
    }
  }

  // The file is uploaded, then attached, as the card files are. If the attaching fails, the file is still in the person's files.
  async function upload(file: File) {
    setBusy(true);
    setProblem("");
    let stored = kept ?? "";
    let uploaded = stored !== "";
    try {
      if (!uploaded) {
        const started = await api<Started>("POST", "/api/files", { name: file.name, size: file.size, type: file.type });
        stored = started.file.id;
        await put(started.upload, file, setPercent, new AbortController().signal).catch(async (error) => {
          // Frees the space now. If this fails too, the server removes it within a day.
          await request("DELETE", `/api/files/${stored}`).catch(() => {});
          throw error;
        });
        await api("POST", `/api/files/${stored}/finish`);
        uploaded = true;
      }
      await api("POST", `/api/rows/${rowId}/files/${column.id}`, { file_id: stored });
      setKept(undefined);
      setPicked(undefined);
      setInputKey((count) => count + 1);
      changed();
    } catch (failure) {
      if (uploaded) setKept(stored);
      setProblem(uploaded ? `${fail(failure)} It is still in your files.` : fail(failure));
    } finally {
      setPercent(null);
      setBusy(false);
    }
  }

  const choices = files.filter((file) => !attached.some((item) => item.id === file.id));
  return (
    <div className="flex min-w-64 flex-col gap-2">
      <ul className="flex flex-col gap-1">
        {attached.map((file) => (
          <li key={file.id} className="flex flex-wrap items-center gap-2">
            <span className="min-w-0 flex-1">{file.name}</span>
            <button type="button" className="button-quiet" aria-label={`Download ${file.name}`} onClick={() => download(file.id)}>
              Download
            </button>
            <button type="button" className="button-quiet" aria-label={`Remove ${file.name} from this row`} onClick={() => remove(file.id)}>
              Remove
            </button>
          </li>
        ))}
      </ul>
      <div className="flex flex-col gap-2">
        <label className="flex flex-col gap-1">
          Upload a new file
          <input
            key={inputKey}
            type="file"
            className="input py-1"
            disabled={busy}
            onChange={(event) => {
              setPicked(event.target.files?.[0]);
              setKept(undefined);
            }}
          />
        </label>
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" className="button-quiet" disabled={!picked || busy} onClick={() => picked && void upload(picked)}>
            Upload and attach the file
          </button>
          {percent !== null && <progress aria-label="Upload progress" className="h-2 min-w-0 flex-1 accent-accent" max={100} value={percent} />}
        </div>
      </div>
      <div className="flex flex-wrap gap-2">
        <select aria-label="Choose a file to attach" className="input min-h-9 min-w-0 flex-1 py-1" value={chosen} onChange={(event) => setChosen(event.target.value)}>
          <option value="">Choose a file</option>
          {choices.map((file) => (
            <option key={file.id} value={file.id}>
              {file.name}
            </option>
          ))}
        </select>
        <button type="button" className="button-quiet" disabled={chosen === ""} onClick={attach}>
          Attach the file
        </button>
      </div>
      {problem && <p role="alert">{problem}</p>}
      <button type="button" className="button-quiet self-start" onClick={cancel}>
        Close
      </button>
    </div>
  );
}
