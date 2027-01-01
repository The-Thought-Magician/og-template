import { describe, expect, test } from "vitest";
import type { Crm, CrmProposal } from "@/lib/api";
import { hasLines, linesOf, saveLines } from "@/lib/crm-note";
import { json, serve } from "./server";

const crm = {
  id: "c1",
  book_id: "b1",
  team_id: "t1",
  title: "Sales",
  currency: "USD",
  role: "owner",
  roles: { people: "t3", "people.name": "n", "people.email": "e", "people.phone": "p", "people.company": "co", companies: "t4", "companies.name": "cn", "companies.site": "cs" },
  chances: {},
  stale_days: 14,
} as unknown as Crm;
const proposal: CrmProposal = {
  people: [
    { name: "Ada", email: "ada@example.com", phone: null, company: "Acme" },
    { name: "Bo", email: null, phone: "+1", company: null },
  ],
  company: { name: "Acme", site: null },
  task: { text: "Send the quote", day: null },
  stage: "Talking",
};

describe("the lines of a read note", () => {
  test("every line is ticked, blanks become empty words, and a task with no day is due today", () => {
    expect(linesOf(proposal, "2027-01-01")).toEqual({
      people: [
        { name: "Ada", email: "ada@example.com", phone: "", on: true },
        { name: "Bo", email: "", phone: "+1", on: true },
      ],
      company: { name: "Acme", site: "", on: true },
      task: { text: "Send the quote", day: "2027-01-01", on: true },
    });
  });

  test("a proposal with no company, no task and no people has no lines of those kinds", () => {
    expect(linesOf({ people: [], company: null, task: null, stage: null }, "2027-01-01")).toEqual({ people: [], company: null, task: null });
  });

  test("a task with a day keeps it", () => {
    expect(linesOf({ ...proposal, task: { text: "Call", day: "2027-02-01" } }, "2027-01-01").task).toEqual({ text: "Call", day: "2027-02-01", on: true });
  });
});

describe("lines left to save", () => {
  test("a set of lines with a person, a company or a task has lines left, and an empty one has none", () => {
    expect(hasLines({ people: [{ name: "Ada", email: "", phone: "", on: true }], company: null, task: null })).toBe(true);
    expect(hasLines({ people: [], company: { name: "Acme", site: "", on: true }, task: null })).toBe(true);
    expect(hasLines({ people: [], company: null, task: { text: "Call", day: "2027-01-01", on: true } })).toBe(true);
    expect(hasLines({ people: [], company: null, task: null })).toBe(false);
  });
});

