export type Config = {
  app_name: string; insights: boolean; boards: boolean; teams: boolean; files: boolean; realtime: boolean; payments: boolean; invoices: boolean; portal: boolean; free_daily_limit: number; pro_daily_limit: number; pro_price: string | null; sign_in: { id: string; name: string }[];
  /** The chosen browser platform of each feature, their public settings, and where uploads and live updates go. */
  platforms: Record<string, string>; settings: Record<string, string>; connect_sites: string[] };
export type User = { id: string; email: string; name: string | null; email_confirmed: boolean; plan: "free" | "pro"; used_today: number; daily_limit: number; assistant: boolean };
export type Role = "owner" | "member" | "viewer";
export type TeamSummary = { id: string; name: string; role: Role; pro: boolean };
export type Person = { user_id: string; name: string | null; email: string; role: Role };
export type Invite = { id: string; email: string; role: Role; expires_at: string };
export type Team = TeamSummary & { limits: { people: number; boards: number } | null; people: Person[]; invites: Invite[] };
export type StoredFile = { id: string; name: string; size: number; type: string; created_at: string };
export type Files = { files: StoredFile[]; used_bytes: number; max_total_bytes: number; max_file_bytes: number };
export type Started = { file: StoredFile; upload: { url: string; headers: Record<string, string> } };
export type Invoice = { id: string; amount: number; currency: string; status: "open" | "paid" | "void"; created_at: string; url: string | null };
export type Field = { name: string; label: string; placeholder: string };
export type Source = { id: string; name: string; description: string; fields: Field[]; suggestions: string[]; notice: string | null };
export type Fact = { key: string; label: string; value: string | number; unit: string | null };
export type Highlight = { label: string; value: string; evidence: string[] };
export type Snapshot = { title: string; source_name: string; source_url: string; fetched_at: string; facts: Fact[]; highlights: Highlight[] };
export type Finding = { title: string; detail: string; evidence: string[] };
export type Report = { summary: string; findings: Finding[] };
export type Message = { id: string; role: "user" | "assistant"; content: string; created_at: string };
export type InsightSummary = { id: string; source: string; title: string; created_at: string };
export type Insight = InsightSummary & {
  snapshot: Snapshot;
  report: Report;
  suggestions: string[];
  notice: string | null;
  messages: Message[];
};

type Method = "GET" | "POST" | "DELETE";

export const UNREADABLE = "The server sent an answer the app could not read. Try again.";

export class ApiError extends Error {
  constructor(
    public status: number,
    detail: string,
  ) {
    super(detail);
  }
}

export async function request(method: Method, path: string, body?: object, signal?: AbortSignal) {
  let response: Response;
  // A recording is sent as it is, with its own type.
  const file = body instanceof Blob ? body : null;
  try {
    response = await fetch(path, {
      method,
      body: file ?? (body && JSON.stringify(body)),
      headers: body && { "content-type": file ? file.type : "application/json" },
      signal,
    });
  } catch {
    throw new ApiError(0, "Could not reach the server. Check your connection and try again.");
  }
  if (response.ok) return response;
  const error = await response.json().catch(() => null);
  throw new ApiError(response.status, typeof error?.detail === "string" ? error.detail : UNREADABLE);
}

export async function api<T>(method: Method, path: string, body?: object): Promise<T> {
  const response = await request(method, path, body);
  if (response.status === 204) return undefined as T;
  try {
    return await response.json();
  } catch {
    throw new ApiError(response.status, UNREADABLE);
  }
}

export type Said = { id: string; role: "user" | "assistant"; text: string };
export type Approval = { id: string; preview: string; expires_at: string };
export type Activity = { id: string; tool: string; status: string; preview: string; result: string; created_at: string; can_undo: boolean };
export type Reminder = { id: string; text: string; ask_ai: boolean; due_at: string; repeat: string };
export type CalendarEvent = { id: string; title: string; starts_at: string; ends_at: string | null; details: string };
export type Note = { id: string; kind: "memory" | "note" | "draft"; content: string; from_others: boolean };
export type Notice = { id: string; text: string; created_at: string; delivery: "waiting" | "sent" | "unconfirmed" };
export type Overview = {
  stopped: boolean;
  voice_seconds: number | null;
  telegram: { configured: boolean; linked: boolean };
  budget: { spent_usd: number; limit_usd: number; timezone: string };
  messages: Said[];
  approvals: Approval[];
  activity: Activity[];
  reminders: Reminder[];
  events: CalendarEvent[];
  notes: Note[];
  notices: Notice[];
};
