import { api } from "./api";

/** The eight groups of the store, in the order the screens show them. The keys are the server's. */
export const GROUPS = [
  { key: "customers_support", label: "Customers and support" },
  { key: "billing_accounts", label: "Billing and accounts" },
  { key: "shops_websites", label: "Shops and websites" },
  { key: "marketing_analytics", label: "Marketing and analytics" },
  { key: "automation_ai", label: "Automation and AI" },
  { key: "files_forms_signing", label: "Files, forms and signing" },
  { key: "chat_meetings", label: "Chat and meetings" },
  { key: "projects_docs_tables", label: "Projects, docs and tables" },
] as const;

/** One app in the catalogue. `why` is one plain sentence when the app cannot be installed yet, and null when it can. */
export type StoreApp = {
  slug: string;
  name: string;
  group: string;
  licences: string[];
  source: string;
  what: string;
  installable: boolean;
  why: string | null;
};
export type CataloguePage = { apps: StoreApp[]; next: string | null };

export type InstallStatus = "installing" | "running" | "stopped" | "updating" | "removing" | "failed" | "removed";
/** An address the owner opens, on this machine only. `label` is the words the screen shows for it. */
export type Address = { label: string; url: string };
/** One install on this machine. `ports` maps each service to its port on 127.0.0.1. */
export type Install = {
  id: string;
  slug: string;
  name: string;
  status: InstallStatus;
  services: string[];
  volumes: string[];
  images: string[];
  ports: Record<string, number>;
  addresses: Address[];
  last_error: string | null;
  created_at: string;
  updated_at: string;
};
/** The answer to an install: the row, and one plain sentence for the first login (null when there is none). */
export type InstallAnswer = Install & { first_login: string | null };
export type InstallPage = { apps: Install[] };
/** The secrets made at install, by name. They are shown on request only, and never kept on the screen. */
export type Secrets = { secrets: Record<string, string> };

export const STATUS_WORDS: Record<InstallStatus, string> = {
  installing: "Installing",
  running: "Running",
  stopped: "Stopped",
  updating: "Updating",
  removing: "Removing",
  failed: "Failed",
  removed: "Removed",
};

/** While an install is in one of these, the server is still working on it, so no button may start another step. */
const WORKING: InstallStatus[] = ["installing", "updating", "removing"];
/** The server lets a busy row be acted on after this long without a change (a crash cut it off). */
export const STUCK_MS = 30 * 60 * 1000;

/** True when a busy row has not changed for STUCK_MS, so the owner can still update or remove it. */
export const stuck = (row: Install, now = Date.now()) =>
  now - Date.parse(row.updated_at) > STUCK_MS;
export const working = (row: Install, now = Date.now()) =>
  WORKING.includes(row.status) && !stuck(row, now);
export const canStop = (row: Install) => row.status === "running";
export const canStart = (row: Install) => row.status === "stopped";
export const canUpdate = (row: Install, now = Date.now()) =>
  !working(row, now) && row.status !== "removed";
export const canRemove = (row: Install, now = Date.now()) =>
  !working(row, now) && row.status !== "removed";

export const groupLabel = (key: string) => GROUPS.find((group) => group.key === key)?.label ?? key;
/** Licences are joined in words, such as "MIT and Apache-2.0". */
export const licenceWords = (licences: string[]) => licences.join(" and ");
/** A port is open only on this machine, so the screens say so in words. */
export const portWords = (port: number) => `127.0.0.1:${port}`;

/** The query of one page. The search is trimmed, and an empty filter is left out. */
export function pageQuery(filter: { group: string; q: string }, after: string | null) {
  const params = new URLSearchParams({ limit: "50" });
  if (filter.group) params.set("group", filter.group);
  if (filter.q.trim()) params.set("q", filter.q.trim());
  if (after) params.set("after", after);
  return params.toString();
}

export const cataloguePage = (filter: { group: string; q: string }, after: string | null) =>
  api<CataloguePage>("GET", `/api/store/catalogue?${pageQuery(filter, after)}`);
export const catalogueApp = (slug: string) => api<StoreApp>("GET", `/api/store/catalogue/${encodeURIComponent(slug)}`);
export const installed = () => api<InstallPage>("GET", "/api/store/installed");
export const install = (slug: string) => api<InstallAnswer>("POST", "/api/store/installed", { slug });
/** Shown once more to the owner who asks. The answer is never cached, and no list holds a secret. */
export const revealSecrets = (id: string) => api<Secrets>("POST", `/api/store/installed/${id}/secrets`);
export const updateInstall = (id: string) => api<Install>("POST", `/api/store/installed/${id}/update`);
export const stopInstall = (id: string) => api<Install>("POST", `/api/store/installed/${id}/stop`);
export const startInstall = (id: string) => api<Install>("POST", `/api/store/installed/${id}/start`);
/** Keeps the data and the secrets unless `eraseData` is true, so a later install gets them back. */
export const removeInstall = (id: string, eraseData: boolean) =>
  api<Install>("DELETE", `/api/store/installed/${id}?erase_data=${eraseData ? "true" : "false"}`);
