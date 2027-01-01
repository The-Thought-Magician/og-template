import type { Group } from "./table-filter";

export type Config = {
  app_name: string; insights: boolean; ai: boolean; boards: boolean; tables: boolean; meetings: boolean; talk: boolean; automations: boolean; teams: boolean; files: boolean; realtime: boolean; payments: boolean; invoices: boolean; portal: boolean; free_daily_limit: number; pro_daily_limit: number; pro_price: string | null; sign_in: { id: string; name: string }[];
  /** The chosen browser platform of each feature, their public settings, and where uploads and live updates go. */
  platforms: Record<string, string>; settings: Record<string, string>; connect_sites: string[];
  /** Whether automations may send email here. Absent or false: the page says email is off. */
  automation_email?: boolean };
/** What is left of a day's AI requests, for a team or for the person. */
export type AiLeft = { limit: number; left: number };
/** What Talk heard: the words said, and the tidy words (the same as the words when tidying did not run). */
export type Talked = { exact: string; tidy: string; note: string | null };
export type User = { id: string; email: string; name: string | null; email_confirmed: boolean; plan: "free" | "pro"; used_today: number; daily_limit: number; assistant: boolean };
export type Role = "owner" | "member" | "viewer";
export type TeamSummary = { id: string; name: string; role: Role; pro: boolean };
export type Person = { user_id: string; name: string | null; email: string; role: Role };
export type Invite = { id: string; email: string; role: Role; expires_at: string };
export type Team = TeamSummary & { limits: { people: number; boards: number } | null; people: Person[]; invites: Invite[]; ai_reads_rows: boolean };
export type BoardColour = "blue" | "green" | "yellow" | "orange" | "red" | "purple" | "pink" | "grey";
export type BoardSummary = { id: string; title: string; colour: BoardColour; archived: boolean };
export type CardSummary = { id: string; list_id: string; title: string; due_at: string | null; due_done: boolean; label_ids: string[]; people_ids: string[]; checklist: { done: number; total: number }; comment_count: number; file_count: number; has_description: boolean };
export type BoardList = { id: string; title: string };
export type Label = { id: string; name: string; colour: BoardColour };
export type Board = BoardSummary & { team_id: string; role: Role; template: boolean; shared: boolean; lists: BoardList[]; labels: Label[]; people: Person[]; cards: CardSummary[] };
export type CardLink = { id: string; name: string; url: string };
export type OurTemplate = { key: string; title: string; about: string };
export type TeamTemplate = { id: string; title: string; colour: BoardColour; archived: boolean };
export type Templates = { ours: OurTemplate[]; team: TeamTemplate[] };
export type TrelloImport = { board: BoardSummary; counts: { lists: number; cards: number; comments: number; links: number }; left_out: Record<string, number> };
export type RuleTrigger =
  | { kind: "created"; list_id: string }
  | { kind: "moved"; list_id: string }
  | { kind: "labelled"; label_id: string }
  | { kind: "checklists_done"; list_id: string | null };
export type RuleAction =
  | { kind: "move"; to_list_id: string }
  | { kind: "label"; with_label_id: string }
  | { kind: "unlabel"; with_label_id: string }
  | { kind: "assign"; user_id: string }
  | { kind: "tick" }
  | { kind: "done" }
  | { kind: "due_in"; days: number }
  | { kind: "archive" };
