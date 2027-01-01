"use client";

import { useRef, useState, type FormEvent } from "react";
import { Ask } from "@/components/ask";
import { useSession } from "@/components/session";
import { Time } from "@/components/time";
import { api, type Board, type Card, type Comment } from "@/lib/api";
import { canChange, nameOf, Part, type Report, type Run, useUnsaved } from "./card-parts";
import { Talk } from "@/components/talk";

/** The comments, oldest first. A member writes; a writer edits theirs; the writer or an owner deletes one. */
export function Comments({ board, card, run, busy, report }: { board: Board; card: Card; run: Run; busy: boolean; report: Report }) {
  const { user } = useSession();
  const member = canChange(board);
  const owner = board.role === "owner";
  const heading = useRef<HTMLHeadingElement>(null);
  const [text, setText] = useState("");
  useUnsaved(report, "comment", text === "" ? "" : "the new comment");

  async function add(event: FormEvent) {
    event.preventDefault();
    const sent = text;
    if (await run(() => api("POST", `/api/cards/${card.id}/comments`, { text: sent }), "Added the comment.")) {
      setText("");
    }
  }

  return (
    <Part title="Comments" headingRef={heading}>
      {card.comments.length === 0 && <p>No comments yet.</p>}
      <ul className="flex flex-col gap-4">
        {card.comments.map((comment) => {
          const writer = comment.user_id === user!.id;
          return (
            <CommentRow
              key={comment.id}
              comment={comment}
              name={nameOf(board, comment.user_id, comment.name)}
              editable={member && writer}
              deletable={member && (writer || owner)}
              busy={busy}
              run={run}
              report={report}
              onGone={() => heading.current!.focus()}
            />
          );
        })}
      </ul>
      {member && (
        <form aria-label="Add a comment" className="flex flex-col gap-2" onSubmit={add}>
          <label className="flex flex-col gap-1">
            Write a comment
            <textarea className="input min-h-24 py-2" required maxLength={20000} disabled={busy} value={text} onChange={(event) => setText(event.target.value)} />
            <Talk />
          </label>
          <button className="button-quiet self-start" disabled={busy}>
            Add the comment
          </button>
        </form>
      )}
    </Part>
  );
}

function CommentRow({
  comment,
  name,
  editable,
  deletable,
  busy,
  run,
  report,
  onGone,
}: {
  comment: Comment;
  name: string;
  editable: boolean;
  deletable: boolean;
  busy: boolean;
  run: Run;
  report: Report;
  onGone: () => void;
}) {
  // What is typed while editing; null when the comment is shown as saved.
  const [draft, setDraft] = useState<string | null>(null);
  useUnsaved(report, `comment ${comment.id}`, draft !== null && draft !== comment.text ? `the change to the comment by ${name}` : "");

  async function save(event: FormEvent) {
    event.preventDefault();
    const sent = draft!;
    if (await run(() => api("POST", `/api/comments/${comment.id}`, { text: sent }), "Saved the comment.")) {
      setDraft(null);
    }
  }

  async function remove() {
    if (await run(() => api("DELETE", `/api/comments/${comment.id}`), "Deleted the comment.")) onGone();
  }

  return (
    <li className="flex flex-col gap-2">
      <p className="text-sm text-muted">
        {name}, <Time at={comment.created_at} />
      </p>
      {draft === null ? (
        <p className="whitespace-pre-wrap">{comment.text}</p>
      ) : (
        <form className="flex flex-col gap-2" onSubmit={save}>
          <textarea
            aria-label={`Edit the comment by ${name}`}
            className="input min-h-24 py-2"
            required
            maxLength={20000}
            disabled={busy}
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
          />
          <Talk />
          <div className="flex flex-wrap gap-3">
            <button className="button" disabled={busy}>
              Save the comment
            </button>
            <button type="button" className="button-plain" onClick={() => setDraft(null)}>
              Cancel editing
            </button>
          </div>
        </form>
      )}
      {(editable || deletable) && draft === null && (
        <div className="flex flex-wrap items-center gap-1">
          {editable && (
            <button type="button" className="button-plain" aria-label={`Edit the comment by ${name}`} disabled={busy} onClick={() => setDraft(comment.text)}>
              Edit
            </button>
          )}
          {deletable && (
            <Ask
              plain
              label="Delete"
              name={`Delete the comment by ${name}`}
              question="Delete this comment? This cannot be undone."
              yes="Yes, delete"
              no="Keep it"
              disabled={busy}
              onYes={remove}
            />
          )}
        </div>
      )}
    </li>
  );
}
