/** Our own error tracking: the shapes the owner's errors screens read. See docs/deploy/errors.md. */
export type ErrorStatus = "open" | "resolved" | "ignored";
export type ErrorProject = { id: string; name: string; dsn: string | null; created_at: string; revoked_at: string | null };
export type ErrorGroup = {
  id: string;
  title: string;
  kind: string;
  culprit: string;
  level: string;
  status: ErrorStatus;
  count: number;
  first_seen: string;
  last_seen: string;
  last_release: string | null;
};
export type ErrorFrame = { filename?: string; module?: string; function?: string; lineno?: number; in_app?: boolean };
export type ErrorEvent = {
  id: string;
  event_id: string;
  occurred_at: string;
  received_at: string;
  level: string;
  release: string | null;
  environment: string | null;
  message: string;
  data: {
    exception?: { type: string; value: string; frames: ErrorFrame[] } | null;
    frames?: ErrorFrame[];
    tags?: Record<string, string>;
  };
};
export type ErrorGroupPage = { groups: ErrorGroup[]; next: string | null };
export type ErrorGroupDetail = { group: ErrorGroup; events: ErrorEvent[] };

/** The words the screens show for each status. */
export const STATUS_WORDS: Record<ErrorStatus, string> = { open: "Open", resolved: "Resolved", ignored: "Ignored" };
