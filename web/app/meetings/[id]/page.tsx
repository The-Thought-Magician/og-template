"use client";

import { notFound, useParams, useRouter } from "next/navigation";
import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { Ask } from "@/components/ask";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { Notes } from "@/components/meetings/notes";
import { Parts } from "@/components/meetings/parts";
import { Recorder } from "@/components/meetings/recorder";
import { api, type ApiError, type Meeting, type TeamSummary } from "@/lib/api";
import { network, Outbox, type OutboxState } from "@/lib/meeting-upload";
import { lengthOf, lengthProblem, missingWords, soundProblem } from "@/lib/meetings";
import { Talk } from "@/components/talk";

export default function MeetingPage() {
  const user = useSignedIn();
  if (!useSession().config.meetings) notFound();
  const { id } = useParams<{ id: string }>();
  return (
    user && (
      <Suspense>
        <Detail key={id} id={id} />
      </Suspense>
    )
  );
}

/** One meeting: its title, sharing, recording or upload, parts, notes and deletion. */
function Detail({ id }: { id: string }) {
  const { fail } = useSession();
  const router = useRouter();
  const [meeting, setMeeting] = useState<Meeting | null>(null);
  const [teams, setTeams] = useState<TeamSummary[]>([]);
  const [error, setError] = useState("");
  const [news, setNews] = useState("");
  const [title, setTitle] = useState("");
  const [team, setTeam] = useState("");
  const [sending, setSending] = useState<OutboxState>({ waiting: 0, failed: [] });
  const [outbox] = useState(() => new Outbox(id, network, setSending));
  // The number of the next part. Recorded parts and uploaded files share it, so no two clash.
  const numbers = useRef(0);

  const load = useCallback(
    () =>
      api<Meeting>("GET", `/api/meetings/${id}`).then(
        (found) => {
          setMeeting(found);
          setTitle(found.title);
          numbers.current = Math.max(numbers.current, ...found.parts.map((part) => part.number));
        },
        (failure: ApiError) => setError(fail(failure)),
      ),
    [id, fail],
  );

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    api<TeamSummary[]>("GET", "/api/teams").then(
      (found) => setTeams(found.filter((item) => item.role !== "viewer")),
      () => setTeams([]),
    );
  }, []);

  // A sent part changes the parts, so the page reads them again when the outbox has run.
  useEffect(() => {
    if (sending.waiting === 0) void load();
  }, [sending, load]);

  useEffect(() => () => outbox.stop(), [outbox]);

  // Leaving while parts wait to be sent asks first.
  useEffect(() => {
    if (sending.waiting === 0) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [sending.waiting]);

  async function change(work: () => Promise<unknown>, done: string) {
    setError("");
    setNews("");
    try {
      await work();
      setNews(done);
      await load();
    } catch (failure) {
      setError(fail(failure));
    }
  }

  if (!meeting) return <Page title="Meeting">{error ? <p role="alert">{error}</p> : <p role="status">Loading</p>}</Page>;
  const mine = meeting.mine;
  const shared = teams.find((item) => item.id === meeting.team_id);
  const allHeard = meeting.parts.length > 0 && meeting.parts.every((part) => part.state === "done");
  // Notes left writing for a while are written again too: the API says when that is not yet allowed.
  const canWrite = mine && meeting.state === "stopped" && allHeard;
  const nextNumber = () => {
    numbers.current += 1;
    return numbers.current;
  };

  async function upload(file: File) {
    const problem = soundProblem(file);
    if (problem) {
      setError(problem);
      return;
    }
    // The length is read by the browser; a file it cannot read is refused rather than sent.
    const seconds = await lengthOf(file).catch(() => null);
    const long = seconds === null ? "That file could not be read. Try another file." : lengthProblem(seconds);
    if (long) {
      setError(long);
      return;
    }
    setError("");
    outbox.add(nextNumber(), file);
  }

  return (
    <Page title={meeting.title}>
      <div className="flex flex-col gap-10">
        <p>
          {meeting.state === "recording" ? "Recording" : "Stopped"}
          {meeting.team_id ? (shared ? `. Shared with ${shared.name}.` : ". Shared with a team.") : ". Only you can see this meeting."}
        </p>

        {error && <p role="alert">{error}</p>}
        {news && <p role="status">{news}</p>}
        {meeting.missing.length > 0 && <p role="alert">{missingWords(meeting.missing)}</p>}

        {mine && (
          <section aria-label="Title" className="flex flex-col gap-3">
            <form
              className="flex flex-wrap items-end gap-3"
              onSubmit={(event) => {
                event.preventDefault();
                void change(() => api("POST", `/api/meetings/${id}`, { title: title.trim() }), "The title is saved.");
              }}
            >
              <label className="flex flex-col gap-1">
                <span>Title</span>
                <input className="input" value={title} maxLength={200} onChange={(event) => setTitle(event.target.value)} required />
                <Talk />
              </label>
              <button type="submit" className="button-quiet" disabled={title.trim() === "" || title.trim() === meeting.title}>
                Save the title
              </button>
            </form>
          </section>
        )}

        {mine && (
          <section aria-label="Sharing" className="flex flex-col gap-3">
            <h2>Sharing</h2>
            {meeting.team_id ? (
              <Ask
                label="Make it private"
                question="Make this meeting private? The team stops seeing it."
                yes="Make it private"
                no="Keep it shared"
                disabled={false}
                onYes={() => change(() => api("DELETE", `/api/meetings/${id}/share`), "The meeting is private again.")}
              />
            ) : (
              <form
                className="flex flex-wrap items-end gap-3"
                onSubmit={(event) => {
                  event.preventDefault();
                  void change(() => api("POST", `/api/meetings/${id}/share`, { team_id: team }), "The meeting is shared with the team.");
                }}
              >
                <label className="flex flex-col gap-1">
                  <span>Team</span>
                  <select className="input" value={team} onChange={(event) => setTeam(event.target.value)}>
                    <option value="">Choose a team</option>
                    {teams.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.name}
                      </option>
                    ))}
                  </select>
                </label>
                <button type="submit" className="button-quiet" disabled={team === ""}>
                  Share with the team
                </button>
              </form>
            )}
          </section>
        )}

        {mine && meeting.state === "recording" && (
          <section aria-label="Recording" className="flex flex-col gap-4">
            <h2>Record</h2>
            <Recorder
              outbox={outbox}
              nextNumber={nextNumber}
              onStopped={(seconds) =>
                void change(() => api("POST", `/api/meetings/${id}/stop`, { seconds }), "The recording has stopped.")
              }
            />
            <label className="flex flex-col gap-1">
              <span>Or upload an audio file of up to 5 minutes</span>
              <input
                type="file"
                accept="audio/*"
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  event.target.value = "";
                  if (file) void upload(file);
                }}
              />
            </label>
          </section>
        )}

        {sending.waiting > 0 && (
          <p role="status">{`${sending.waiting} part${sending.waiting === 1 ? "" : "s"} waiting to be sent. Keep this page open.`}</p>
        )}
        {sending.failed.map((line) => (
          <p key={line} role="alert">
            {line}
          </p>
        ))}

        <section aria-label="Parts" className="flex flex-col gap-3">
          <h2>Parts</h2>
          <Parts meetingId={id} parts={meeting.parts} mine={mine} reload={load} />
        </section>

        {canWrite && (
          <div>
            <button
              type="button"
              className="button-quiet"
              onClick={() => void change(() => api("POST", `/api/meetings/${id}/notes/write`), "The notes are being written.")}
            >
              Write the notes again
            </button>
          </div>
        )}

        <section aria-label="Notes" className="flex flex-col gap-3">
          <h2>Notes</h2>
          <Notes meeting={meeting} reload={load} />
        </section>

        {mine && (
          <div>
            <Ask
              label="Delete this meeting"
              question="Delete this meeting? Its text, notes and audio are removed, and cannot be brought back."
              yes="Delete the meeting"
              no="Keep it"
              disabled={false}
              onYes={async () => {
                try {
                  await api("DELETE", `/api/meetings/${id}`);
                  router.push("/meetings");
                } catch (failure) {
                  setError(fail(failure));
                }
              }}
            />
          </div>
        )}
      </div>
    </Page>
  );
}
