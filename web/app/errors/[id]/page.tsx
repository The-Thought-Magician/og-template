"use client";

import Link from "next/link";
import { notFound, useParams, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { Page } from "@/components/page";
import { useSession } from "@/components/session";
import { Time } from "@/components/time";
import { api, type ApiError } from "@/lib/api";
import { type ErrorEvent, type ErrorGroup, type ErrorGroupDetail, type ErrorStatus, STATUS_WORDS } from "@/lib/errors";

const STATUSES: ErrorStatus[] = ["open", "resolved", "ignored"];

export default function ErrorGroupPage() {
  const { id } = useParams<{ id: string }>();
  return <Detail key={id} id={id} />;
}

function Detail({ id }: { id: string }) {
  const { fail } = useSession();
  const router = useRouter();
  const [detail, setDetail] = useState<ErrorGroupDetail | null>(null);
  const [error, setError] = useState("");
  const [missing, setMissing] = useState(false);

  useEffect(() => {
    api<ErrorGroupDetail>("GET", `/api/errors/groups/${id}`).then(setDetail, (error: ApiError) => {
      if (error.status === 404) setMissing(true);
      else setError(fail(error));
    });
  }, [fail, id]);

  if (missing) notFound();

  // The buttons exist only once the group is shown, so the group comes in from there.
  async function change(current: ErrorGroupDetail, status: ErrorStatus) {
    try {
      const group = await api<ErrorGroup>("PATCH", `/api/errors/groups/${id}`, { status });
      setDetail({ ...current, group });
    } catch (failed) {
      setError(fail(failed));
    }
  }

  async function remove() {
    if (!window.confirm("Delete this error and its events?")) return;
    try {
      await api<void>("DELETE", `/api/errors/groups/${id}`);
      router.push("/errors");
    } catch (failed) {
      setError(fail(failed));
    }
  }

  return (
    <Page title={detail?.group.title ?? "Error"} wide>
      <p className="mt-2 text-sm">
        <Link href="/errors" className="link">
          Back to errors
        </Link>
      </p>
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      {!detail && !error && (
        <p role="status" className="mt-4">
          Loading
        </p>
      )}
      {detail && (
        <div className="mt-4 grid gap-5">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            {STATUSES.map((status) => (
              <button
                key={status}
                type="button"
                aria-pressed={detail.group.status === status}
                className={detail.group.status === status ? "button" : "button-quiet"}
                onClick={() => void change(detail, status)}
              >
                {STATUS_WORDS[status]}
              </button>
            ))}
            <button type="button" className="button-quiet" onClick={() => void remove()}>
              Delete
            </button>
          </div>
          <p className="text-sm text-muted">
            {detail.group.kind} · {detail.group.level} · {detail.group.count} {detail.group.count === 1 ? "event" : "events"} · first <Time at={detail.group.first_seen} /> · last{" "}
            <Time at={detail.group.last_seen} />
            {detail.group.last_release ? ` · release ${detail.group.last_release}` : ""}
          </p>
          {detail.group.culprit && <p className="break-all text-sm">Where: {detail.group.culprit}</p>}
          <section className="grid gap-4">
            <h2 className="text-base">Recent events</h2>
            {detail.events.map((event) => (
              <EventBox key={event.id} event={event} />
            ))}
          </section>
        </div>
      )}
    </Page>
  );
}

function EventBox({ event }: { event: ErrorEvent }) {
  const exception = event.data.exception;
  const frames = exception ? exception.frames : (event.data.frames ?? []);
  const tags = Object.entries(event.data.tags ?? {});
  return (
    <article className="panel grid gap-2 text-sm">
      <p className="text-muted">
        <Time at={event.received_at} /> · {event.level}
        {event.environment ? ` · ${event.environment}` : ""}
      </p>
      {exception && (
        <p className="break-words">
          {exception.type}: {exception.value}
        </p>
      )}
      {!exception && event.message && <p className="break-words">{event.message}</p>}
      {frames.length > 0 && (
        <ol className="grid gap-1 font-mono text-xs">
          {frames.map((frame, index) => (
            <li key={index} className={frame.in_app ? "break-all" : "break-all text-muted"}>
              {frame.filename ?? frame.module ?? "?"}
              {frame.lineno ? `:${frame.lineno}` : ""} {frame.function ?? ""}
            </li>
          ))}
        </ol>
      )}
      {tags.length > 0 && (
        <p className="break-words text-muted">
          {tags.map(([name, value]) => `${name}=${value}`).join(" · ")}
        </p>
      )}
    </article>
  );
}