export type Rule = { id: string; trigger: RuleTrigger; action: RuleAction };
export type Checklist = { id: string; title: string; items: { id: string; text: string; done: boolean }[] };
/** A null name is a member without one: show the email from the board's people. */
export type Comment = { id: string; user_id: string | null; name: string | null; text: string; created_at: string };
export type CardEvent = { id: number; kind: "card_created" | "card_moved" | "card_renamed" | "description_changed" | "due_changed" | "due_done" | "due_not_done" | "card_archived" | "card_restored" | "label_added" | "label_removed" | "person_added" | "person_removed" | "checklist_added" | "comment_added" | "file_added" | "file_removed" | "rule"; user_id: string | null; by: string | null; person_id: string | null; person: string | null; name: string | null; created_at: string };
export type Card = CardSummary & { board_id: string; description: string; archived: boolean; checklists: Checklist[]; links: CardLink[]; comments: Comment[]; files: { id: string; name: string; size: number; type: string }[]; activity: CardEvent[] };
export type Archived = { kind: "list" | "card"; id: string; title: string; list_id: string | null; archived_at: string };
export type FoundCard = CardSummary & { board_id: string; board_title: string };
export type ShareLink = { link: string };
export type SharedUrl = { name: string; url: string };
export type SharedChecklist = { title: string; items: { text: string; done: boolean }[] };
export type SharedComment = { name: string; text: string; created_at: string };
export type SharedCard = { id: string; list_id: string; title: string; description: string; due_at: string | null; due_done: boolean; label_ids: string[]; people: string[]; checklists: SharedChecklist[]; comments: SharedComment[]; links: SharedUrl[]; files: number };
export type SharedBoard = { title: string; colour: BoardColour; lists: BoardList[]; labels: Label[]; cards: SharedCard[] };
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
export type BookSummary = { id: string; title: string; colour: BoardColour; archived: boolean };
export type TableKind = "text" | "long_text" | "number" | "checkbox" | "date" | "choice" | "choices" | "person" | "url" | "email" | "phone" | "rating" | "file" | "link" | "created_at" | "updated_at" | "created_by" | "formula" | "lookup" | "rollup";
export type TableColumn = { id: string; title: string; kind: TableKind; options: Record<string, unknown> };
export type BookTable = { id: string; title: string; rows: number; columns: TableColumn[]; views: TableView[] };
export type Book = BookSummary & { team_id: string; role: Role; people: Person[]; tables: BookTable[]; /** The example rows the AI made, for "Remove the samples". Absent: none are known. */ samples?: number };
export type OurBookTemplate = { key: string; title: string; about: string };
export type BookTemplates = { ours: OurBookTemplate[]; team: BookSummary[] };
export type TableRow = { id: string; cells: Record<string, unknown>; sample?: boolean };
export type ChangeOut = { done: string | null; left_out: string[]; plan: string | null; remove: string[] };
/** An answer to a question about a book. `table` is null when the book could not answer; `draft` is the filter and sort to open as a view. */
export type AskAnswer = { id: string; sentence: string; table: string | null; number: unknown; rows: TableRow[]; groups: TableSummary | null; by: string | null; split: string | null; labels: string[]; how: string[]; draft: { filter: unknown; sort: { column: string; dir: "asc" | "desc" }[] } };
export type AskTurn = { id: string; question: string; sentence: string; created_at: string };
export type DescribeEvent =
  | { event: 'title' | 'table' | 'form'; data: { id: string; title: string } }
  | { event: 'view'; data: { id: string; table: string; title: string; kind: string } }
  | { event: 'column'; data: { id: string; ids: string[]; table: string; title: string; kind: string } }
  | { event: 'rows'; data: { table: string; count: number; ids: string[] } }
  | { event: 'done'; data: { book: string; left_out: string[] } };
export type TableCursor = { sort: (string | null)[]; position: number; id: string };
export type TablePage = { rows: TableRow[]; total: number; next: TableCursor | null };
export type SummaryGroup = { key: unknown; split: unknown; values: unknown[]; count: number };
export type TableSummary = { groups: SummaryGroup[]; more: number; total: number };
export type FormulaResult = "text" | "number" | "checkbox" | "date" | "moment";
export type RollupCount = "count" | "filled" | "sum" | "average" | "min" | "max";
export type LookupCell = { values: string[]; total: number };
export type ViewKind = "grid" | "board" | "calendar" | "gallery" | "chart";
export type TableView = { id: string; title: string; kind: ViewKind; options: Record<string, unknown>; shared: string[] | null };
export type ViewLink = { link: string };
export type SharedColumn = { id: string; title: string; kind: TableKind; options: Record<string, unknown> };
export type SharedView = { title: string; kind: ViewKind; options: Record<string, unknown>; columns: SharedColumn[]; rows: TableRow[]; next: TableCursor | null; summary: TableSummary | null };
export type FormField = { column: string; label: string; help: string; required: boolean };
export type TableForm = { id: string; title: string; about: string; thanks: string; open: boolean; daily_limit: number; shared: boolean; fields: FormField[] };
export type FormLink = { link: string };
export type PublicFormField = { id: string; kind: TableKind; label: string; help: string; required: boolean; choices: { id: string; name: string }[] };
export type PublicForm = { title: string; about: string; fields: PublicFormField[] };
export type FormThanks = { thanks: string };
export type HistoryCell = { column_id: string; title: string; kind: string; old: unknown; new: unknown };
export type HistoryChange = { id: string; who: string; at: string; cells: HistoryCell[] };
export type SearchHit = { table_id: string; row_id: string; name: string; column_id: string; text: string };
export type ShownRow = { id: string; cells: Record<string, unknown>; comments: number };
export type TableExport = { view?: string | null; filter?: unknown; search?: string | null; sort?: { column: string; dir: "asc" | "desc" }[]; hidden?: string[]; zone?: string };
export type CsvLook = { columns: { title: string; kind: string; samples: string[] }[]; rows: number };
export type CsvInto = { into: "book"; title: string; colour: string } | { into: "table"; book: string; title: string } | { into: "existing"; table: string; columns: { from: string; to: string }[] };
export type CsvImported = { book_id: string; table_id: string; rows: number; left_out: Record<string, number> };

