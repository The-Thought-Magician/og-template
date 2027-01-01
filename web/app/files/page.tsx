"use client";

import { notFound } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { Ask } from "@/components/ask";
import { Empty } from "@/components/empty";
import { Icon } from "@/components/icon";
import { useLive } from "@/components/live";
import { Page } from "@/components/page";
import { useSession, useSignedIn } from "@/components/session";
import { Talk } from "@/components/talk";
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
  const [query, setQuery] = useState("");
  const [uploading, setUploading] = useState(false);
  // Counts the saved uploads. The row is shown again empty after each one, so that the chosen file is cleared.
  const [fresh, setFresh] = useState(0);
  // The upload's progress, or null when none runs. It lives here, so that the upload row can be shown again with it running.
  const [percent, setPercent] = useState<number | null>(null);
  const stop = useRef<AbortController>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const busy = percent !== null;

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
  // Leaving the page stops an upload that is still running.
  useEffect(() => () => stop.current?.abort(), []);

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

  // Sends one file, then reads the list again.
  async function send(chosen: File) {
    const controller = new AbortController();
    stop.current = controller;
    setPercent(0);
    setError("");
    setNews(`Uploading ${chosen.name}`);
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
      setNews(`Uploaded ${chosen.name}.`);
      setFresh((count) => count + 1);
    } catch (error) {
      if (controller.signal.aborted) setNews("Upload cancelled.");
      else {
        setNews("");
        setError(fail(error));
      }
    }
    setPercent(null);
    await load();
  }

  const wanted = query.trim().toLowerCase();
  const shown = listing?.files.filter((file) => file.name.toLowerCase().includes(wanted)) ?? [];

  return (
    <Page
      wide
      title="Files"
      actions={
        <button type="button" className="button" disabled={busy} aria-expanded={uploading || busy} onClick={() => setUploading((open) => !open)}>
          <Icon name="upload" />
          Upload a file
        </button>
      }
    >
      {(uploading || busy) && (
        <UploadRow key={fresh} percent={percent} onSend={send} onCancel={() => stop.current?.abort()} />
      )}
      {/* Always in the page, so that a screen reader announces each new message. */}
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
        <section className="mt-8">
          <div className="flex flex-wrap items-end justify-between gap-3">
            <div>
              <h2 ref={heading} tabIndex={-1}>
                Your files
              </h2>
              <p className="mt-1 text-xs text-muted">
                Up to {fileSize(listing.max_file_bytes)} each. {fileSize(listing.used_bytes)} of{" "}
                {fileSize(listing.max_total_bytes)} used.
              </p>
            </div>
            {listing.files.length > 0 && (
              <div className="relative w-full max-w-xs">
                <Icon name="search" className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted" />
                <input
                  type="search"
                  aria-label="Search files"
                  placeholder="Search files"
                  className="input pl-9"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                />
                <Talk />
              </div>
            )}
          </div>
          {listing.files.length === 0 && <Empty icon="folder" title="No files yet. Files you upload will be listed here." />}
          {listing.files.length > 0 && shown.length === 0 && <p className="mt-4 text-muted">No file has that name.</p>}
          {shown.length > 0 && (
            <ul className="list mt-4">
              {shown.map((file) => (
                <Row key={file.id} file={file} onDownload={() => download(file)} onDelete={() => remove(file)} />
              ))}
            </ul>
          )}
        </section>
      )}
    </Page>
  );
}

/** The upload, as a small row above the list. It stays open while a file is sent, because its button is off then. */
function UploadRow({
  percent,
  onSend,
  onCancel,
}: {
  /** The progress of the file being sent, or null when none is. */
  percent: number | null;
  onSend: (file: File) => Promise<void>;
  onCancel: () => void;
}) {
  const [file, setFile] = useState<File>();
  const busy = percent !== null;

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    await onSend(file!);
  }

  return (
    <form onSubmit={submit} className="panel mt-4 flex flex-wrap items-end gap-3">
      <label className="field min-w-0 flex-1">
        Choose a file
        <input
          type="file"
          className="input py-2"
          disabled={busy}
          onChange={(event) => setFile(event.target.files![0])}
        />
      </label>
      <button className="button" disabled={busy || !file}>
        Upload
      </button>
      {busy && (
        <button type="button" className="button-quiet" onClick={onCancel}>
          Cancel upload
        </button>
      )}
      {busy && (
        <div className="flex w-full items-center gap-3">
          <progress aria-label="Upload progress" className="h-2 min-w-0 flex-1 accent-accent" max={100} value={percent} />
          <span className="text-xs text-muted">{percent}%</span>
        </div>
      )}
    </form>
  );
}

function Row({ file, onDownload, onDelete }: { file: StoredFile; onDownload: () => void; onDelete: () => Promise<void> }) {
  return (
    <li className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 px-3 py-2">
      <div className="min-w-0">
        <p className="truncate font-medium">{file.name}</p>
        <p className="text-xs text-muted">
          {fileSize(file.size)}, <Time at={file.created_at} />
        </p>
      </div>
      <div className="flex shrink-0 flex-wrap items-center gap-2">
        <button type="button" className="button-quiet" aria-label={`Download ${file.name}`} onClick={onDownload}>
          Download
        </button>
        <Ask
          label="Delete"
          name={`Delete ${file.name}`}
          question={`Delete ${file.name}? This cannot be undone.`}
          yes="Yes, delete"
          no="Keep it"
          disabled={false}
          onYes={onDelete}
        />
      </div>
    </li>
  );
}
