"use client";

import { useEffect, useState } from "react";
import { useSession } from "@/components/session";
import { api, type ApiError, type Board, type BoardSummary, type Meeting, type MeetingTask, type TeamSummary } from "@/lib/api";
import { notesWords } from "@/lib/meetings";
import { SidePanel } from "@/components/side-panel";
import { Talk } from "@/components/talk";

/** The summary, decisions and tasks. A task becomes a card only when its person picks a board and list. */
export function Notes({ meeting, reload, actions }: { meeting: Meeting; reload: () => Promise<void>; actions?: React.ReactNode }) {
  const { fail } = useSession();
  const [ticked, setTicked] = useState<Set<string>>(new Set());
  const [teams, setTeams] = useState<TeamSummary[]>([]);
  const [team, setTeam] = useState("");
  const [boards, setBoards] = useState<BoardSummary[]>([]);
  const [board, setBoard] = useState<Board | null>(null);
  const [list, setList] = useState("");
  const [error, setError] = useState("");
  // A failed save of the corrections is shown in their panel, which covers this page while it is open.
  const [correctError, setCorrectError] = useState("");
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
    setCorrectError("");
    setSummaryDraft(meeting.summary);
    setDecisionsDraft(meeting.decisions.join("\n"));
    setTaskDrafts(Object.fromEntries(meeting.tasks.map((task): [string, string] => [task.id, task.text])));
    setNews("");
    setEditing(true);
  }

  /** Saves the owner's corrections. A save that fails keeps the draft, so nothing typed is lost. */
  async function saveCorrections() {
    setBusy(true);
    setCorrectError("");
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
      setCorrectError(fail(failure));
    }
    setBusy(false);
  }

  return (
    <section aria-label="Notes" className="flex flex-col gap-6">
      {/* The actions for the whole of the notes sit in one row at the top right, so they do not take a line each. */}
      {(actions || (meeting.mine && meeting.notes_state === "ready")) && (
        <div className="flex flex-wrap justify-end gap-2">
          {actions}
          {meeting.mine && meeting.notes_state === "ready" && (
            <button type="button" className="button-quiet" onClick={startCorrecting}>
              Correct the notes
            </button>
          )}
        </div>
      )}
      {meeting.notes_state !== "ready" &&  <p>{meeting.problem ?? notesWords(meeting.notes_state)}</p>}
      {meeting.summary && (
        <div>
          <h2 className="text-base">Summary</h2>
          <p className="mt-1">{meeting.summary}</p>
        </div>
      )}
      {meeting.decisions.length > 0 && (
        <div>
          <h2 className="text-base">Decisions</h2>
          <ul className="mt-1 list-disc pl-6">
            {meeting.decisions.map((decision, index) => (
              <li key={index}>{decision}</li>
            ))}
          </ul>
        </div>
      )}
      {meeting.tasks.length > 0 && (
        <div>
          <h2 className="text-base">Tasks</h2>
          <ul className="list mt-2">
            {meeting.tasks.map((task) => (
              <li key={task.id} className="flex flex-wrap items-start gap-x-3 gap-y-1 px-3 py-2.5">
                {task.made ? (
                  <span>{task.text}. A card is made.</span>
                ) : (
                  <label className="flex items-start gap-2">
                    <input type="checkbox" checked={ticked.has(task.id)} onChange={() => toggle(task)} />
                    <span>{task.text}</span>
                  </label>
                )}
                {task.who?.text && <span>{`Who: ${task.who.text}.`}</span>}
                {task.when?.text && <span>{`By: ${task.when.text}.`}</span>}
              </li>
            ))}
          </ul>
          {open.length > 0 && (
            <form
              className="mt-3 flex flex-wrap items-end gap-3"
              aria-label="Make cards"
              onSubmit={(event) => {
                event.preventDefault();
                void (board && makeCards(board, list));
              }}
            >
              <label className="field">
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
              <label className="field">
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
              <label className="field">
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
      <SidePanel title="Correct the notes" open={editing} onClose={() => setEditing(false)} wide>
        <form
          aria-label="Correct the notes"
          className="flex flex-col gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            void saveCorrections();
          }}
        >
          <label className="field">
            <span>Summary</span>
            <textarea className="input" rows={4} maxLength={2000} value={summaryDraft} onChange={(event) => setSummaryDraft(event.target.value)} />
            <Talk />
          </label>
          <label className="field">
            <span>Decisions, one on each line</span>
            <textarea className="input" rows={4} value={decisionsDraft} onChange={(event) => setDecisionsDraft(event.target.value)} />
            <Talk />
          </label>
          {meeting.tasks.map((task, index) => (
            <label key={task.id} className="field">
              <span>{`Task ${index + 1}`}</span>
              <input className="input" maxLength={300} value={taskDrafts[task.id]} onChange={(event) => setTaskDrafts({ ...taskDrafts, [task.id]: event.target.value })} />
              <Talk />
            </label>
          ))}
          {correctError && <p role="alert">{correctError}</p>}
          <div className="flex flex-wrap gap-3">
            <button type="submit" className="button" disabled={busy}>
              Save the notes
            </button>
            <button type="button" className="button-quiet" onClick={() => setEditing(false)}>
              Cancel
            </button>
          </div>
        </form>
      </SidePanel>
      {news && (
        <p role="status">
          {news}
        </p>
      )}
      {error && (
        <p role="alert">
          {error}
        </p>
      )}
    </section>
  );
}