/** A CRM: a team's book with People, Companies and Deals. `roles` maps the role names to ids, and `chances` the stage choice ids to per cent. */
export type Crm = { id: string; book_id: string; team_id: string; title: string; currency: string; role: Role; roles: Record<string, string>; chances: Record<string, number>; stale_days: number };
export type CrmNamed = { id: string; name: string };
export type CrmEntryKind = "note" | "call" | "email" | "meeting" | "stage" | "joined";
export type CrmEntry = { id: string; kind: CrmEntryKind; text: string; days: number | null; at: string; by: string; row: CrmNamed; meeting: CrmNamed | null };
export type CrmTask = { id: string; text: string; day: string; done: boolean; row: CrmNamed | null; person: CrmNamed | null };
export type CrmToday = { late: CrmTask[]; today: CrmTask[]; next: CrmTask[] };
export type CrmStaleDeal = { id: string; name: string; days: number };
export type CrmStage = { id: string; stage: string; count: number; total: string; expected: string; stale: CrmStaleDeal[]; stale_count: number };
export type CrmPipeline = { stages: CrmStage[]; chances: Record<string, number>; stale_days: number };
export type CrmDuplicates = { groups: { why: string; rows: TableRow[] }[]; more: number };
export type CrmNumbers = { months: { month: string; won: number; lost: number; won_total: string; lost_total: string }[]; share_won: number | null; mean_days_to_win: number | null; by_person: { name: string; won: number; lost: number }[] };
export type CrmProposal = { people: { name: string; email?: string | null; phone?: string | null; company?: string | null }[]; company: { name: string; site?: string | null } | null; task: { text: string; day?: string | null } | null; stage: string | null };
export type CrmCellOut = { column_id: string; title: string; kind: string; meaning: string | null; value: unknown };
export type CrmLinked = CrmNamed & { table: "people" | "companies" | "deals" };
export type CrmRowPage = { id: string; table: "people" | "companies" | "deals"; name: string; cells: CrmCellOut[]; links: CrmLinked[]; tasks: CrmTask[] };
export type CrmImported = { imported: CsvImported; duplicates: CrmDuplicates };
export type CrmChange = { text?: string; when?: string };

