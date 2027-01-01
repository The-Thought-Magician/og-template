"use client";

import { useCallback, useEffect, useState } from "react";
import { Icon } from "@/components/icon";
import { useSession } from "@/components/session";
import { SidePanel } from "@/components/side-panel";
import { Time } from "@/components/time";
import { api, type AutomationNotice } from "@/lib/api";

/**
 * The notices of automations. The button shows how many are unread, and the list opens in a side panel.
 * `className` lets a menu set the button's width.
 */
export function Bell({ className = "" }: { className?: string }) {
  const { fail } = useSession();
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

  function show() {
    setOpen(true);
    void load();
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
    <>
      <button
        type="button"
        aria-haspopup="dialog"
        onClick={show}
        className={`inline-flex min-h-9 items-center gap-2 rounded-md px-2 text-sm transition-colors duration-150 hover:bg-border/40 motion-reduce:transition-none pointer-coarse:min-h-11 ${className}`}
      >
        <Icon name="bell" className="size-4 shrink-0 text-muted" />
        <span>Notices</span>
        {/* The space keeps the words apart for a screen reader: "Notices 1 unread". */}
        {" "}
        {unread > 0 && (
          <span className="ml-auto text-xs tabular-nums text-muted">
            {unread}
            <span className="sr-only"> unread</span>
          </span>
        )}
      </button>
      <SidePanel title="Notices" open={open} onClose={() => setOpen(false)}>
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
      </SidePanel>
    </>
  );
}
