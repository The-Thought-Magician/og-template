"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Empty } from "@/components/empty";
import { Icon } from "@/components/icon";
import { Page } from "@/components/page";
import { useSession } from "@/components/session";
import { Talk } from "@/components/talk";
import { Time } from "@/components/time";
import { api, type ApiError } from "@/lib/api";
import { type ErrorGroup, type ErrorGroupPage, type ErrorProject, type ErrorStatus, STATUS_WORDS } from "@/lib/errors";

const STATUSES: ErrorStatus[] = ["open", "resolved", "ignored"];

export default function Errors() {
  const { fail } = useSession();
  const [projects, setProjects] = useState<ErrorProject[] | null>(null);
  const [error, setError] = useState("");
  const [picked, setPicked] = useState("");
  const [name, setName] = useState("");

  useEffect(() => {
    api<ErrorProject[]>("GET", "/api/errors/projects").then(
      (list) => setProjects(list),
      (error: ApiError) => setError(error.status === 404 ? "This page is not here." : fail(error)),
    );
  }, [fail]);

  const project = projects?.find((item) => item.id === picked) ?? projects?.find((item) => !item.revoked_at);

  async function make(list: ErrorProject[]) {
    const made = await api<ErrorProject>("POST", "/api/errors/projects", { name: name.trim() }).catch((error) => {
      setError(fail(error));
      return null;
    });
    if (made) {
      setProjects([...list, made]);
      setPicked(made.id);
      setName("");
    }
  }

  return (
    <Page title="Errors" wide>
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {!projects && !error && (
        <p role="status" className="mt-4">
          Loading
        </p>
      )}
      {projects && (
        <div className="mt-4 grid gap-6">
          <section className="grid gap-3">
            <h2 className="text-base">Projects</h2>
            {projects.length === 0 && <Empty icon="plus" title="No project yet. Make one for each app that sends errors." />}
            <ul className="list">
              {projects.map((item) => (
                <li key={item.id} className="grid gap-1 px-3 py-2 text-sm">
                  <span className="flex flex-wrap items-center gap-2">
                    <button type="button" className="font-medium" onClick={() => setPicked(item.id)}>
                      {item.name}
                    </button>
                    {item.revoked_at && <span className="badge">Revoked</span>}
                  </span>
                  {item.dsn ? (
                    <p className="break-all text-muted">DSN: {item.dsn}</p>
                  ) : (
                    <p className="text-muted">Set ERRORS_PUBLIC_URL to get this project&apos;s DSN.</p>
                  )}
                </li>
              ))}
            </ul>
            <form
              className="flex flex-wrap items-end gap-2"
              onSubmit={(event) => {
                event.preventDefault();
                if (name.trim()) void make(projects);
              }}
            >
              <label className="field">
                Project name
                <input className="input" value={name} maxLength={120} onChange={(event) => setName(event.target.value)} />
                <Talk />
              </label>
              <button type="submit" className="button">
                <Icon name="plus" />
                New project
              </button>
            </form>
          </section>
          {project && <Groups key={project.id} project={project} />}
        </div>
      )}
    </Page>
  );
}

function Groups({ project }: { project: ErrorProject }) {
  const { fail } = useSession();
  const [status, setStatus] = useState<ErrorStatus>("open");
  const [page, setPage] = useState<ErrorGroupPage | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const before = page?.next;

  useEffect(() => {
    // A reply for a status the owner has already left is dropped.
    let live = true;
    api<ErrorGroupPage>("GET", `/api/errors/projects/${project.id}/groups?status=${status}`).then(
      (found) => {
        if (live) setPage(found);
      },
      (failed: ApiError) => {
        if (live) setError(fail(failed));
      },
    );
    return () => {
      live = false;
    };
  }, [fail, project.id, status]);

  function show(next: ErrorStatus) {
    if (next === status) return;
    setPage(null);
    setError("");
    setStatus(next);
  }

  // `before` is the time the server gave for the next page; the page shown is the one it adds to.
  async function more(shown: ErrorGroupPage, cursor: string) {
    setBusy(true);
    try {
      const next = await api<ErrorGroupPage>(
        "GET",
        `/api/errors/projects/${project.id}/groups?status=${status}&before=${encodeURIComponent(cursor)}`,
      );
      setPage({ groups: [...shown.groups, ...next.groups], next: next.next });
    } catch (failed) {
      setError(fail(failed));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="grid gap-3">
      <h2 className="text-base">{project.name}</h2>
      <div role="tablist" className="flex gap-2">
        {STATUSES.map((item) => (
          <button
            key={item}
            type="button"
            role="tab"
            aria-selected={status === item}
            className={status === item ? "button" : "button-quiet"}
            onClick={() => show(item)}
          >
            {STATUS_WORDS[item]}
          </button>
        ))}
      </div>
      {error && <p role="alert">{error}</p>}
      {!page && !error && <p role="status">Loading</p>}
      {page && page.groups.length === 0 && <Empty icon="check" title={`No ${STATUS_WORDS[status].toLowerCase()} errors.`} />}
      {page && page.groups.length > 0 && (
        <ul className="list">
          {page.groups.map((group) => (
            <GroupRow key={group.id} group={group} />
          ))}
        </ul>
      )}
      {page && before && (
        <button type="button" className="button-quiet justify-self-start" disabled={busy} onClick={() => void more(page, before)}>
          Show more
        </button>
      )}
    </section>
  );
}

function GroupRow({ group }: { group: ErrorGroup }) {
  return (
    <li>
      <Link href={`/errors/${group.id}`} className="list-row">
        <span className="min-w-0 flex-1">
          <span className="block font-medium break-words">{group.title}</span>
          <span className="block text-xs text-muted">
            {group.level} · {group.count} {group.count === 1 ? "event" : "events"} · last <Time at={group.last_seen} />
            {group.last_release ? ` · ${group.last_release}` : ""}
          </span>
        </span>
      </Link>
    </li>
  );
}