/** Calls to the CRM routes. Raw-body routes (an .eml file, a CSV file) are not here. */
export const crmApi = {
  make: (team: string, title: string, currency: string) => api<Crm>("POST", `/api/teams/${team}/crm`, { title, currency }),
  list: (team: string) => api<Crm[]>("GET", `/api/teams/${team}/crm`),
  show: (crm: string) => api<Crm>("GET", `/api/crm/${crm}`),
  rowPage: (crm: string, row: string) => api<CrmRowPage>("GET", `/api/crm/${crm}/rows/${row}`),
  timeline: (crm: string, row: string) => api<CrmEntry[]>("GET", `/api/crm/${crm}/rows/${row}/timeline`),
  addEntry: (crm: string, row: string, body: { kind: "note" | "call" | "email" | "meeting"; text?: string; when?: string; meeting?: string }) => api<CrmEntry>("POST", `/api/crm/${crm}/rows/${row}/entries`, body),
  changeEntry: (crm: string, entry: string, body: CrmChange) => api<CrmEntry>("POST", `/api/crm/${crm}/entries/${entry}`, body),
  removeEntry: (crm: string, entry: string) => api<void>("DELETE", `/api/crm/${crm}/entries/${entry}`),
  briefing: (crm: string, row: string) => api<{ summary: string }>("POST", `/api/crm/${crm}/rows/${row}/briefing`),
  addTask: (crm: string, body: { text: string; day: string; row?: string | null; person?: string | null }) => api<CrmTask>("POST", `/api/crm/${crm}/tasks`, body),
  today: (crm: string, everyone = false) => api<CrmToday>("GET", `/api/crm/${crm}/tasks?everyone=${everyone}`),
  changeTask: (task: string, body: { text?: string; day?: string; done?: boolean; row?: string | null; person?: string | null }) => api<void>("POST", `/api/crm-tasks/${task}`, body),
  removeTask: (task: string) => api<void>("DELETE", `/api/crm-tasks/${task}`),
  pipeline: (crm: string) => api<CrmPipeline>("GET", `/api/crm/${crm}/pipeline`),
  setPipeline: (crm: string, body: { chances?: Record<string, number>; stale_days?: number }) => api<void>("POST", `/api/crm/${crm}/pipeline`, body),
  duplicates: (crm: string, table: "people" | "companies" = "people") => api<CrmDuplicates>("GET", `/api/crm/${crm}/duplicates?table=${table}`),
  merge: (crm: string, body: { keep: string; drop: string; take?: Record<string, "keep" | "drop"> }) => api<void>("POST", `/api/crm/${crm}/merge`, body),
  pasteEmail: (crm: string, body: { text: string; rows?: string[] }) => api<{ people: CrmNamed[] }>("POST", `/api/crm/${crm}/emails`, body),
  suggest: (crm: string, text: string) => api<CrmProposal>("POST", `/api/crm/${crm}/suggest`, { text }),
  numbers: (crm: string) => api<CrmNumbers>("GET", `/api/crm/${crm}/numbers`),
};

export type MeetingSummary = { id: string; title: string; mine: boolean; team_id: string | null; started_at: string; seconds: number; state: "recording" | "stopped"; notes_state: "none" | "writing" | "ready" | "failed" };
export type MeetingListing = { meetings: MeetingSummary[]; missing: string[] };
export type MeetingPartState = "uploading" | "uploaded" | "transcribing" | "done" | "failed";
export type MeetingPart = { number: number; state: MeetingPartState; text: string; problem: string | null; audio_until: string | null };
export type MeetingWho = { text: string; user: string | null } | null;
export type MeetingWhen = { text: string; day: string | null } | null;
export type MeetingTask = { id: string; text: string; who: MeetingWho; when: MeetingWhen; made: boolean; card_id: string | null };
export type Meeting = MeetingSummary & { problem: string | null; summary: string; decisions: string[]; tasks: MeetingTask[]; parts: MeetingPart[]; missing: string[] };
export type MeetingStarted = { url: string; headers: Record<string, string> };
export type AutomationTrigger = { kind: "row_made"; table_id: string } | { kind: "row_changed"; table_id: string; columns: string[] } | { kind: "row_matches"; table_id: string; filter: Group } | { kind: "date_arrives"; table_id: string; column: string; zone: string } | { kind: "form_answer"; table_id: string; form_id: string } | { kind: "every"; time: string; weekday: number | null; zone: string } | { kind: "card_made" } | { kind: "card_moved"; list_id: string | null };
export type AutomationStep = { kind: "change"; cells: Record<string, string> } | { kind: "make_row"; table_id: string; cells: Record<string, string> } | { kind: "make_card"; list_id: string; title: string } | { kind: "give"; user_id: string; column: string | null } | { kind: "notify"; user_id: string; text: string } | { kind: "email"; column: string | null; user_id: string | null; subject: string; text: string } | { kind: "web"; url: string; columns: string[] };
export type Automation = { id: string; title: string; book_id: string | null; board_id: string | null; turned_on: boolean; test: boolean; trigger: AutomationTrigger; conditions: Group | null; steps: AutomationStep[]; failures: number; created_at: string };
/** The secret is in this answer only, once: it signs the web address steps. */
export type MadeAutomation = Automation & { secret: string | null };
export type AutomationRun = { id: string; state: "queued" | "running" | "done" | "tested" | "failed" | "skipped"; depth: number; target_id: string | null; what: string; created_at: string };
export type AutomationNotice = { id: string; team_id: string | null; text: string; read_at: string | null; created_at: string };
/** Where a person is, sent to `POST /api/presence`. Only ids: never a value of a cell or card. */
export type PresencePlace = { kind: "book" | "board"; id: string; row?: string; column?: string; card?: string; editing?: boolean };
