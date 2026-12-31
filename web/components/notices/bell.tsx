"use client";

import { useCallback, useEffect, useId, useState } from "react";
import { useSession } from "@/components/session";
import { Time } from "@/components/time";
import { api, type AutomationNotice } from "@/lib/api";

/** The notices of automations, behind a button in the header. The button says how many are unread. */
export function Bell() {
  const { fail } = useSession();
  const id = useId();
  const [open, setOpen] = useState(false);
  const [notices, setNotices] = useState<AutomationNotice[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState("");
  const unread = notices.filter((notice) => notice.read_at === null).length;

  const load = useCallback(
    () =>
      api<AutomationNotice[]>("GET", "/api/notices").then(
        (found) => {
          setNotices(found);
          setLoaded(true);
          setError("");
        },
        (failure) => setError(fail(failure)),
      ),
    [fail],
  );

  useEffect(() => {
    void load();
  }, [load]);

  function toggle() {
    setOpen(!open);
    if (!open) void load();
  }

  async function read(notice: AutomationNotice) {
    try {
      await api("POST", `/api/notices/${notice.id}/read`);
      await load();
    } catch (failure) {
      setError(fail(failure));
    }
  }

  return (
    <div className="relative">
      <button
        type="button"
        className="inline-flex min-h-11 items-center underline-offset-4 hover:text-foreground hover:underline"
        aria-expanded={open}
        aria-controls={`${id}-panel`}
        onClick={toggle}
      >
        {unread > 0 ? `Notices (${unread} unread)` : "Notices"}
      </button>
      {open && (
        <section
          id={`${id}-panel`}
          aria-label="Notices"
          className="panel absolute right-0 z-20 mt-2 w-80 max-w-[90vw]"
          onKeyDown={(event) => {
            if (event.key === "Escape") setOpen(false);
          }}
        >
          {error && <p role="alert">{error}</p>}
          {!loaded && !error && <p role="status">Loading</p>}
          {loaded && notices.length === 0 && <p className="text-muted">No notices.</p>}
          <ul className="flex flex-col gap-3">
            {notices.map((notice) => (
              <li key={notice.id} className="flex flex-col gap-1 border-b border-border pb-3">
                <p>{notice.text}</p>
                <p className="text-sm text-muted">
                  {notice.read_at === null ? "Unread" : "Read"} · <Time at={notice.created_at} />
                </p>
                {notice.read_at === null && (
                  <button type="button" className="button-quiet self-start" onClick={() => read(notice)}>
                    Mark as read
                  </button>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
