"use client";

import { useEffect, useState } from "react";
import { useSession } from "@/components/session";
import { Talk } from "@/components/talk";
import { type ApiError, api, type Crm, crmApi, type MeetingListing, type MeetingSummary } from "@/lib/api";
import { fromZoned, zonedInput } from "@/lib/tables";
import type { Act } from "./use-act";

type Kind = "note" | "call" | "meeting";

/** Writes a note, a call or a meeting on a record, with its time. A meeting must be shared with this CRM's team. */
export function WriteNote({ crm, row, busy, act }: { crm: Crm; row: string; busy: boolean; act: Act }) {
  const { config, fail } = useSession();
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const [kind, setKind] = useState<Kind>("note");
  const [text, setText] = useState("");
  const [when, setWhen] = useState(() => zonedInput(new Date().toISOString(), zone));
  const [meeting, setMeeting] = useState("");
  const [meetings, setMeetings] = useState<MeetingSummary[]>([]);
  const [problem, setProblem] = useState("");

  useEffect(() => {
    if (!config.meetings) return;
    api<MeetingListing>("GET", "/api/meetings").then(
      (listing) => setMeetings(listing.meetings.filter((item) => item.team_id === crm.team_id)),
      (failure: ApiError) => setProblem(fail(failure)),
    );
  }, [config.meetings, crm.team_id, fail]);

  async function save(event: React.FormEvent) {
    event.preventDefault();
    const at = fromZoned(when, zone);
    const body = kind === "meeting" ? { kind, meeting, when: at } : { kind, text: text.trim(), when: at };
    if (await act(() => crmApi.addEntry(crm.id, row, body), "Wrote it on the timeline.")) setText("");
  }

  return (
    <section aria-labelledby="write-note-title" className="panel max-w-2xl">
      <h2 id="write-note-title" className="text-base">
        Write a note
      </h2>
      {problem && <p role="alert" className="mt-2">{problem}</p>}
      <form aria-label="Write a note" className="mt-3 flex flex-col gap-3" onSubmit={save}>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="flex flex-col gap-1">
            Kind
            <select className="input" value={kind} onChange={(event) => setKind(event.target.value as Kind)}>
              <option value="note">Note</option>
              <option value="call">Call</option>
              {config.meetings && <option value="meeting">Meeting</option>}
            </select>
          </label>
          <label className="flex flex-col gap-1">
            When
            <input className="input" type="datetime-local" required value={when} onChange={(event) => setWhen(event.target.value)} />
          </label>
        </div>
        {kind === "meeting" ? (
          <label className="flex flex-col gap-1">
            Meeting shared with this team
            <select className="input" required value={meeting} onChange={(event) => setMeeting(event.target.value)}>
              <option value="">Pick a meeting</option>
              {meetings.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.title}
                </option>
              ))}
            </select>
            {meetings.length === 0 && <span className="text-sm text-muted">No meeting is shared with this team yet.</span>}
          </label>
        ) : (
          <label className="flex flex-col gap-1">
            What happened
            <textarea className="input min-h-24" required maxLength={20000} value={text} onChange={(event) => setText(event.target.value)} />
            <Talk />
          </label>
        )}
        <button className="button self-start" disabled={busy}>
          Write it on the timeline
        </button>
      </form>
    </section>
  );
}
