import { screen } from "@testing-library/react";
import { expect, test } from "vitest";
import TeamPage from "@/app/teams/[id]/page";
import { url } from "./navigation";
import { config, json, open } from "./server";

const ada = { user_id: "u1", name: null, email: "ada@example.com", role: "owner" };
const bob = { user_id: "u2", name: "Bob B", email: "bob@example.com", role: "member" };
const crew = (role: string, aiReadsRows: boolean) => ({
  id: "i1",
  name: "Crew",
  role,
  pro: false,
  limits: { people: 10, boards: 10 },
  people: [ada, bob],
  invites: [],
  ai_reads_rows: aiReadsRows,
});
const on = () => ({ "GET /api/config": () => json({ ...config, teams: true, tables: true, ai: true }) });
const usage = () => json({ limit: 10, left: 10 });
const me = (id: string, email: string, name: string | null) => () => json({ id, email, name, email_confirmed: true, plan: "free", used_today: 0, daily_limit: 5, assistant: false });

test("a member reads whether rows go to the AI, without the switch", async () => {
  url.search = "show=settings";
  open(<TeamPage />, {
    ...on(),
    "GET /api/auth/me": me("u2", "bob@example.com", "Bob B"),
    "GET /api/teams/i1": () => json(crew("member", true)),
    "GET /api/ai/usage?team=i1": usage,
  });
  expect(await screen.findByRole("heading", { name: "AI and rows" })).toBeInTheDocument();
  expect(screen.getByText("Rows go to the AI.")).toBeInTheDocument();
  expect(screen.queryByRole("checkbox", { name: "Let the AI read rows to answer questions" })).toBeNull();
});

test("a member is told that rows do not go to the AI while the owner has not said so", async () => {
  url.search = "show=settings";
  open(<TeamPage />, {
    ...on(),
    "GET /api/auth/me": me("u2", "bob@example.com", "Bob B"),
    "GET /api/teams/i1": () => json(crew("member", false)),
    "GET /api/ai/usage?team=i1": usage,
  });
  expect(await screen.findByText("Rows do not go to the AI.")).toBeInTheDocument();
});
