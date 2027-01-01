"use client";

import { notFound, useParams, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { Ask } from "@/components/ask";
import { Notes } from "@/components/meetings/notes";
import { Parts } from "@/components/meetings/parts";
import { Recorder } from "@/components/meetings/recorder";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { Tabs } from "@/components/tabs";
import { Talk } from "@/components/talk";
import { api, type ApiError, type Meeting, type TeamSummary } from "@/lib/api";
import { network, Outbox, type OutboxState } from "@/lib/meeting-upload";
import { lengthOf, lengthProblem, missingWords, soundProblem } from "@/lib/meetings";

// The sections, in the order of the tabs. Sharing and settings are the owner's only.
const SECTIONS = [
  { key: "notes", title: "Notes", ownerOnly: false },
  { key: "parts", title: "Parts", ownerOnly: false },
  { key: "sharing", title: "Sharing", ownerOnly: true },
  { key: "settings", title: "Settings", ownerOnly: true },
];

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

/** One meeting: its recording, then its sections as tabs. The recording stays on top, so a tab change does not end it. */
function Detail({ id }: { id: string }) {
  const { fail } = useSession();
  const router = useRouter();
  const params = useSearchParams();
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
    api<TeamSummary[]>("GET", "/api/teams").then(
      (found) => setTeams(found.filter((item) => item.role !== "viewer")),
      () => setTeams([]),
    );
  }, []);

  // The page reads the meeting when it opens, and again after the outbox has sent its parts.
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

  if (!meeting)
    return (
      <Page title="Meeting" wide>
        {error ? (
          <p role="alert" className="mt-4">
            {error}
          </p>
        ) : (
          <p role="status" className="mt-4">
            Loading
          </p>
        )}
      </Page>
    );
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

  const sections = SECTIONS.filter((section) => mine || !section.ownerOnly);
  const asked = params.get("show");
  const show = sections.find((section) => section.key === asked)?.key ?? "notes";
  const tabs = sections.map((section) => ({ key: section.key, title: section.title, href: `/meetings/${id}?show=${section.key}` }));

  return (
    <Page title={meeting.title} wide tabs={<Tabs label="Meeting sections" items={tabs} current={show} />}>
      <div className="flex flex-col gap-6 wrap-break-word">
        <p className="text-muted">
          {meeting.state === "recording" ? "Recording" : "Stopped"}
          {meeting.team_id ? (shared ? `. Shared with ${shared.name}.` : ". Shared with a team.") : ". Only you can see this meeting."}
        </p>

        {error && <p role="alert">{error}</p>}
        {news && <p role="status">{news}</p>}
        {meeting.missing.length > 0 && <p role="alert">{missingWords(meeting.missing)}</p>}

        {mine && meeting.state === "recording" && (
          <section aria-label="Recording" className="panel flex flex-col gap-4">
            <h2 className="text-base">Record</h2>
            <Recorder
              outbox={outbox}
              nextNumber={nextNumber}
              onStopped={(seconds) =>
                void change(() => api("POST", `/api/meetings/${id}/stop`, { seconds }), "The recording has stopped.")
              }
            />
            <label className="field">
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

        {show === "notes" && (
          <>
            <Notes
              meeting={meeting}
              reload={load}
              actions={
                canWrite && (
                  <button
                    type="button"
                    className="button-quiet"
                    onClick={() => void change(() => api("POST", `/api/meetings/${id}/notes/write`), "The notes are being written.")}
                  >
                    Write the notes again
                  </button>
                )
              }
            />
          </>
        )}

        {show === "parts" && (
          <section aria-label="Parts" className="flex flex-col gap-3">
            <h2 className="text-base">Parts</h2>
            <Parts meetingId={id} parts={meeting.parts} mine={mine} reload={load} />
          </section>
        )}

        {show === "sharing" && (
          <section aria-label="Sharing" className="flex flex-col gap-3">
            <h2 className="text-base">Sharing</h2>
            {meeting.team_id ? (
              <div>
                <Ask
                  label="Make it private"
                  question="Make this meeting private? The team stops seeing it."
                  yes="Make it private"
                  no="Keep it shared"
                  disabled={false}
                  onYes={() => change(() => api("DELETE", `/api/meetings/${id}/share`), "The meeting is private again.")}
                />
              </div>
            ) : (
              <form
                className="flex max-w-sm flex-col gap-3"
                onSubmit={(event) => {
                  event.preventDefault();
                  void change(() => api("POST", `/api/meetings/${id}/share`, { team_id: team }), "The meeting is shared with the team.");
                }}
              >
                <label className="field">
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
                <div>
                  <button type="submit" className="button" disabled={team === ""}>
                    Share with the team
                  </button>
                </div>
              </form>
            )}
          </section>
        )}

        {show === "settings" && (
          <>
            <section aria-label="Title" className="flex flex-col gap-3">
              <h2 className="text-base">Title</h2>
              <form
                className="flex max-w-sm flex-col gap-3"
                onSubmit={(event) => {
                  event.preventDefault();
                  void change(() => api("POST", `/api/meetings/${id}`, { title: title.trim() }), "The title is saved.");
                }}
              >
                <label className="field">
                  <span>Title</span>
                  <input className="input" value={title} maxLength={200} onChange={(event) => setTitle(event.target.value)} required />
                  <Talk />
                </label>
                <div>
                  <button type="submit" className="button-quiet" disabled={title.trim() === "" || title.trim() === meeting.title}>
                    Save the title
                  </button>
                </div>
              </form>
            </section>
            <section aria-label="Delete" className="flex flex-col gap-3">
              <h2 className="text-base">Delete</h2>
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
            </section>
          </>
        )}
      </div>
    </Page>
  );
}
