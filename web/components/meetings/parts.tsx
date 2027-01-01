"use client";

import { useState } from "react";
import { useSession } from "@/components/session";
import { api, type MeetingPart } from "@/lib/api";
import { audioWords, partWords } from "@/lib/meetings";
import { Talk } from "@/components/talk";

/** The parts in order. The owner may try a failed part again and correct the text of a heard one. */
export function Parts({
  meetingId,
  parts,
  mine,
  reload,
}: {
  meetingId: string;
  parts: MeetingPart[];
  mine: boolean;
  reload: () => Promise<void>;
}) {
  if (parts.length === 0) return <p>No audio has arrived yet.</p>;
  return (
    <ol className="list">
      {parts.map((part) => (
        <PartRow key={part.number} meetingId={meetingId} part={part} mine={mine} reload={reload} />
      ))}
    </ol>
  );
}

function PartRow({ meetingId, part, mine, reload }: { meetingId: string; part: MeetingPart; mine: boolean; reload: () => Promise<void> }) {
  const { fail } = useSession();
  const [text, setText] = useState(part.text);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const base = `/api/meetings/${meetingId}/parts/${part.number}`;

  async function act(change: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    try {
      await change();
      await reload();
    } catch (failure) {
      setError(fail(failure));
    }
    setBusy(false);
  }

  return (
    <li className="flex flex-col gap-2 p-3">
      <h3 className="text-base">{`Part ${part.number}: ${partWords(part.state)}`}</h3>
      <p className="text-xs text-muted">{audioWords(part.audio_until)}</p>
      {part.problem && <p role="alert">{part.problem}</p>}
      {mine && (part.state === "failed" || part.state === "transcribing") && (
        <div>
          <button type="button" className="button-quiet" disabled={busy} onClick={() => void act(() => api("POST", `${base}/retry`))}>
            {`Try part ${part.number} again`}
          </button>
        </div>
      )}
      {part.state === "done" &&
        (mine ? (
          <form
            className="flex flex-col gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              void act(() => api("POST", `${base}/text`, { text }));
            }}
          >
            <label className="field">
              <span>{`Text of part ${part.number}`}</span>
              <textarea className="input" rows={4} value={text} onChange={(event) => setText(event.target.value)} />
              <Talk />
            </label>
            <div>
              <button type="submit" className="button-quiet" disabled={busy || text === part.text}>
                Save the text
              </button>
            </div>
          </form>
        ) : (
          <p>{part.text}</p>
        ))}
      {error && <p role="alert">{error}</p>}
    </li>
  );
}
