"use client";

import { api, type Board } from "@/lib/api";
import { Part } from "./card-parts";
import type { Act } from "./use-board";

/** Saves a copy of the board as a template of its team. Members only; the caller shows it to them. */
export function SaveTemplate({ board, act }: { board: Board; act: Act }) {
  return (
    <Part title="Template">
      <p>People, due dates, comments and files are not copied.</p>
      <div>
        <button type="button" className="button-quiet" onClick={() => act(() => api("POST", `/api/boards/${board.id}/template`), "Saved a template of the board.")}>
          Save as a template
        </button>
      </div>
    </Part>
  );
}
