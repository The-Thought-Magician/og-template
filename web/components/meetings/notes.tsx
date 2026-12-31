"use client";

import { useEffect, useState } from "react";
import { useSession } from "@/components/session";
import { api, type ApiError, type Board, type BoardSummary, type Meeting, type MeetingTask, type TeamSummary } from "@/lib/api";
import { notesWords } from "@/lib/meetings";
import { Talk } from "@/components/talk";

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
  const [editing, setEditing] = useState(false);
  const [summaryDraft, setSummaryDraft] = useState("");
  const [decisionsDraft, setDecisionsDraft] = useState("");
  const [taskDrafts, setTaskDrafts] = useState<Record<string, string>>({});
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

  async function makeCards(target: Board, chosen: string) {
    setBusy(true);
    setError("");
    setNews("");
    const problems: string[] = [];
    let made = 0;
    for (const task of open.filter((item) => ticked.has(item.id))) {
      try {
        await api("POST", `/api/meetings/${meeting.id}/tasks/${task.id}/card`, { board_id: target.id, list_id: chosen });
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

  function startCorrecting() {
    setSummaryDraft(meeting.summary);
    setDecisionsDraft(meeting.decisions.join("\n"));
    setTaskDrafts(Object.fromEntries(meeting.tasks.map((task): [string, string] => [task.id, task.text])));
    setNews("");
    setEditing(true);
  }

  /** Saves the owner's corrections. A save that fails keeps the draft, so nothing typed is lost. */
  async function saveCorrections() {
    setBusy(true);
    setError("");
    setNews("");
    try {
      await api("POST", `/api/meetings/${meeting.id}/notes`, {
        summary: summaryDraft,
        decisions: decisionsDraft.split("\n").map((line) => line.trim()).filter((line) => line !== ""),
        tasks: meeting.tasks.map((task) => ({ id: task.id, text: taskDrafts[task.id] })),
      });
      setEditing(false);
      setNews("The notes are saved.");
      await reload();
    } catch (failure) {
      setError(fail(failure));
    }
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
                void (board && makeCards(board, list));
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
                <select className="input" value={board?.id ?? ""} onChange={(event) => void chooseBoard(event.target.value)} disabled={boards.length === 0}>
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
      {meeting.mine && meeting.notes_state === "ready" && !editing && (
        <div>
          <button type="button" className="button-quiet" onClick={startCorrecting}>
            Correct the notes
          </button>
        </div>
      )}
      {editing && (
        <form
          aria-label="Correct the notes"
          className="flex flex-col gap-3"
          onSubmit={(event) => {
            event.preventDefault();
            void saveCorrections();
          }}
        >
          <label className="flex flex-col gap-1">
            <span>Summary</span>
            <textarea className="input" rows={3} maxLength={2000} value={summaryDraft} onChange={(event) => setSummaryDraft(event.target.value)} />
            <Talk />
          </label>
          <label className="flex flex-col gap-1">
            <span>Decisions, one on each line</span>
            <textarea className="input" rows={3} value={decisionsDraft} onChange={(event) => setDecisionsDraft(event.target.value)} />
            <Talk />
          </label>
          {meeting.tasks.map((task, index) => (
            <label key={task.id} className="flex flex-col gap-1">
              <span>{`Task ${index + 1}`}</span>
              <input className="input" maxLength={300} value={taskDrafts[task.id]} onChange={(event) => setTaskDrafts({ ...taskDrafts, [task.id]: event.target.value })} />
              <Talk />
            </label>
          ))}
          <div className="flex flex-wrap gap-3">
            <button type="submit" className="button" disabled={busy}>
              Save the notes
            </button>
            <button type="button" className="button-quiet" onClick={() => setEditing(false)}>
              Cancel
            </button>
          </div>
        </form>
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
