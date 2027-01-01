import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, test } from "vitest";
import TeamPage from "@/app/teams/[id]/page";
import { url } from "./navigation";
import { config, json, open } from "./server";

const ada = { user_id: "u1", name: null, email: "ada@example.com", role: "owner" };
const bob = { user_id: "u2", name: "Bob B", email: "bob@example.com", role: "member" };
const crew = (role: string, aiReadsRows = false) => ({
  id: "i1",
  name: "Crew",
  role,
  pro: false,
  limits: { people: 10, boards: 10 },
  people: [{ ...ada, role: "owner" }, bob],
  invites: [],
  ai_reads_rows: aiReadsRows,
});
const on = (ai = true) => () => json({ ...config, teams: true, tables: true, ai });
const left = () => json({ limit: 10, left: 10 });

// The AI settings of a team are in its Settings section.
beforeEach(() => {
  url.search = "show=settings";
});

test("the owner sees the switch with the sentence for what is sent, and it saves", async () => {
  const calls = open(<TeamPage />, {
    "GET /api/config": on(),
    "GET /api/auth/me": () => json({ id: "u1", email: "ada@example.com", name: null, email_confirmed: true, plan: "free", used_today: 0, daily_limit: 5, assistant: false }),
    "GET /api/teams/i1": [() => json(crew("owner")), () => json(crew("owner", true))],
    "POST /api/teams/i1/ai-reads-rows": () => new Response(null, { status: 204 }),
    "GET /api/ai/usage?team=i1": left,
  });
  const box = await screen.findByRole("checkbox", { name: "Let the AI read rows to answer questions" });
  expect(box).not.toBeChecked();
  expect(screen.getByText(/Off\. The AI sees only the names of columns and choices/)).toBeInTheDocument();
  await userEvent.click(box);
  await waitFor(() => expect(calls.find((call) => call.route === "POST /api/teams/i1/ai-reads-rows")?.body).toEqual({ on: true }));
  expect(await screen.findByText(/On\. The AI reads up to 200 matching rows/)).toBeInTheDocument();
});

test("a member does not see the switch", async () => {
  open(<TeamPage />, {
    "GET /api/config": on(),
    "GET /api/auth/me": () => json({ id: "u2", email: "bob@example.com", name: "Bob B", email_confirmed: true, plan: "free", used_today: 0, daily_limit: 5, assistant: false }),
    "GET /api/teams/i1": () => json(crew("member")),
    "GET /api/ai/usage?team=i1": left,
  });
  expect(await screen.findByRole("heading", { name: "Crew" })).toBeInTheDocument();
  expect(screen.queryByRole("checkbox", { name: "Let the AI read rows to answer questions" })).toBeNull();
});

test("the switch is hidden while AI is off", async () => {
  open(<TeamPage />, {
    "GET /api/config": on(false),
    "GET /api/auth/me": () => json({ id: "u1", email: "ada@example.com", name: null, email_confirmed: true, plan: "free", used_today: 0, daily_limit: 5, assistant: false }),
    "GET /api/teams/i1": () => json(crew("owner")),
  });
  expect(await screen.findByRole("heading", { name: "Crew" })).toBeInTheDocument();
  expect(screen.queryByRole("checkbox", { name: "Let the AI read rows to answer questions" })).toBeNull();
});
