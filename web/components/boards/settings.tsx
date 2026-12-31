"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { Ask } from "@/components/ask";
import { useSession } from "@/components/session";
import { api, type Board, type BoardColour } from "@/lib/api";
import { colourName, COLOURS } from "@/lib/boards";
import { canChange, Part } from "./card-parts";
import { SaveTemplate } from "./save-template";
import { Share } from "./share";
import type { Act } from "./use-board";
import { Talk } from "@/components/talk";

const colours = Object.keys(COLOURS) as BoardColour[];

/** The name and colour, archive and bring back, and delete for an owner. Labels are managed on the cards. */
export function Settings({ board, act }: { board: Board; act: Act }) {
  const { fail } = useSession();
  const router = useRouter();
  // What is typed; null until it is changed, so that a newer reading of the board shows through.
  const [name, setName] = useState<string | null>(null);
  const [shade, setShade] = useState<BoardColour | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");

  if (!canChange(board))
    return (
      <Part title="Settings">
        <p>
          The name is {board.title}. The colour is {board.colour}. Only members change these settings.
        </p>
      </Part>
    );

  // Only what differs from the board is sent, so that a stale name is never sent back.
  const title = name ?? board.title;
  const colour = shade ?? board.colour;
  const changes = { ...(title !== board.title && { title }), ...(colour !== board.colour && { colour }) };
  const dirty = Object.keys(changes).length > 0;

  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (await act(() => api("POST", `/api/boards/${board.id}`, changes), "Saved the board.")) {
      setName(null);
      setShade(null);
    }
  }

  async function toggle() {
    await act(
      () => api("POST", `/api/boards/${board.id}`, { archived: !board.archived }),
      board.archived ? "Brought back the board." : "Archived the board.",
    );
  }

  async function remove() {
    setBusy(true);
    setFailure("");
    try {
      await api("DELETE", `/api/boards/${board.id}`);
      router.push("/boards");
    } catch (reason) {
      setFailure(fail(reason));
      setBusy(false);
    }
  }

  return (
    <>
      <Part title="Name and colour">
        <form className="flex max-w-sm flex-col gap-4" onSubmit={save}>
          <label className="flex flex-col gap-1">
            Board name
            <input className="input" required maxLength={200} value={title} onChange={(event) => setName(event.target.value)} />
            <Talk />
          </label>
          <label className="flex flex-col gap-1">
            Colour
            <select className="input" value={colour} onChange={(event) => setShade(event.target.value as BoardColour)}>
              {colours.map((item) => (
                <option key={item} value={item}>
                  {colourName(item)}
                </option>
              ))}
            </select>
          </label>
          <button className="button self-start" disabled={!dirty}>
            Save the changes
          </button>
        </form>
      </Part>
      <Part title="Archive">
        <div>
          <button type="button" className="button-quiet" onClick={toggle}>
            {board.archived ? "Bring back the board" : "Archive the board"}
          </button>
        </div>
      </Part>
      <Share board={board} act={act} />
      <SaveTemplate board={board} act={act} />
      {board.role === "owner" && (
        <Part title="Delete">
          <Ask
            label="Delete the board"
            question="Delete this board and everything on it for good? This cannot be undone."
            yes="Yes, delete"
            no="Keep it"
            disabled={busy}
            onYes={remove}
          />
          {failure && <p role="alert">{failure}</p>}
        </Part>
      )}
    </>
  );
}
