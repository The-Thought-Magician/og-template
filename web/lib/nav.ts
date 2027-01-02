import type { IconName } from "@/components/icon";
import type { Config, User } from "@/lib/api";

export type NavItem = { key: string; title: string; href: string; icon: IconName };

/**
 * The pages a signed in person sees, for every menu. `main` are the features that are on.
 * `foot` are Teams and Account. `notices` says whether the Notices button shows.
 */
export function navItems(config: Config, user: User) {
  const main: NavItem[] = [];
  if (config.insights) main.push({ key: "insights", title: "Insights", href: "/insights", icon: "sparkles" });
  if (config.files) main.push({ key: "files", title: "Files", href: "/files", icon: "folder" });
  if (config.boards) main.push({ key: "boards", title: "Boards", href: "/boards", icon: "square-kanban" });
  if (config.tables) main.push({ key: "tables", title: "Tables", href: "/tables", icon: "table-2" });
  if (config.forms_app) main.push({ key: "forms", title: "Forms", href: "/forms", icon: "clipboard-list" });
  if (config.crm) main.push({ key: "crm", title: "CRM", href: "/crm", icon: "handshake" });
  if (config.money) main.push({ key: "money", title: "Money", href: "/money", icon: "wallet" });
  if (config.store) main.push({ key: "store", title: "App store", href: "/store", icon: "download" });
  if (config.meetings) main.push({ key: "meetings", title: "Meetings", href: "/meetings", icon: "mic" });
  if (user.assistant) main.push({ key: "assistant", title: "Assistant", href: "/assistant", icon: "bot" });
  if (user.errors) main.push({ key: "errors", title: "Errors", href: "/errors", icon: "circle-x" });

  const foot: NavItem[] = [];
  if (config.teams) foot.push({ key: "teams", title: "Teams", href: "/teams", icon: "users" });
  foot.push({ key: "account", title: "Account", href: "/account", icon: "circle-user" });

  return { main, foot, notices: config.automations };
}

/** True on a page's own address and on the pages under it. `/forms` is not `/form`. */
export function isCurrent(path: string, href: string) {
  return path === href || path.startsWith(`${href}/`);
}
