import { api, type Crm, type CrmProposal, crmApi, type TableRow } from "./api";

export type PersonLine = { name: string; email: string; phone: string; on: boolean };
export type CompanyLine = { name: string; site: string; on: boolean };
export type TaskLine = { text: string; day: string; on: boolean };
/** The lines of a read note, each with its words as text ready to edit, and whether it is ticked to be saved. */
export type Lines = { people: PersonLine[]; company: CompanyLine | null; task: TaskLine | null };

/** The lines of a proposal, all ticked. A task with no day is due today, in UTC. */
export function linesOf(proposal: CrmProposal, today: string): Lines {
  return {
    people: proposal.people.map((person) => ({ name: person.name, email: person.email ?? "", phone: person.phone ?? "", on: true })),
    company: proposal.company ? { name: proposal.company.name, site: proposal.company.site ?? "", on: true } : null,
    task: proposal.task ? { text: proposal.task.text, day: proposal.task.day ?? today, on: true } : null,
  };
}

/** Whether any line is left to save. */
export const hasLines = (lines: Lines) => lines.people.length > 0 || lines.company !== null || lines.task !== null;

/**
 * Saves the ticked lines through the ordinary routes: the company first, then each person, linked to that company when
 * it is saved (or was saved by an earlier save, `linked`), and the task. A line that fails is not counted: its name is in
 * `failed`, and it is left in `left`, still ticked, so that a second save only tries the lines that did not work.
 */
export async function saveLines(crm: Crm, lines: Lines, linked: string | null): Promise<{ saved: number; failed: string[]; left: Lines; linked: string | null }> {
  const failed: string[] = [];
  const left: Lines = { people: [], company: null, task: null };
  let saved = 0;
  let company = linked;
  if (lines.company?.on) {
    try {
      const [row] = await api<TableRow[]>("POST", `/api/tables/${crm.roles.companies}/rows`, {
        rows: [{ cells: { [crm.roles["companies.name"]]: lines.company.name, [crm.roles["companies.site"]]: lines.company.site || null } }],
      });
      company = row.id;
      saved += 1;
    } catch {
      failed.push(`company ${lines.company.name}`);
      left.company = { ...lines.company, on: true };
    }
  }
  for (const person of lines.people.filter((item) => item.on)) {
    const cells = {
      [crm.roles["people.name"]]: person.name,
      [crm.roles["people.email"]]: person.email || null,
      [crm.roles["people.phone"]]: person.phone || null,
      [crm.roles["people.company"]]: company ? { add: [company], remove: [] } : null,
    };
    try {
      await api("POST", `/api/tables/${crm.roles.people}/rows`, { rows: [{ cells }] });
      saved += 1;
    } catch {
      failed.push(person.name);
      left.people.push(person);
    }
  }
  if (lines.task?.on) {
    try {
      await crmApi.addTask(crm.id, { text: lines.task.text, day: lines.task.day });
      saved += 1;
    } catch {
      failed.push(`task ${lines.task.text}`);
      left.task = lines.task;
    }
  }
  return { saved, failed, left, linked: company };
}
