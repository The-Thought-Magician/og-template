"use client";

import Link from "next/link";
import { notFound, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { api, type ApiError, type MeetingListing } from "@/lib/api";
import { missingWords, notesWords } from "@/lib/meetings";
import { Talk } from "@/components/talk";

export default function Meetings() {
  const user = useSignedIn();
  if (!useSession().config.meetings) notFound();
  return user && <Overview />;
}

function Overview() {
  const { fail } = useSession();
  const router = useRouter();
  const [listing, setListing] = useState<MeetingListing | null>(null);
  const [error, setError] = useState("");
  const [title, setTitle] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(
    () => api<MeetingListing>("GET", "/api/meetings").then(setListing, (failure: ApiError) => setError(fail(failure))),
    [fail],
  );

  useEffect(() => {
    void load();
  }, [load]);

  async function make(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const made = await api<{ id: string }>("POST", "/api/meetings", { title: title.trim() });
      router.push(`/meetings/${made.id}`);
    } catch (failure) {
      setError(fail(failure));
      setBusy(false);
    }
  }

  const missing = listing ? missingWords(listing.missing) : "";
  return (
    <Page title="Meetings">
      <p className="mt-2">
        Record a meeting or upload its audio. The notes and the tasks come from what was said. Only you see a meeting until you share it with a team.
      </p>
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {missing && (
        <p role="alert" className="mt-4">
          {missing}
        </p>
      )}
      {!listing && !error && (
        <p role="status" className="mt-6">
          Loading
        </p>
      )}
      {listing && (
        <form onSubmit={make} className="mt-6 flex flex-wrap items-end gap-3" aria-label="New meeting">
          <label className="flex flex-col gap-1">
            <span>Title</span>
            <input
              className="input"
              value={title}
              maxLength={200}
              onChange={(event) => setTitle(event.target.value)}
              required
            />
            <Talk />
          </label>
          <button type="submit" className="button" disabled={busy || missing !== "" || title.trim() === ""}>
            Start a meeting
          </button>
        </form>
      )}
      {listing && listing.meetings.length === 0 && <p className="mt-8">No meetings yet.</p>}
      {listing && listing.meetings.length > 0 && (
        <ul className="mt-8 divide-y divide-border">
          {listing.meetings.map((meeting) => (
            <li key={meeting.id} className="flex flex-col gap-1 py-3">
              <Link href={`/meetings/${meeting.id}`} className="link">
                {meeting.title}
              </Link>
              <span>
                {new Date(meeting.started_at).toLocaleDateString()}
                {meeting.state === "recording" ? ". Recording" : ". Stopped"}
                {`. ${notesWords(meeting.notes_state)}.`}
                {meeting.team_id ? " Shared with a team." : " Only you."}
                {meeting.mine ? "" : " Shared with you."}
              </span>
            </li>
          ))}
        </ul>
      )}
    </Page>
  );
}
