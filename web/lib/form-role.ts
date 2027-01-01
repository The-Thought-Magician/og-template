import { api, formApps, type Role, type TeamSummary } from "./api";

/**
 * The caller's role in the team that holds a form app. A form app does not name its team, so the teams are
 * searched in turn, and a form that is in none of them has no role here.
 */
export async function roleOf(formId: string): Promise<Role | null> {
  const teams = await api<TeamSummary[]>("GET", "/api/teams");
  for (const team of teams) {
    const forms = await formApps.list(team.id);
    if (forms.some((form) => form.id === formId)) return team.role;
  }
  return null;
}

/** Who may change a form's questions and settings. A viewer reads the results only. */
export const canChange = (role: Role | null) => role === "owner" || role === "member";

/** Who may make and take away the public link. The API allows only an owner. */
export const canShare = (role: Role | null) => role === "owner";
