"use client";

import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { nameOf } from "@/components/boards/card-parts";
import { Ask } from "@/components/ask";
import { Icon } from "@/components/icon";
import { useSession } from "@/components/session";
import { Time } from "@/components/time";
import { api, type ApiError, type Book, type BookTable, type Comment, type HistoryCell, type HistoryChange, type ShownRow, type TableColumn, type TableKind } from "@/lib/api";
import { cellText, type Context, isEmpty, isWorkedOut } from "@/lib/tables";
import { Editor } from "./editors";
import { LinkNames } from "./link-names";
import type { BookAct } from "./use-book";
import { Talk } from "@/components/talk";

type Shown = { row: ShownRow; comments: Comment[]; history: HistoryChange[] } | { missing: true } | { failure: string };

export type RowDialogProps = {
  book: Book;
  table: BookTable;
  ctx: Context;
  rowId: string;
  /** The rows the grid has loaded, in order, so that the previous and next rows can be opened. */
  ids: string[];
  version: number;
  act: BookAct;
  /** Opens another row, or closes the panel with null. */
  onRow: (id: string | null) => void;
};

/**
 * One row over the grid: every cell with its editor, the comments, and the history in plain sentences.
 * It is read again when the book is read again. What is typed is never replaced, and closing with
 * unsaved text asks first.
 */
