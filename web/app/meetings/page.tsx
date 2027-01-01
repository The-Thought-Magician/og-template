"use client";

import Link from "next/link";
import { notFound, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { Empty } from "@/components/empty";
import { Icon } from "@/components/icon";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { SidePanel } from "@/components/side-panel";
import { Talk } from "@/components/talk";
import { api, type ApiError, type MeetingListing } from "@/lib/api";
import { missingWords, notesWords } from "@/lib/meetings";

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
  // The New meeting panel is open while this is true. A meeting is started there, not on the page.
  const [making, setMaking] = useState(false);
  // A failed start is shown in the panel, which covers this page while it is open.
  const [startError, setStartError] = useState("");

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
    setStartError("");
    try {
      const made = await api<{ id: string }>("POST", "/api/meetings", { title: title.trim() });
      router.push(`/meetings/${made.id}`);
    } catch (failure) {
      setStartError(fail(failure));
      setBusy(false);
    }
  }

  const missing = listing ? missingWords(listing.missing) : "";
  return (
    <Page
      title="Meetings"
      wide
      actions={
        listing && (
          <button type="button" className="button" onClick={() => setMaking(true)}>
            <Icon name="plus" />
            New meeting
          </button>
        )
      }
    >
      <p className="text-muted">
        Record a meeting or upload its audio. The notes and the tasks come from what was said. Only you see a meeting until you share it with a team.
      </p>
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {/* While the panel is open it says this itself, so the page does not say it twice. */}
      {missing && !making && (
        <p role="alert" className="mt-4">
          {missing}
        </p>
      )}
      {!listing && !error && (
        <p role="status" className="mt-4">
          Loading
        </p>
      )}
      {listing && listing.meetings.length === 0 && (
        <div className="mt-4">
          <Empty icon="mic" title="No meetings yet." />
        </div>
      )}
      {listing && listing.meetings.length > 0 && (
        <ul className="list mt-4">
          {listing.meetings.map((meeting) => (
            <li key={meeting.id}>
              <Link href={`/meetings/${meeting.id}`} className="list-row items-start">
                <span className="min-w-0 flex-1">
                  <span className="block truncate font-medium">{meeting.title}</span>
                  <span className="block text-xs text-muted">
                    {new Date(meeting.started_at).toLocaleDateString()}
                    {meeting.state === "recording" ? ". Recording" : ". Stopped"}
                    {`. ${notesWords(meeting.notes_state)}.`}
                    {meeting.team_id ? " Shared with a team." : " Only you."}
                    {meeting.mine ? "" : " Shared with you."}
                  </span>
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
      <SidePanel title="New meeting" open={making} onClose={() => setMaking(false)}>
        <form onSubmit={make} className="flex flex-col gap-4" aria-label="New meeting">
          {missing && <p role="alert">{missing}</p>}
          {startError && <p role="alert">{startError}</p>}
          <label className="field">
            <span>Title</span>
            <input className="input" value={title} maxLength={200} onChange={(event) => setTitle(event.target.value)} required />
            <Talk />
          </label>
          <div>
            <button type="submit" className="button" disabled={busy || missing !== "" || title.trim() === ""}>
              Start a meeting
            </button>
          </div>
        </form>
      </SidePanel>
    </Page>
  );
}