describe("saving the ticked lines", () => {
  test("the company is made first, each person is linked to it, and the task is added", async () => {
    const calls = serve({
      "POST /api/tables/t4/rows": () => json([{ id: "co1", cells: {} }], 201),
      "POST /api/tables/t3/rows": () => json([{ id: "p1", cells: {} }], 201),
      "POST /api/crm/c1/tasks": () => json({ id: "k1", text: "Send the quote", day: "2027-01-01", done: false, row: null, person: null }, 201),
    });
    const lines = linesOf(proposal, "2027-01-01");
    expect(await saveLines(crm, lines, null)).toMatchObject({ saved: 4, failed: [] });
    expect(calls[0].body).toEqual({ rows: [{ cells: { cn: "Acme", cs: null } }] });
    expect(calls[1].body).toEqual({ rows: [{ cells: { n: "Ada", e: "ada@example.com", p: null, co: { add: ["co1"], remove: [] } } }] });
    expect(calls[3].body).toEqual({ text: "Send the quote", day: "2027-01-01" });
  });

  test("only the ticked lines are saved", async () => {
    const calls = serve({ "POST /api/tables/t3/rows": () => json([{ id: "p2", cells: {} }], 201) });
    const lines = linesOf(proposal, "2027-01-01");
    lines.people[0].on = false;
    lines.company = null;
    lines.task = null;
    expect(await saveLines(crm, lines, null)).toMatchObject({ saved: 1, failed: [] });
    expect(calls.map((call) => call.route)).toEqual(["POST /api/tables/t3/rows"]);
    expect(calls[0].body).toEqual({ rows: [{ cells: { n: "Bo", e: null, p: "+1", co: null } }] });
  });

  test("a company that fails leaves its people unlinked, and each failed line is named", async () => {
    serve({
      "POST /api/tables/t4/rows": () => json({ detail: "A table holds 100 rows." }, 409),
      "POST /api/tables/t3/rows": [() => json({ detail: "Nope." }, 409), () => json([{ id: "p2", cells: {} }], 201)],
      "POST /api/crm/c1/tasks": () => json({ detail: "Pick someone in the team." }, 422),
    });
    const lines = linesOf(proposal, "2027-01-01");
    const result = await saveLines(crm, lines, null);
    expect(result).toMatchObject({ saved: 1, failed: ["company Acme", "Ada", "task Send the quote"], linked: null });
    expect(result.left.company?.name).toBe("Acme");
    expect(result.left.people.map((person) => person.name)).toEqual(["Ada"]);
    expect(result.left.task?.text).toBe("Send the quote");
  });

  test("a second save tries only the lines that failed, and links a person to the company saved before", async () => {
    const calls = serve({
      "POST /api/tables/t3/rows": [() => json({ detail: "Nope." }, 409), () => json([{ id: "p2", cells: {} }], 201)],
      "POST /api/crm/c1/tasks": () => json({ id: "k1", text: "Send the quote", day: "2027-01-01", done: false, row: null, person: null }, 201),
    });
    const lines = linesOf(proposal, "2027-01-01");
    lines.company = null;
    const first = await saveLines(crm, lines, "co1");
    expect(first).toMatchObject({ saved: 2, failed: ["Ada"], linked: "co1" });
    expect(first.left.people.map((person) => person.name)).toEqual(["Ada"]);
    expect(hasLines(first.left)).toBe(true);
    const before = calls.length;
    const second = await saveLines(crm, first.left, first.linked);
    expect(second).toMatchObject({ saved: 1, failed: [] });
    expect(hasLines(second.left)).toBe(false);
    expect(calls.slice(before).map((call) => call.route)).toEqual(["POST /api/tables/t3/rows"]);
    expect(calls[before].body).toEqual({ rows: [{ cells: { n: "Ada", e: "ada@example.com", p: null, co: { add: ["co1"], remove: [] } } }] });
  });

  test("a person with no email or phone is saved with both empty", async () => {
    const calls = serve({ "POST /api/tables/t3/rows": () => json([{ id: "p3", cells: {} }], 201) });
    const lines = { people: [{ name: "Cy", email: "", phone: "", on: true }], company: null, task: null };
    expect(await saveLines(crm, lines, null)).toMatchObject({ saved: 1, failed: [] });
    expect(calls[0].body).toEqual({ rows: [{ cells: { n: "Cy", e: null, p: null, co: null } }] });
  });

  test("an unticked company is not saved, and its people are not linked to it", async () => {
    const calls = serve({ "POST /api/tables/t3/rows": () => json([{ id: "p4", cells: {} }], 201) });
    const lines = linesOf(proposal, "2027-01-01");
    lines.company = { name: "Acme", site: "acme.example", on: false };
    lines.people = [{ name: "Di", email: "", phone: "", on: true }];
    lines.task = null;
    expect(await saveLines(crm, lines, null)).toMatchObject({ saved: 1, failed: [] });
    expect(calls.map((call) => call.route)).toEqual(["POST /api/tables/t3/rows"]);
    expect(calls[0].body).toEqual({ rows: [{ cells: { n: "Di", e: null, p: null, co: null } }] });
  });

  test("a company with a site keeps it in its lines", () => {
    expect(linesOf({ ...proposal, company: { name: "Acme", site: "acme.example" } }, "2027-01-01").company).toEqual({ name: "Acme", site: "acme.example", on: true });
  });
});