export function RowDialog({ book, table, ctx, rowId, ids, version, act, onRow }: RowDialogProps) {
  const { user, fail } = useSession();
  const shell = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const commentsId = useId();
  const historyId = useId();
  const questionId = useId();
  const member = book.role !== "viewer";
  const [shown, setShown] = useState<Shown | null>(null);
  const [reloads, setReloads] = useState(0);
  const [editing, setEditing] = useState<string | null>(null);
  const [typedComment, setTypedComment] = useState("");
  const [editingComment, setEditingComment] = useState<{ id: string; text: string } | null>(null);
  // The change to leave without saving, kept until the person decides.
  const [asking, setAsking] = useState<(() => void) | null>(null);
  const [news, setNews] = useState("");
  const [error, setError] = useState("");

  // The dialog takes the focus when it opens, and gives it back to whatever had it when it goes away.
  useEffect(() => {
    const opener = document.activeElement as HTMLElement;
    shell.current!.showModal();
    return () => opener.focus();
  }, []);

  useEffect(() => {
    let ignore = false;
    Promise.all([api<ShownRow>("GET", `/api/rows/${rowId}`), api<Comment[]>("GET", `/api/rows/${rowId}/comments`), api<HistoryChange[]>("GET", `/api/rows/${rowId}/history`)]).then(
      ([row, comments, history]) => {
        if (!ignore) setShown({ row, comments, history });
      },
      (failed: ApiError) => {
        if (ignore) return;
        setShown(failed.status === 404 ? { missing: true } : { failure: fail(failed) });
      },
    );
    return () => {
      ignore = true;
    };
  }, [rowId, version, reloads, fail]);

  const data = shown && "row" in shown ? shown : null;
  const dirty = editing !== null || typedComment !== "" || editingComment !== null;
  const at = ids.indexOf(rowId);
  const before: string | undefined = at > 0 ? ids[at - 1] : undefined;
  const after: string | undefined = at >= 0 ? ids[at + 1] : undefined;
  const nameColumn = table.columns[0];

  // A change of the page or the dialog that would lose typed text waits for the person's answer.
  function leave(then: () => void) {
    if (dirty) setAsking(() => then);
    else then();
  }

  const close = () => leave(() => shell.current!.close());

  useEffect(() => {
    // Chrome can close a dialog on Escape without a cancel event, so Escape is also taken here.
    function escape(event: KeyboardEvent) {
      if (event.key !== "Escape" || event.isComposing || event.defaultPrevented) return;
      event.preventDefault();
      close();
    }
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  });

  // Runs one change, says what it did and reads the book again, which reads the row again. False when it failed.
  async function run(change: () => Promise<unknown>, done = "") {
    let failed = "";
    setNews("");
    setError("");
    const worked = await act(
      () =>
        change().catch((reason: unknown) => {
          failed = fail(reason);
          throw reason;
        }),
      done,
    );
    setNews(worked ? done : "");
    setError(failed);
    return worked;
  }

  async function save(column: TableColumn, value: unknown, current: ShownRow) {
    setEditing(null);
    // A value that is the same as before is not sent. A link is always sent: it holds only what was added and removed.
    if (column.kind !== "link" && JSON.stringify(value ?? null) === JSON.stringify(current.cells[column.id] ?? null)) return;
    await run(() => api("POST", `/api/tables/${table.id}/rows/change`, { rows: [{ id: rowId, cells: { [column.id]: value } }] }), `Saved ${column.title}.`);
  }

  async function addComment(event: FormEvent) {
    event.preventDefault();
    const sent = typedComment;
    if (await run(() => api("POST", `/api/rows/${rowId}/comments`, { text: sent }), "Added the comment.")) setTypedComment("");
  }

  async function saveComment(event: FormEvent) {
    event.preventDefault();
    const edit = editingComment!;
    if (await run(() => api("POST", `/api/row-comments/${edit.id}`, { text: edit.text }), "Saved the comment.")) setEditingComment(null);
  }

  // A value in a history sentence, as the kind it had when it was written.
  function said(cell: HistoryCell, value: unknown): string {
    if (value !== null && typeof value === "object" && "names" in value) {
      const { names, count } = value as { names: string[]; count: number };
      if (names.length === 0) return "empty";
      return count > names.length ? `${names.join(", ")} and ${count - names.length} more` : names.join(", ");
    }
    if (isEmpty(value)) return "empty";
    const column = table.columns.find((item) => item.id === cell.column_id);
    return cellText({ id: cell.column_id, title: cell.title, kind: cell.kind as TableKind, options: column?.options ?? {} }, value, ctx);
  }

  const title = data ? cellText(nameColumn, data.row.cells[nameColumn.id], ctx) || "Untitled row" : "Row";

  return (
    <dialog
      ref={shell}
      aria-labelledby={titleId}
      className="fixed inset-y-0 right-0 left-auto m-0 hidden h-dvh max-h-dvh w-[44rem] max-w-full flex-col overflow-y-auto border-l border-border bg-surface p-0 text-foreground open:flex backdrop:bg-black/30"
      onCancel={(event) => {
        event.preventDefault();
        close();
      }}
      onClose={() => onRow(null)}
      onClick={(event) => {
        if (event.target === event.currentTarget) close();
      }}
    >
      <div className="flex items-center justify-between gap-3 border-b border-border px-4 py-3">
        <h2 id={titleId} className="min-w-0 truncate text-base">
          {title}
        </h2>
        {/* The row's neighbours are arrows, each named in words; the close cross is the one sign everyone knows. */}
        <div className="flex shrink-0 items-center gap-1">
          <button type="button" className="icon-button" aria-label="Previous row" disabled={!before} onClick={() => leave(() => onRow(before!))}>
            <Icon name="chevron-left" />
          </button>
          <button type="button" className="icon-button" aria-label="Next row" disabled={!after} onClick={() => leave(() => onRow(after!))}>
            <Icon name="chevron-right" />
          </button>
          <button type="button" className="icon-button" aria-label="Close" onClick={close}>
            <Icon name="x" />
          </button>
        </div>
      </div>
      <div className="flex flex-col gap-5 p-4 text-sm">
        <p role="status" className="empty:hidden">
          {news}
        </p>
        {error && <p role="alert">{error}</p>}
        {asking && (
          <div role="group" aria-labelledby={questionId} className="flex flex-col gap-2">
            <p id={questionId}>Leave without saving what you have typed?</p>
            <div className="flex flex-wrap gap-3">
              <button
                type="button"
                className="button"
                onClick={() => {
                  const go = asking;
                  setAsking(null);
                  setEditing(null);
                  setTypedComment("");
                  setEditingComment(null);
                  go();
                }}
              >
                Leave without saving
              </button>
              <button type="button" className="button-quiet" autoFocus onClick={() => setAsking(null)}>
                Keep editing
              </button>
            </div>
          </div>
        )}
        {shown && "missing" in shown && <p>This row is no longer here.</p>}
        {shown && "failure" in shown && <p role="alert">{shown.failure}</p>}
        {!shown && <p role="status">Loading</p>}
        {data && (
          <>
            <ul className="flex flex-col gap-4">
              {table.columns.map((column) => {
                const value = data.row.cells[column.id];
                return (
                  <li key={column.id} className="flex flex-col gap-2 border-b border-border pb-4">
                    <p className="text-sm text-muted">{column.title}</p>
                    {editing === column.id ? (
                      <Editor
                        book={book}
                        rowId={rowId}
                        column={column}
                        value={value}
                        ctx={ctx}
                        act={act}
                        commit={(next) => void save(column, next, data.row)}
                        cancel={() => setEditing(null)}
                        changed={() => setReloads((count) => count + 1)}
                      />
                    ) : (
                      <div className="flex flex-wrap items-center gap-3">
                        <span>{column.kind === "link" && !isEmpty(value) ? <LinkNames book={book} column={column} value={value} /> : cellText(column, value, ctx) || "Empty"}</span>
                        {isWorkedOut(column.kind) && <span className="text-sm text-muted">This value is worked out and cannot be changed.</span>}
                        {member && !isWorkedOut(column.kind) && (
                          <button type="button" className="button-quiet" aria-label={`Change ${column.title}`} onClick={() => setEditing(column.id)}>
                            Change
                          </button>
                        )}
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
            <section aria-labelledby={commentsId} className="flex flex-col gap-4 border-t border-border pt-5">
              <h3 id={commentsId} className="text-base font-medium">
                Comments
              </h3>
              {data.comments.length === 0 && <p>No comments yet.</p>}
              <ul className="flex flex-col gap-4">
                {data.comments.map((comment) => {
                  const writer = comment.user_id === user!.id;
                  const name = nameOf(book, comment.user_id, comment.name);
                  const editable = editingComment?.id === comment.id;
                  return (
                    <li key={comment.id} className="flex flex-col gap-2">
                      <p>
                        <span className="font-medium">{name}</span>, <Time at={comment.created_at} />
                      </p>
                      {editable ? (
                        <form className="flex flex-col gap-2" onSubmit={saveComment}>
                          <label className="flex flex-col gap-1">
                            Edit the comment
                            <textarea className="input min-h-20 py-2" value={editingComment.text} onChange={(event) => setEditingComment({ id: comment.id, text: event.target.value })} />
                            <Talk />
                          </label>
                          <div className="flex flex-wrap gap-3">
                            <button className="button">Save the comment</button>
                            <button type="button" className="button-quiet" onClick={() => setEditingComment(null)}>
                              Cancel
                            </button>
                          </div>
                        </form>
                      ) : (
                        <p className="whitespace-pre-line">{comment.text}</p>
                      )}
                      {member && writer && !editable && (
                        <button type="button" className="button-quiet self-start" aria-label={`Edit the comment by ${name}`} onClick={() => setEditingComment({ id: comment.id, text: comment.text })}>
                          Edit
                        </button>
                      )}
                      {member && (writer || book.role === "owner") && (
                        <Ask
                          label="Delete"
                          name={`Delete the comment by ${name}`}
                          question="Delete this comment? It cannot be brought back."
                          yes="Delete the comment"
                          no="Keep it"
                          disabled={false}
                          onYes={() => run(() => api("DELETE", `/api/row-comments/${comment.id}`), "Deleted the comment.")}
                        />
                      )}
                    </li>
                  );
                })}
              </ul>
              {member && (
                <form className="flex flex-col gap-2" onSubmit={addComment}>
                  <label className="flex flex-col gap-1">
                    Write a comment
                    <textarea className="input min-h-20 py-2" value={typedComment} onChange={(event) => setTypedComment(event.target.value)} />
                    <Talk />
                  </label>
                  <button className="button self-start" disabled={typedComment.trim() === ""}>
                    Add the comment
                  </button>
                </form>
              )}
            </section>
            <section aria-labelledby={historyId} className="flex flex-col gap-3 border-t border-border pt-5">
              <h3 id={historyId} className="text-base font-medium">
                History
              </h3>
              {data.history.length === 0 && <p>No changes yet.</p>}
              <ul className="flex flex-col gap-3">
                {data.history.map((change) => (
                  <li key={change.id} className="flex flex-col gap-1">
                    {change.cells.map((cell) => (
                      <p key={cell.column_id}>{`${change.who} changed ${cell.title} from ${said(cell, cell.old)} to ${said(cell, cell.new)}.`}</p>
                    ))}
                    <Time at={change.at} />
                  </li>
                ))}
              </ul>
            </section>
          </>
        )}
      </div>
    </dialog>
  );
}
