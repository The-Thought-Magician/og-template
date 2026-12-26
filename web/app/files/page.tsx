"use client";

import { notFound } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { useLive } from "@/components/live";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { Time } from "@/components/time";
import { api, request, type Files as Listing, type Started, type StoredFile } from "@/lib/api";
import { fileSize, put } from "@/lib/files";

export default function Files() {
  const user = useSignedIn();
  if (!useSession().config.files) notFound();
  return user && <Overview />;
}

function Overview() {
  const { fail } = useSession();
  const [listing, setListing] = useState<Listing | null>(null);
  const [error, setError] = useState("");
  const [news, setNews] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);

  const load = useCallback(
    () =>
      api<Listing>("GET", "/api/files").then(setListing, (error) => {
        setError(fail(error));
      }),
    [fail],
  );

  useEffect(() => {
    load();
  }, [load]);
  useLive("files", load);

  async function remove(file: StoredFile) {
    setError("");
    try {
      await request("DELETE", `/api/files/${file.id}`);
      setNews(`Deleted ${file.name}.`);
      // The row with the focused button is about to go.
      heading.current?.focus();
    } catch (error) {
      setError(fail(error));
    }
    await load();
  }

  async function download(file: StoredFile) {
    setError("");
    try {
      const link = document.createElement("a");
      link.href = (await api<{ url: string }>("GET", `/api/files/${file.id}/download`)).url;
      link.click();
    } catch (error) {
      setError(fail(error));
    }
  }

  return (
    <Page title="Files">
      <UploadForm
        onStart={() => setError("")}
        onNews={setNews}
        onError={(error) => setError(fail(error))}
        onDone={load}
      />
      <p role="status" className="mt-4">
        {news}
      </p>
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {!listing && !error && <p className="mt-6">Loading</p>}
      {listing && (
        <section className="mt-10">
          <h2 ref={heading} tabIndex={-1}>
            Your files
          </h2>
          <p className="mt-1 text-sm text-muted">
            Up to {fileSize(listing.max_file_bytes)} each. {fileSize(listing.used_bytes)} of{" "}
            {fileSize(listing.max_total_bytes)} used.
          </p>
          {listing.files.length === 0 && <p className="mt-2">No files yet. Files you upload will be listed here.</p>}
          <ul className="mt-2 divide-y divide-border">
            {listing.files.map((file) => (
              <Row key={file.id} file={file} onDownload={() => download(file)} onDelete={() => remove(file)} />
            ))}
          </ul>
        </section>
      )}
    </Page>
  );
}

function UploadForm({
  onStart,
  onNews,
  onError,
  onDone,
}: {
  onStart: () => void;
  onNews: (news: string) => void;
  onError: (error: unknown) => void;
  onDone: () => Promise<void>;
}) {
  const [file, setFile] = useState<File>();
  const [percent, setPercent] = useState<number | null>(null);
  const stop = useRef<AbortController>(null);
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => () => stop.current?.abort(), []);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    const chosen = file!;
    const controller = new AbortController();
    stop.current = controller;
    setPercent(0);
    onStart();
    onNews(`Uploading ${chosen.name}`);
    try {
      const started = await api<Started>("POST", "/api/files", {
        name: chosen.name,
        size: chosen.size,
        type: chosen.type,
      });
      await put(started.upload, chosen, setPercent, controller.signal).catch(async (error) => {
        // Frees the space now. If this fails too, the server removes it within a day.
        await request("DELETE", `/api/files/${started.file.id}`).catch(() => {});
        throw error;
      });
      await api("POST", `/api/files/${started.file.id}/finish`);
      onNews(`Uploaded ${chosen.name}.`);
      setFile(undefined);
      input.current!.value = "";
    } catch (error) {
      if (controller.signal.aborted) onNews("Upload cancelled.");
      else {
        onNews("");
        onError(error);
      }
    }
    setPercent(null);
    await onDone();
  }

  const busy = percent !== null;
  return (
    <form onSubmit={submit} className="panel mt-6 flex flex-col gap-4">
      <label className="flex flex-col gap-1">
        Choose a file
        <input
          ref={input}
          type="file"
          className="input py-2"
          disabled={busy}
          onChange={(event) => setFile(event.target.files![0])}
        />
      </label>
      <div className="flex flex-wrap gap-3">
        <button className="button" disabled={busy || !file}>
          Upload
        </button>
        {busy && (
          <button type="button" className="button-quiet" onClick={() => stop.current?.abort()}>
            Cancel upload
          </button>
        )}
      </div>
      {busy && (
        <div className="flex items-center gap-3">
          <progress aria-label="Upload progress" className="h-2 min-w-0 flex-1 accent-accent" max={100} value={percent} />
          <span className="text-sm text-muted">{percent}%</span>
        </div>
      )}
    </form>
  );
}

function Row({ file, onDownload, onDelete }: { file: StoredFile; onDownload: () => void; onDelete: () => Promise<void> }) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const asked = useRef(false);
  const question = `question-${file.id}`;

  return (
    <li className="flex flex-col gap-3 py-4 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
      <div className="min-w-0">
        <p className="font-medium">{file.name}</p>
        <p className="text-sm text-muted">
          {fileSize(file.size)}, <Time at={file.created_at} />
        </p>
      </div>
      {asking ? (
        <div role="group" aria-labelledby={question} className="flex flex-col gap-2 sm:items-end">
          <p id={question}>Delete {file.name}? This cannot be undone.</p>
          <div className="flex flex-wrap gap-3">
            <button
              className="button"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                await onDelete();
                setBusy(false);
                setAsking(false);
              }}
            >
              Yes, delete
            </button>
            <button className="button-quiet" autoFocus disabled={busy} onClick={() => setAsking(false)}>
              Keep it
            </button>
          </div>
        </div>
      ) : (
        <div className="flex shrink-0 flex-wrap gap-3">
          <button className="button-quiet" aria-label={`Download ${file.name}`} onClick={onDownload}>
            Download
          </button>
          <button
            className="button-quiet"
            aria-label={`Delete ${file.name}`}
            // Focus comes back here after the question.
            ref={(button) => {
              if (button && asked.current) {
                button.focus();
                asked.current = false;
              }
            }}
            onClick={() => {
              asked.current = true;
              setAsking(true);
            }}
          >
            Delete
          </button>
        </div>
      )}
    </li>
  );
}
