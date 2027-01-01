"use client";

import { useState } from "react";
import { Ask } from "@/components/ask";
import { api, type Board, type ShareLink } from "@/lib/api";
import { Part } from "./card-parts";
import type { Act } from "./use-board";

/** The view-only link of a board. Only an owner makes or stops it, and a template has none. */
export function Share({ board, act }: { board: Board; act: Act }) {
  const [link, setLink] = useState("");
  const [copied, setCopied] = useState("");
  const [busy, setBusy] = useState(false);
  if (board.role !== "owner" || board.template) return null;

  async function make() {
    setCopied("");
    setBusy(true);
    await act(async () => {
      setLink((await api<ShareLink>("POST", `/api/boards/${board.id}/share`)).link);
    }, board.shared ? "Made a new link. The old one no longer works." : "Made the link.");
    setBusy(false);
  }

  async function stop() {
    setBusy(true);
    if (await act(() => api("DELETE", `/api/boards/${board.id}/share`), "Stopped sharing the board.")) setLink("");
    setBusy(false);
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(link);
      setCopied("Copied.");
    } catch {
      setCopied("Could not copy. Select the link and copy it yourself.");
    }
  }

  return (
    <Part title="View-only link">
      <div className="flex max-w-xl flex-col gap-4">
        <p>Anyone with the link can read this board without signing in. They see names, never email addresses.</p>
        {link && (
          <div className="panel flex flex-col gap-3">
            <div className="flex items-end gap-2">
              <label className="flex min-w-0 flex-1 flex-col gap-1">
                Link to this board
                <input className="input" readOnly value={link} onFocus={(event) => event.target.select()} />
              </label>
              <button type="button" className="button-quiet shrink-0" onClick={copy}>
                Copy the link
              </button>
            </div>
            <p className="text-sm text-muted">The link is shown only now.</p>
            {copied && <p role="status">{copied}</p>}
          </div>
        )}
        {board.shared ? (
          <>
            <p>The link is on. Its address is not shown again.</p>
            <div className="flex flex-wrap items-center gap-3">
              <button type="button" className="button" disabled={busy} onClick={make}>
                Make a new link
              </button>
              <Ask
                plain
                label="Stop sharing"
                question="Stop sharing this board? Its link stops working."
                yes="Yes, stop"
                no="Keep sharing"
                disabled={busy}
                onYes={stop}
              />
            </div>
            <p className="text-sm text-muted">The old link stops working.</p>
          </>
        ) : (
          <div>
            <button type="button" className="button" disabled={busy} onClick={make}>
              Make the link
            </button>
          </div>
        )}
      </div>
    </Part>
  );
}
