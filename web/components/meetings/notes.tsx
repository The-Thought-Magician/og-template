"use client";

import { useEffect, useState } from "react";
import { useSession } from "@/components/session";
import { api, type ApiError, type Board, type BoardSummary, type Meeting, type MeetingTask, type TeamSummary } from "@/lib/api";
import { notesWords } from "@/lib/meetings";

/** The summary, decisions and tasks. A task becomes a card only when its person picks a board and list. */
export function Notes({ meeting, reload }: { meeting: Meeting; reload: () => Promise<void> }) {
  const { fail } = useSession();
  const [ticked, setTicked] = useState<Set<string>>(new Set());
  const [teams, setTeams] = useState<TeamSummary[]>([]);
  const [team, setTeam] = useState("");
  const [boards, setBoards] = useState<BoardSummary[]>([]);
  const [board, setBoard] = useState<Board | null>(null);
  const [list, setList] = useState("");
  const [error, setError] = useState("");
  const [news, setNews] = useState("");
  const [busy, setBusy] = useState(false);
  const open = meeting.tasks.filter((task) => !task.made);

  useEffect(() => {
    api<TeamSummary[]>("GET", "/api/teams").then(
      (found) => setTeams(found.filter((item) => item.role !== "viewer")),
      (failure: ApiError) => setError(fail(failure)),
    );
  }, [fail]);

  async function chooseTeam(id: string) {
    setTeam(id);
    setBoard(null);
    setList("");
    setBoards([]);
    if (!id) return;
    try {
      const found = await api<BoardSummary[]>("GET", `/api/teams/${id}/boards`);
      setBoards(found.filter((item) => !item.archived));
    } catch (failure) {
      setError(fail(failure));
    }
  }

  async function chooseBoard(id: string) {
    setList("");
    setBoard(null);
    if (!id) return;
    try {
      setBoard(await api<Board>("GET", `/api/boards/${id}`));
    } catch (failure) {
      setError(fail(failure));
    }
  }

  function toggle(task: MeetingTask) {
    setTicked((current) => {
      const next = new Set(current);
      if (next.has(task.id)) next.delete(task.id);
      else next.add(task.id);
      return next;
    });
  }

  async function makeCards() {
    if (!board || !list) return;
    setBusy(true);
    setError("");
    setNews("");
    const problems: string[] = [];
    let made = 0;
    for (const task of open.filter((item) => ticked.has(item.id))) {
      try {
        await api("POST", `/api/meetings/${meeting.id}/tasks/${task.id}/card`, { board_id: board.id, list_id: list });
        made += 1;
      } catch (failure) {
        problems.push(`"${task.text}": ${fail(failure)}`);
      }
    }
    setTicked(new Set());
    setNews(made === 1 ? "One card was made." : `${made} cards were made.`);
    setError(problems.join(" "));
    await reload();
    setBusy(false);
  }

  return (
    <section aria-label="Notes" className="mt-8 flex flex-col gap-4">
      {meeting.notes_state !== "ready" && <p>{meeting.problem ?? notesWords(meeting.notes_state)}</p>}
      {meeting.summary && (
        <div>
          <h2>Summary</h2>
          <p className="mt-2">{meeting.summary}</p>
        </div>
      )}
      {meeting.decisions.length > 0 && (
        <div>
          <h2>Decisions</h2>
          <ul className="mt-2 list-disc pl-6">
            {meeting.decisions.map((decision, index) => (
              <li key={index}>{decision}</li>
            ))}
          </ul>
        </div>
      )}
      {meeting.tasks.length > 0 && (
        <div>
          <h2>Tasks</h2>
          <ul className="mt-2 flex flex-col gap-2">
            {meeting.tasks.map((task) => (
              <li key={task.id} className="flex items-start gap-2">
                {task.made ? (
                  <span>{task.text}. A card is made.</span>
                ) : (
                  <label className="flex items-start gap-2">
                    <input type="checkbox" checked={ticked.has(task.id)} onChange={() => toggle(task)} />
                    <span>{task.text}</span>
                  </label>
                )}
                {task.who && <span>{`Who: ${task.who.text}.`}</span>}
                {task.when && <span>{`By: ${task.when.text}.`}</span>}
              </li>
            ))}
          </ul>
          {open.length > 0 && (
            <form
              className="mt-4 flex flex-wrap items-end gap-3"
              aria-label="Make cards"
              onSubmit={(event) => {
                event.preventDefault();
                void makeCards();
              }}
            >
              <label className="flex flex-col gap-1">
                <span>Team</span>
                <select className="input" value={team} onChange={(event) => void chooseTeam(event.target.value)}>
                  <option value="">Choose a team</option>
                  {teams.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name}
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex flex-col gap-1">
                <span>Board</span>
                <select className="input" value={board?.id ?? ""} onChange={(event) => void chooseBoard(event.target.value)} disabled={!team}>
                  <option value="">Choose a board</option>
                  {boards.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.title}
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex flex-col gap-1">
                <span>List</span>
                <select className="input" value={list} onChange={(event) => setList(event.target.value)} disabled={!board}>
                  <option value="">Choose a list</option>
                  {board?.lists.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.title}
                    </option>
                  ))}
                </select>
              </label>
              <button type="submit" className="button" disabled={busy || ticked.size === 0 || !list}>
                Make cards for the ticked tasks
              </button>
            </form>
          )}
        </div>
      )}
      {news && (
        <p role="status" className="mt-2">
          {news}
        </p>
      )}
      {error && (
        <p role="alert" className="mt-2">
          {error}
        </p>
      )}
    </section>
  );
}
